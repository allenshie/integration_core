"""Pruning from the oldest end and passing canonical trajectories through keep the old behaviour."""

from __future__ import annotations

import random
from collections import deque
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from integration.api.trajectory_store import TrajectoryContractError, TrajectoryStore
from integration.pipeline.tasks.nodes.tracking import engine
from mcmot.core.contracts import LocalTrajectorySnapshot

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
KEY = ("cam", "5")
SERIALIZE = engine.MCMOTEngine._serialize_trajectory_object


def _at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def _event(seconds: float) -> dict:
    left = float(round(seconds * 1000))
    return {
        "camera_id": KEY[0],
        "local_id": KEY[1],
        "class_name": "car",
        "bbox": [left, 1.0, left + 10, 21.0],
        "timestamp": _at(seconds),
    }


def _seconds(store: TrajectoryStore) -> list[float]:
    """Retained times; also checks that every box still belongs to its point."""
    state = store._objects[KEY]
    assert len(state.local_boxes) == len(state.local_trajectory)
    for (_, x, y), box in zip(state.local_trajectory, state.local_boxes, strict=True):
        assert store.point_from_bbox(box) == (x, y)
    return [(point[0] - T0).total_seconds() for point in state.local_trajectory]


# --- pruning ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("last", "expected"),
    [(30.0, [0.0, 1.0, 30.0]), (30.000001, [1.0, 30.000001]), (31.0, [1.0, 31.0]), (90.0, [90.0])],
)
def test_point_exactly_at_the_retention_limit_is_kept(last, expected):
    store = TrajectoryStore(include_boxes=True)
    store.append_events([_event(0), _event(1), _event(last)])
    assert _seconds(store) == expected


def test_unacknowledged_record_keeps_its_last_point_until_acknowledged():
    store = TrajectoryStore(include_boxes=True, remove_after_seconds=600.0)
    watermark = store.append_events([_event(0), _event(1), _event(2)])
    store.sweep(_at(100))
    store.sweep(_at(101))
    assert _seconds(store) == [2.0]
    store.ack(watermark)
    store.sweep(_at(102))
    assert _seconds(store) == []
    store.append_events([_event(103)])
    assert _seconds(store) == [103.0]


def test_max_points_still_caps_the_trajectory_after_pruning():
    store = TrajectoryStore(include_boxes=True, max_points=3)
    store.append_events([_event(s) for s in range(5)])
    assert _seconds(store) == [2.0, 3.0, 4.0]
    store.append_events([_event(33.5)])
    assert _seconds(store) == [4.0, 33.5]
    store.append_events([_event(s) for s in (34, 35, 36)])
    assert _seconds(store) == [34.0, 35.0, 36.0]


def test_prune_ignores_a_current_time_that_is_not_a_datetime():
    store = TrajectoryStore(include_boxes=True)
    store.append_events([_event(0), _event(1)])
    store._prune_trajectory(store._objects[KEY], 1e12)
    assert _seconds(store) == [0.0, 1.0]


def test_earlier_snapshot_is_not_changed_by_later_pruning():
    store = TrajectoryStore(include_boxes=True)
    store.append_events([_event(0), _event(1)])
    taken = store.snapshot_since(0).objects[0]
    store.append_events([_event(60)])
    assert [point[0] for point in taken.local_trajectory] == [_at(0), _at(1)]
    assert len(taken.local_boxes) == 2


class _OldPruneStore(TrajectoryStore):
    """Reference copy of the pruning that rebuilt the whole deque."""

    def _prune_trajectory(self, state, current_timestamp):
        if not isinstance(current_timestamp, datetime):
            return
        cutoff = current_timestamp - timedelta(seconds=self._retention_seconds)
        retained = [
            point
            for point in state.local_trajectory
            if not isinstance(point[0], datetime) or point[0] >= cutoff
        ]
        if state.last_watermark > self._acknowledged_watermark and not retained and state.local_trajectory:
            retained = [state.local_trajectory[-1]]
        state.local_trajectory = deque(retained, maxlen=self._max_points)
        if state.local_boxes is not None:
            while len(state.local_boxes) > len(retained):
                state.local_boxes.popleft()


def test_random_pruning_matches_the_old_implementation():
    rng = random.Random(13)
    emptied = 0
    for _ in range(400):
        limits = {
            "include_boxes": rng.random() < 0.8,
            "max_points": rng.choice([1, 5, 4096]),
            "retention_seconds": 3.0,
            "remove_after_seconds": rng.choice([30.0, 600.0]),
        }
        new, old = TrajectoryStore(**limits), _OldPruneStore(**limits)
        now = 0.0
        for _ in range(rng.randint(1, 50)):
            action = rng.random()
            if action < 0.7:
                now += rng.choice([0.083, 0.083, 0.5, 3.0, 4.0])
                results = [store.append_events([{**_event(now), "updated_at": _at(now)}]) for store in (new, old)]
            elif action < 0.9:
                later = _at(now + rng.choice([-0.5, 0.0, 2.999, 3.0, 3.001, 9.0, 40.0]))
                results = [store.sweep(later) for store in (new, old)]
            else:
                watermark = max(0, new.snapshot_since(0).high_watermark - rng.randint(0, 3))
                results = [store.ack(watermark) for store in (new, old)]
            assert results[0] == results[1]
            assert new._objects == old._objects
            for state in new._objects.values():
                assert state.local_trajectory.maxlen == limits["max_points"]
                emptied += not state.local_trajectory
    assert emptied


# --- serialization ---------------------------------------------------------


def _stored_object(count: int = 5):
    store = TrajectoryStore(include_boxes=True)
    store.append_events([_event(s) for s in range(count)])
    return store.snapshot_since(0).objects[0]


def _outcome(obj):
    """Whole payload, or the full error; only the containers of the points are normalized."""
    try:
        payload = SERIALIZE(obj)
    except Exception as error:
        return type(error), str(error), getattr(error, "path", None)
    points = [
        (point[0], point[0].tzinfo is timezone.utc, type(point[1]), repr(point[1]), type(point[2]), repr(point[2]))
        for point in payload.pop("local_trajectory")
    ]
    return points, repr(payload)


def _assert_same_as_per_point(obj):
    new = _outcome(obj)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(engine, "_is_canonical_trajectory", lambda _points: False)
        assert new == _outcome(obj)


def test_store_trajectory_is_passed_through_without_per_point_work(monkeypatch):
    obj = _stored_object()
    paths = []
    original = engine.normalize_utc_timestamp

    def record(value, *, path, **kwargs):
        paths.append(path)
        return original(value, path=path, **kwargs)

    monkeypatch.setattr(engine, "normalize_utc_timestamp", record)
    assert SERIALIZE(obj)["local_trajectory"] is obj.local_trajectory
    assert paths and not [path for path in paths if "local_trajectory" in path]


def test_mcmot_reads_both_payload_forms_the_same(monkeypatch):
    obj = _stored_object()
    names = ("camera_id", "local_id", "class_name", "local_trajectory", "local_boxes", "revision", "watermark")

    def parse():
        payload = SERIALIZE(obj)
        return LocalTrajectorySnapshot.from_mapping({**{n: payload[n] for n in names}, "observed_at": _at(4)})

    new = parse()
    monkeypatch.setattr(engine, "_is_canonical_trajectory", lambda _points: False)
    assert new == parse()


GOOD = tuple((_at(i), 1.0 * i, 2.0) for i in range(3))


@pytest.mark.parametrize(
    "points",
    [
        list(GOOD),
        tuple(map(list, GOOD)),
        (GOOD[0], list(GOOD[1]), GOOD[2]),
        deque(GOOD),
        (),
        None,
    ],
    ids=["list", "tuple_of_lists", "one_list_point", "deque", "empty", "none"],
)
def test_only_tuples_of_tuples_are_passed_through(points):
    """A mutable container is still copied, so the payload never aliases it."""
    assert not engine._is_canonical_trajectory(points)
    obj = replace(_stored_object(), local_trajectory=points)
    _assert_same_as_per_point(obj)
    if points:
        payload = SERIALIZE(obj)["local_trajectory"]
        assert type(payload) is list and all(type(point) is list for point in payload)
        assert not {id(point) for point in payload} & {id(point) for point in points}


BAD_VALUES = [
    None,
    True,
    5,
    "1",
    float("nan"),
    float("inf"),
    10**400,
    _at(1).replace(tzinfo=None),
    _at(1).astimezone(timezone(timedelta(hours=8))),
    _at(1).astimezone(timezone(timedelta(0), "Z0")),
    _at(1).isoformat(),
    "yesterday",
    1.7e9,
    1e300,
    _at(0),
    _at(-1),
    datetime(1, 1, 1, tzinfo=timezone(timedelta(hours=8))),
]
BAD_POINTS = [None, 5, "abc", (), (_at(1), 1.0), (_at(1), 1.0, 2.0, 3.0), [_at(1), 1.0, 2.0]]


@pytest.mark.parametrize("position", [0, 1, 2])
@pytest.mark.parametrize("value", BAD_VALUES, ids=lambda value: repr(value)[:40])
def test_abnormal_value_matches_the_per_point_code(position, value):
    point = list(GOOD[1])
    point[position] = value
    points = (GOOD[0], tuple(point), GOOD[2])
    # Unix seconds and 1e300 are only abnormal as a timestamp.
    valid = position != 0 and value in (1.7e9, 1e300)
    assert engine._is_canonical_trajectory(points) == valid
    _assert_same_as_per_point(replace(_stored_object(), local_trajectory=points))


def test_altered_old_point_is_caught_after_a_valid_batch():
    obj = _stored_object()
    SERIALIZE(obj)
    points = list(obj.local_trajectory)
    points[1] = (_at(0), *points[1][1:])
    with pytest.raises(TrajectoryContractError) as caught:
        SERIALIZE(replace(obj, local_trajectory=tuple(points)))
    assert caught.value.path == "snapshot.local_trajectory[1][0]"


def test_random_serialization_matches_the_per_point_code():
    rng = random.Random(13)
    quick = 0
    errors = set()
    base = _stored_object()
    for _ in range(4000):
        points = [
            (_at(0.083 * i), rng.uniform(0, 2880), rng.uniform(0, 1616)) for i in range(rng.randint(0, 10))
        ]
        for _ in range(rng.choice([0, 0, 1, 2])):
            if not points:
                break
            index = rng.randrange(len(points))
            action = rng.randrange(4)
            if action == 0:
                points[index] = rng.choice(BAD_POINTS)
            elif action == 1:
                points[index] = points[rng.randrange(len(points))]
            elif isinstance(points[index], (tuple, list)) and len(points[index]) == 3:
                point = list(points[index])
                point[rng.randrange(3)] = rng.choice(BAD_VALUES)
                points[index] = rng.choice([tuple, tuple, list])(point)
        changes = {"local_trajectory": rng.choice([tuple, tuple, tuple, list])(points)}
        # Errors in other fields must keep their order relative to the trajectory.
        if rng.random() < 0.1:
            changes["class_name"] = rng.choice(["", None])
        if rng.random() < 0.1:
            changes["latest_timestamp"] = rng.choice(["yesterday", None, _at(1).replace(tzinfo=None)])
        if rng.random() < 0.1:
            changes["first_seen_at"] = rng.choice(["yesterday", None, float("nan")])
        obj = replace(base, **changes)
        quick += engine._is_canonical_trajectory(obj.local_trajectory)
        _assert_same_as_per_point(obj)
        outcome = _outcome(obj)
        if isinstance(outcome[0], type):
            errors.add(outcome[0].__name__)
    assert 800 < quick < 3200
    assert {"TimestampContractError", "TrajectoryContractError", "OverflowError"} <= errors


def test_object_without_a_trajectory_reports_the_same_error():
    _assert_same_as_per_point(SimpleNamespace(class_name="car", latest_timestamp=_at(0)))
