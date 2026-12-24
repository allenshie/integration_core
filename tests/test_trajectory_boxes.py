"""``TrajectoryStore(include_boxes=...)``: boxes stay in step with the points and reach MCMOT unchanged."""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from integration.api.trajectory_store import TrajectoryStore
from integration.config.settings import AppConfig
from integration.pipeline.tasks.nodes.tracking import engine
from mcmot.core.contracts import TrajectorySnapshotEnvelope

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import main as integration_main  # noqa: E402

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
SERIALIZE = next(
    value._serialize_trajectory_object
    for value in vars(engine).values()
    if hasattr(value, "_serialize_trajectory_object")
)


def _event(second: float, i: int | None = None, local_id: str = "5") -> dict:
    i = int(second) if i is None else i
    return {
        "camera_id": "cam",
        "local_id": local_id,
        "class_name": "car",
        "bbox": [i, i + 1, i + 11, i + 21],
        "timestamp": T0 + timedelta(seconds=second),
    }


def _objects(store):
    return {obj.local_id: obj for obj in store.snapshot_since(0).objects}


def _assert_aligned(obj):
    assert len(obj.local_boxes) == len(obj.local_trajectory)
    for (_, x, y), box in zip(obj.local_trajectory, obj.local_boxes, strict=True):
        assert TrajectoryStore.point_from_bbox(box) == (x, y)


def test_default_neither_stores_nor_sends_boxes():
    store = TrajectoryStore()
    store.append_events([_event(s) for s in range(5)])
    obj = _objects(store)["5"]
    assert obj.local_boxes is None and store._objects["cam", "5"].local_boxes is None
    assert "local_boxes" not in SERIALIZE(obj)


@pytest.mark.parametrize("limits", [{"retention_seconds": 4.0}, {"max_points": 3}, {"max_points": 1}])
def test_boxes_are_pruned_with_the_points(limits):
    store = TrajectoryStore(include_boxes=True, **limits)
    for second in range(12):
        store.append_events([_event(second), _event(second, second + 50, local_id="6")])
        for obj in _objects(store).values():
            _assert_aligned(obj)
    assert len(_objects(store)["5"].local_boxes) == limits.get("max_points", 5)


def test_replayed_and_rejected_events_do_not_shift_the_boxes():
    store = TrajectoryStore(include_boxes=True)
    store.append_events([_event(0), _event(1), _event(1)])
    with pytest.raises(ValueError):
        store.append_events([_event(2), _event(2, 9)])
    store.append_events([_event(3)])
    obj = _objects(store)["5"]
    _assert_aligned(obj)
    assert len(obj.local_boxes) == 3


def test_sweep_keeps_the_last_unacknowledged_box_and_then_empties():
    store = TrajectoryStore(include_boxes=True, retention_seconds=5.0, remove_after_seconds=600.0)
    watermark = store.append_events([_event(s) for s in range(4)])
    store.sweep(T0 + timedelta(seconds=100))
    obj = _objects(store)["5"]
    _assert_aligned(obj)
    assert len(obj.local_boxes) == 1 and obj.local_boxes[0][0] == 3
    store.ack(watermark)
    store.sweep(T0 + timedelta(seconds=101))
    state = store._objects["cam", "5"]
    assert len(state.local_trajectory) == len(state.local_boxes) == 0


@pytest.mark.parametrize("enabled", [False, True])
def test_mcmot_accepts_the_exact_payload_sent_by_the_engine(enabled):
    sent = {}

    class _Facade:
        def process_trajectory_snapshot(self, **payload):
            sent.update(payload)
            return {"success": True, "committed_watermark": payload["high_watermark"]}

    adapter = object.__new__(engine.MCMOTEngine)
    adapter._engine = _Facade()
    adapter._last_attempt_report = None
    adapter._last_successful_watermark = 0
    store = TrajectoryStore(include_boxes=enabled)
    store.append_events([_event(s) for s in range(4)])
    adapter.process_trajectory_snapshot(store.snapshot_since(0))

    envelope = TrajectorySnapshotEnvelope.from_parts(**sent, captured_at=T0 + timedelta(seconds=10))

    (snapshot,) = envelope.objects
    assert [tuple(point) for point in snapshot.local_trajectory] == [
        (T0 + timedelta(seconds=i), i + 5.5, float(i + 21)) for i in range(4)
    ]
    boxes = ((0, 1, 11, 21), (1, 2, 12, 22), (2, 3, 13, 23), (3, 4, 14, 24))
    assert snapshot.local_boxes == (boxes if enabled else None)


@pytest.mark.parametrize(("value", "expected"), [(None, False), ("0", False), ("1", True)])
def test_setting_follows_the_environment(value, expected):
    env = {"PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    if value is not None:
        env["TRAJECTORY_INCLUDE_BOXES"] = value
    code = "from integration.config.settings import TrajectoryStoreConfig as C; print(C().include_boxes)"
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, cwd=ROOT)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip().splitlines()[-1] == str(expected)


@pytest.mark.parametrize("enabled", [False, True])
def test_build_context_passes_the_setting_to_the_store(enabled):
    config = AppConfig()
    config.trajectory_store.include_boxes = enabled
    store = integration_main.build_context(config).require_resource("trajectory_store")
    store.append_events([_event(s) for s in range(3)])
    raw = SERIALIZE(_objects(store)["5"])
    if enabled:
        assert raw["local_boxes"] == ((0, 1, 11, 21), (1, 2, 12, 22), (2, 3, 13, 23))
        assert len(raw["local_boxes"]) == len(raw["local_trajectory"])
    else:
        assert "local_boxes" not in raw
