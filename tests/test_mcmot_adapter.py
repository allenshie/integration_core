from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta, timezone
from types import ModuleType, SimpleNamespace

import pytest

from integration.pipeline.tasks.nodes.tracking.engine import MCMOTEngine, MCMOTResult
from integration.pipeline.tasks.nodes.tracking.task import MCMOTTask
from integration.config.visualization import GlobalMapVisualizationConfig


class DummyContext:
    def __init__(self, config, resources: dict[str, object] | None = None) -> None:
        self.config = config
        self._resources = dict(resources or {})
        self.logger = logging.getLogger("mcmot-adapter-test")
        self.reported_success: list[str] = []
        self.reported_failure: list[tuple[str, str | None]] = []

    def get_resource(self, key: str):
        return self._resources.get(key)

    def set_resource(self, key: str, value) -> None:  # noqa: ANN001
        self._resources[key] = value

    def require_resource(self, key: str):
        if key not in self._resources:
            raise KeyError(key)
        return self._resources[key]

    def report_success(self, name: str) -> None:
        self.reported_success.append(name)

    def report_failure(self, name: str, detail: str | None = None) -> None:
        self.reported_failure.append((name, detail))


class _TypedStore:
    def __init__(self) -> None:
        timestamp = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        self.snapshot = SimpleNamespace(
            objects=(
                SimpleNamespace(
                    camera_id="cam01",
                    local_id="7",
                    class_name="person",
                    latest_bbox=(10.0, 20.0, 30.0, 40.0),
                    latest_score=0.95,
                    latest_feature=None,
                    first_seen_at=timestamp,
                    last_observed_at=timestamp,
                    last_updated_at=timestamp,
                    lifecycle_state="active",
                    latest_timestamp=timestamp,
                    local_trajectory=((timestamp, 20.0, 40.0),),
                    revision=1,
                    watermark=1,
                    latest_metadata={},
                ),
            ),
            high_watermark=1,
        )
        self.snapshot_watermarks: list[int] = []
        self.ack_watermarks: list[int] = []

    def snapshot_since(self, watermark: int):
        self.snapshot_watermarks.append(watermark)
        return self.snapshot

    def ack(self, watermark: int) -> None:
        self.ack_watermarks.append(watermark)


def _build_fake_mcmot_module(state: dict[str, object]) -> ModuleType:
    module = ModuleType("mcmot")

    class FakeMCMOT:
        def __init__(self, tracking_config, camera_config):  # noqa: ANN001
            state["tracking_config_path"] = tracking_config
            state["camera_config_path"] = camera_config
            self.config = SimpleNamespace(
                cameras=[
                    SimpleNamespace(
                        camera_id="camera_1",
                        edge_id="cam01",
                        source_id="cam01",
                        name="Camera 1",
                        enabled=True,
                        color_hex="#228B22",
                    ),
                ],
            )
            self._last_timestamp = None

        def process_trajectory_snapshot(self, *, objects, high_watermark):  # noqa: ANN001
            state["typed_snapshot_call"] = {
                "objects": list(objects),
                "high_watermark": high_watermark,
            }
            first = objects[0]
            timestamp = first["timestamp"]
            self._last_timestamp = timestamp
            return {
                "tracked_objects": [
                    {
                        "camera_id": first["camera_id"],
                        "class_name": first["class_name"],
                        "local_id": first["local_id"],
                        "global_id": "g-typed",
                        "bbox": first["bbox"],
                        "score": first["score"],
                        "timestamp": timestamp,
                        "global_position": {"x": 20.0, "y": 40.0},
                    }
                ],
                "global_objects": [
                    {
                        "global_id": "g-typed",
                        "class_name": first["class_name"],
                        "camera_id": first["camera_id"],
                    }
                ],
                "success": True,
                "matching_performed": True,
                "committed_watermark": high_watermark,
            }

        def finalize_global_updates(self, timestamp):  # noqa: ANN001
            self._last_timestamp = timestamp
            state["finalize_timestamp"] = timestamp

        def get_all_global_objects(self):
            timestamp = self._last_timestamp
            if timestamp is None:
                return []
            return [
                SimpleNamespace(
                    global_id="g-1",
                    class_name="person",
                    camera_id="camera_1",
                    trajectory=[(timestamp, 12.0, 34.0)],
                    update_time=timestamp,
                )
            ]

    module.MCMOT = FakeMCMOT
    return module


def test_mcmot_task_skips_without_external_package_when_disabled() -> None:
    context = DummyContext(
        config=SimpleNamespace(
            mcmot_enabled=False,
            mcmot_tracking_config_path=None,
            mcmot_camera_config_path=None,
            global_map_visualization_enabled=False,
        ),
        resources={
            "edge_events": [
                {
                    "camera_id": "cam01",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "detections": [],
                },
            ]
        },
    )

    task = MCMOTTask()
    result = task.execute(context)

    assert result.status == "skipped"
    assert context.get_resource("mc_mot_tracked") == []
    assert context.get_resource("mc_mot_global_objects") == []
    assert context.reported_success == ["mc_mot"]


@pytest.mark.parametrize(
    ("tracking_config", "camera_config", "missing_env"),
    [
        (None, "/tmp/mcmot-camera-config.yaml", "MCMOT_TRACKING_CONFIG_PATH"),
        ("/tmp/mcmot-tracking-config.yaml", None, "MCMOT_CAMERA_CONFIG_PATH"),
    ],
)
def test_mcmot_engine_requires_both_config_paths(
    tracking_config: str | None,
    camera_config: str | None,
    missing_env: str,
) -> None:
    with pytest.raises(ValueError, match=missing_env):
        MCMOTEngine(
            tracking_config=tracking_config,
            camera_config=camera_config,
        )


def _engine_with_global_objects(monkeypatch, global_objects):  # noqa: ANN001
    monkeypatch.setitem(sys.modules, "mcmot", _build_fake_mcmot_module({}))
    engine = MCMOTEngine(
        tracking_config="/tmp/mcmot-tracking-config.yaml",
        camera_config="/tmp/mcmot-camera-config.yaml",
    )
    engine._engine = SimpleNamespace(get_all_global_objects=lambda: global_objects)
    return engine


def test_global_objects_serialize_only_the_latest_trajectory_point(monkeypatch) -> None:
    """下游只讀取 trajectory[-1]，只轉換最後一點；其餘欄位不變。"""
    t0 = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    timestamps = [t0.replace(second=second) for second in (0, 1, 2)]
    engine = _engine_with_global_objects(
        monkeypatch,
        [
            SimpleNamespace(
                global_id="g-1",
                class_name="car",
                camera_id="camera_1",
                trajectory=[(timestamps[0], 1, 2), (timestamps[1], 3, 4), (timestamps[2], 5, 6)],
                update_time=timestamps[2],
            ),
            SimpleNamespace(global_id="g-2", class_name="car", camera_id="camera_1", trajectory=[], update_time=None),
        ],
    )

    assert engine.get_all_global_objects() == [
        {
            "global_id": "g-1",
            "class_name": "car",
            "camera_id": "camera_1",
            "trajectory": [{"timestamp": "2026-01-01T12:00:02Z", "x": 5.0, "y": 6.0}],
            "updated_at": "2026-01-01T12:00:02Z",
        },
        {"global_id": "g-2", "class_name": "car", "camera_id": "camera_1", "trajectory": [], "updated_at": None},
    ]


def test_mapping_global_objects_keep_only_the_latest_trajectory_point(monkeypatch) -> None:
    original = {"global_id": "g-1", "trajectory": [{"x": 1.0, "y": 2.0}, {"x": 3.0, "y": 4.0}]}
    engine = _engine_with_global_objects(monkeypatch, [original, {"global_id": "g-2"}])

    assert engine.get_all_global_objects() == [
        {"global_id": "g-1", "trajectory": [{"x": 3.0, "y": 4.0}]},
        {"global_id": "g-2"},
    ]
    assert len(original["trajectory"]) == 2  # 不修改 MCMOT 回傳的資料


_T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def _points(*seconds: float) -> list[tuple[datetime, float, float]]:
    return [(_T0 + timedelta(seconds=second), second, second + 100.0) for second in seconds]


class _BatchEngine:
    """Fake MCMOT returning one prepared batch result per call."""

    config = SimpleNamespace(cameras=[])
    last_successful_watermark = 0

    def __init__(self) -> None:
        self.result: SimpleNamespace | None = None

    def process_trajectory_snapshot(self, *, objects, high_watermark):  # noqa: ANN001
        return self.result

    def get_all_global_objects(self):
        return self.result.global_objects


def _run_batch(engine: MCMOTEngine, tracks: dict[int, list], **flags) -> dict[int, list]:  # noqa: ANN003
    """Run one batch and return ``{global_id: seconds of new_points}``."""
    engine._engine.result = SimpleNamespace(
        tracked_objects=[],
        global_objects=[
            SimpleNamespace(global_id=key, class_name="car", camera_id="cam01", trajectory=track, update_time=_T0)
            for key, track in tracks.items()
        ],
        success=flags.get("success", True),
        matching_performed=flags.get("matching_performed", True),
        committed_watermark=None,
        reason=None,
    )
    result = engine.process_trajectory_snapshot(SimpleNamespace(objects=(), high_watermark=0))
    return {
        item["global_id"]: [point["x"] for point in item["new_points"]]
        for item in result.global_objects
        if "new_points" in item
    }


@pytest.fixture
def batch_engine(monkeypatch) -> MCMOTEngine:  # noqa: ANN001
    fake = _BatchEngine()
    monkeypatch.setattr(MCMOTEngine, "_initialize_engine", lambda self, *_args: fake)
    return MCMOTEngine("/tmp/tracking.yaml", "/tmp/camera.yaml")


def test_new_points_contain_only_points_since_the_previous_batch(batch_engine) -> None:  # noqa: ANN001
    assert _run_batch(batch_engine, {1: _points(0.0, 0.5)}) == {1: [0.0, 0.5]}
    assert _run_batch(batch_engine, {1: _points(0.0, 0.5, 1.0, 1.5), 2: _points(1.2)}) == {1: [1.0, 1.5], 2: [1.2]}
    assert _run_batch(batch_engine, {1: _points(0.0, 0.5, 1.0, 1.5), 2: _points(1.2, 2.2)}) == {1: [], 2: [2.2]}


def test_new_points_use_the_same_format_as_the_latest_point(batch_engine) -> None:  # noqa: ANN001
    _run_batch(batch_engine, {})
    batch_engine._engine.result.global_objects = [
        SimpleNamespace(global_id=1, class_name="car", camera_id="cam01", trajectory=_points(0.0, 0.5), update_time=_T0)
    ]
    result = batch_engine.process_trajectory_snapshot(SimpleNamespace(objects=(), high_watermark=0))

    item = result.global_objects[0]
    assert item["new_points"][0] == {"timestamp": "2026-01-01T12:00:00Z", "x": 0.0, "y": 100.0}
    assert item["trajectory"] == item["new_points"][-1:]


@pytest.mark.parametrize("flags", [{"success": False}, {"matching_performed": False}])
def test_points_of_an_unfinished_batch_are_sent_with_the_next_one(batch_engine, flags) -> None:  # noqa: ANN001
    _run_batch(batch_engine, {1: _points(0.0)})
    assert _run_batch(batch_engine, {1: _points(0.0, 1.0)}, **flags) == {}
    assert _run_batch(batch_engine, {1: _points(0.0, 1.0, 2.0)}) == {1: [1.0, 2.0]}


def test_reading_globals_between_batches_does_not_consume_points(batch_engine) -> None:  # noqa: ANN001
    _run_batch(batch_engine, {1: _points(0.0)})
    batch_engine._engine.result.global_objects[0].trajectory = _points(0.0, 1.0)
    assert "new_points" not in batch_engine.get_all_global_objects()[0]
    assert _run_batch(batch_engine, {1: _points(0.0, 1.0)}) == {1: [1.0]}


def test_sent_times_of_gone_globals_are_dropped(batch_engine) -> None:  # noqa: ANN001
    _run_batch(batch_engine, {1: _points(0.0), 2: _points(0.0)})
    _run_batch(batch_engine, {2: _points(0.0)})
    assert set(batch_engine._last_sent_at) == {2}


def test_mcmot_task_initializes_engine_from_external_module(monkeypatch) -> None:
    fake_state: dict[str, object] = {}
    monkeypatch.setitem(sys.modules, "mcmot", _build_fake_mcmot_module(fake_state))

    context = DummyContext(
        config=SimpleNamespace(
            mcmot_enabled=True,
            mcmot_tracking_config_path="/tmp/mcmot-tracking-config.yaml",
            mcmot_camera_config_path="/tmp/mcmot-camera-config.yaml",
            global_map_visualization_enabled=False,
        ),
        resources={
            "trajectory_store": _TypedStore(),
            "edge_events": [
                {
                    "camera_id": "cam01",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "detections": [
                        {
                            "local_id": 7,
                            "class_name": "person",
                            "score": 0.95,
                            "bbox": [10, 20, 30, 40],
                        }
                    ],
                }
            ],
        },
    )

    task = MCMOTTask()
    result = task.execute(context)

    assert result.status == "success"
    assert result.payload == {
        "events": 1,
        "snapshot_objects": 1,
        "tracked": 1,
        "global_objects": 1,
        "success": True,
        "matching_performed": True,
        "committed_watermark": 1,
        "reason": "matched_and_committed",
    }
    assert context.get_resource("mcmot_engine") is not None
    assert context.get_resource("global_map_renderer") is None
    assert len(context.get_resource("mc_mot_tracked")) == 1
    assert len(context.get_resource("mc_mot_global_objects")) == 1
    assert fake_state["tracking_config_path"] == "/tmp/mcmot-tracking-config.yaml"
    assert fake_state["camera_config_path"] == "/tmp/mcmot-camera-config.yaml"
    assert fake_state["typed_snapshot_call"]["high_watermark"] == 1


def test_mcmot_task_keeps_attempt_report_opaque_and_does_not_render_detail(
    caplog,
) -> None:
    attempt_report = object()

    class TypedEngine:
        last_successful_watermark = 0

        def is_matching_due(self):
            return True

        def process_trajectory_snapshot(self, snapshot):
            return MCMOTResult(
                tracked_objects=[],
                global_objects=[],
                success=True,
                matching_performed=True,
                committed_watermark=snapshot.high_watermark,
                attempt_report=attempt_report,
            )

        def get_all_global_objects(self):
            return []

    class Store:
        def snapshot_since(self, watermark):
            return SimpleNamespace(objects=(), high_watermark=7)

        def ack(self, watermark):
            _ = watermark

    context = DummyContext(
        config=SimpleNamespace(
            mcmot_enabled=True,
            mcmot_tracking_config_path=None,
            mcmot_camera_config_path=None,
            global_map_visualization_enabled=False,
        ),
        resources={"trajectory_store": Store(), "edge_events": []},
    )
    task = MCMOTTask()
    task._engine = TypedEngine()

    with caplog.at_level(logging.INFO, logger=context.logger.name):
        result = task.run(context)

    assert result.status == "success"
    assert "matching_attempt" not in caplog.text


def test_mcmot_task_exits_process_when_mcmot_is_in_failed_state(monkeypatch) -> None:
    from mcmot.core.contracts import MCMOTFailedStateError

    module = _build_fake_mcmot_module({})

    def _raise_failed_state(self, *, objects, high_watermark):  # noqa: ANN001
        raise MCMOTFailedStateError("MCMOT stopped after an unexpected error") from ValueError("boom")

    monkeypatch.setattr(module.MCMOT, "process_trajectory_snapshot", _raise_failed_state)
    monkeypatch.setitem(sys.modules, "mcmot", module)
    context = DummyContext(
        config=SimpleNamespace(
            mcmot_enabled=True,
            mcmot_tracking_config_path="/tmp/mcmot-tracking-config.yaml",
            mcmot_camera_config_path="/tmp/mcmot-camera-config.yaml",
            global_map_visualization_enabled=False,
        ),
        resources={"trajectory_store": _TypedStore(), "edge_events": []},
    )

    with pytest.raises(SystemExit) as exc_info:
        MCMOTTask().execute(context)

    assert exc_info.value.code == 1
    assert isinstance(exc_info.value.__cause__, MCMOTFailedStateError)


def test_mcmot_task_reraises_other_matching_errors(monkeypatch) -> None:
    module = _build_fake_mcmot_module({})

    def _raise_value_error(self, *, objects, high_watermark):  # noqa: ANN001
        raise ValueError("boom")

    monkeypatch.setattr(module.MCMOT, "process_trajectory_snapshot", _raise_value_error)
    monkeypatch.setitem(sys.modules, "mcmot", module)
    context = DummyContext(
        config=SimpleNamespace(
            mcmot_enabled=True,
            mcmot_tracking_config_path="/tmp/mcmot-tracking-config.yaml",
            mcmot_camera_config_path="/tmp/mcmot-camera-config.yaml",
            global_map_visualization_enabled=False,
        ),
        resources={"trajectory_store": _TypedStore(), "edge_events": []},
    )

    with pytest.raises(ValueError, match="boom"):
        MCMOTTask().execute(context)


def test_mcmot_enabled_requires_trajectory_store(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "mcmot", _build_fake_mcmot_module({}))
    context = DummyContext(
        config=SimpleNamespace(
            mcmot_enabled=True,
            mcmot_tracking_config_path="/tmp/mcmot-tracking-config.yaml",
            mcmot_camera_config_path="/tmp/mcmot-camera-config.yaml",
            global_map_visualization_enabled=False,
        ),
        resources={"edge_events": []},
    )

    with pytest.raises(KeyError, match=r"trajectory_store"):
        MCMOTTask().execute(context)


def test_mcmot_task_init_engine_uses_default_engine_class(monkeypatch) -> None:
    fake_state: dict[str, object] = {}
    monkeypatch.setitem(sys.modules, "mcmot", _build_fake_mcmot_module(fake_state))

    context = DummyContext(
        config=SimpleNamespace(
            mcmot_enabled=True,
            mcmot_tracking_config_path="/tmp/mcmot-tracking-config.yaml",
            mcmot_camera_config_path="/tmp/mcmot-camera-config.yaml",
            global_map_visualization_enabled=False,
        ),
        resources={},
    )

    task = MCMOTTask()
    engine = task._init_engine(context)

    assert isinstance(engine, MCMOTEngine)
    assert fake_state["tracking_config_path"] == "/tmp/mcmot-tracking-config.yaml"
    assert fake_state["camera_config_path"] == "/tmp/mcmot-camera-config.yaml"


def test_mcmot_task_builds_global_map_renderer_from_visual_config(monkeypatch) -> None:
    fake_state: dict[str, object] = {}
    monkeypatch.setitem(sys.modules, "mcmot", _build_fake_mcmot_module(fake_state))

    vis_cfg = GlobalMapVisualizationConfig(
        map={
            "image_path": "/tmp/global-map.png",
            "width_meters": 10.0,
            "height_meters": 5.0,
        },
        render={
            "mode": "write",
            "output_dir": "/tmp/global-map-output",
        },
        cameras=[
            {
                "camera_id": "camera_1",
                "display_name": "Camera 1",
                "aliases": ["cam01", "edge_cam01"],
            }
        ],
    )

    context = DummyContext(
        config=SimpleNamespace(
            mcmot_enabled=True,
            mcmot_tracking_config_path="/tmp/mcmot-tracking-config.yaml",
            mcmot_camera_config_path="/tmp/mcmot-camera-config.yaml",
            global_map_visualization_enabled=True,
            global_map_visualization=vis_cfg,
        ),
        resources={
            "trajectory_store": _TypedStore(),
            "edge_events": [
                {
                    "camera_id": "cam01",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "detections": [
                        {
                            "local_id": 7,
                            "class_name": "person",
                            "score": 0.95,
                            "bbox": [10, 20, 30, 40],
                        }
                    ],
                }
            ],
        },
    )

    task = MCMOTTask()
    result = task.execute(context)

    assert result.status == "success"
    assert context.get_resource("global_map_renderer") is not None
