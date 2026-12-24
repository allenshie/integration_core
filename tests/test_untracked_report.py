"""沒有追蹤編號的偵測框：逐筆只寫 DEBUG，每段時間合併成一行 INFO。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from loguru import logger

from integration.api import untracked_report
from integration.api.trajectory_store import TrajectoryStore

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(untracked_report, "monotonic", lambda: now[0])
    return now


@pytest.fixture
def records():
    found: list[tuple[str, str]] = []
    handler_id = logger.add(lambda m: found.append((m.record["level"].name, m.record["message"])), level="DEBUG")
    yield found
    logger.remove(handler_id)


def _event(camera_id: str, seq: int, untracked: int, detection: object = None) -> dict:
    box = {"track_id": None, "class_name": "car", "score": 0.6, "bbox": [0, 0, 10, 10]}
    return {
        "camera_id": camera_id,
        "session_id": "s",
        "frame_seq": seq,
        "capture_ts": T0 + timedelta(seconds=seq),
        "detections": [dict(box) for _ in range(untracked)] if detection is None else [detection],
    }


def _lines(records, level):
    return [message for name, message in records if name == level]


def test_untracked_detections_become_one_line_per_window(clock, records):
    store = TrajectoryStore()
    store.append_edge_events([_event("cam-b", 1, 2), _event("cam-a", 1, 1)])
    clock[0] += 59.9
    store.append_edge_events([_event("cam-b", 2, 1)])
    store.maintenance()
    assert _lines(records, "INFO") == []

    clock[0] += 0.1
    store.maintenance()  # 沒有新事件時也會輸出，不會把舊的數量留到很久以後

    assert _lines(records, "INFO") == ["untracked_edge_detections window=60s total=4 cam-a=1 cam-b=3"]
    assert _lines(records, "WARNING") == []
    assert len(_lines(records, "DEBUG")) == 4


def test_window_restarts_and_stays_silent_without_untracked_detections(clock, records):
    store = TrajectoryStore()
    store.append_edge_events([_event("cam-a", 1, 1)])
    clock[0] += 60
    store.maintenance()
    clock[0] += 600
    store.maintenance()
    assert len(_lines(records, "INFO")) == 1

    store.append_edge_events([_event("cam-a", 2, 1)])
    store.maintenance()
    assert len(_lines(records, "INFO")) == 1
    clock[0] += 60
    store.maintenance()
    assert _lines(records, "INFO")[1:] == ["untracked_edge_detections window=60s total=1 cam-a=1"]


@pytest.mark.parametrize("detection", ["not a mapping", {"track_id": 1, "class_name": "car", "bbox": [1, 2]}])
def test_malformed_detections_still_warn_immediately(clock, records, detection):
    TrajectoryStore().append_edge_events([_event("cam-a", 1, 0, detection)])

    (warning,) = _lines(records, "WARNING")
    assert "camera_id=cam-a" in warning and "frame_seq=1" in warning
