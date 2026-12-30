"""Copy behaviour of the trajectory store write path."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from integration.api.trajectory_store import TrajectoryStore


class _CountingModel(dict):
    """A model entry that counts how often it is deep-copied."""

    copies = 0

    def __deepcopy__(self, memo):
        type(self).copies += 1
        return _CountingModel(self)


def _edge_event(models: list, detections: int = 3) -> dict:
    captured = datetime.now(timezone.utc) - timedelta(seconds=1)
    return {
        "camera_id": "cam-1",
        "session_id": "session-1",
        "frame_seq": 1,
        "capture_ts": captured,
        "models": models,
        "detections": [
            {
                "track_id": local_id,
                "class_name": "person",
                "bbox": [1, 2, 11, 20],
                "attributes": {"tags": ["a"]},
            }
            for local_id in range(detections)
        ],
    }


def test_models_are_copied_once_per_edge_event():
    _CountingModel.copies = 0
    store = TrajectoryStore()

    store.append_edge_events([_edge_event([_CountingModel(name="m")])])

    assert _CountingModel.copies == 1


def test_mutating_the_edge_event_afterwards_does_not_change_the_store():
    models = [{"name": "m"}]
    event = _edge_event(models)
    store = TrajectoryStore()
    store.append_edge_events([event])

    models[0]["name"] = "changed"
    models.append({"name": "extra"})
    event["detections"][0]["attributes"]["tags"].append("changed")

    for item in store.snapshot_since(0).objects:
        assert item.latest_metadata["models"] == [{"name": "m"}]
        assert item.latest_metadata["attributes"] == {"tags": ["a"]}


def test_mutating_appended_metadata_and_feature_does_not_change_the_store():
    metadata = {"nested": {"values": [1]}}
    feature = [0.5]
    store = TrajectoryStore()
    store.append_events(
        [
            {
                "camera_id": "cam-1",
                "local_id": 1,
                "class_name": "person",
                "bbox": [1, 2, 11, 20],
                "timestamp": datetime.now(timezone.utc),
                "metadata": metadata,
                "feature": feature,
            }
        ]
    )

    metadata["nested"]["values"].append(2)
    feature.append(1.0)

    stored = store.snapshot_since(0).objects[0]
    assert stored.latest_metadata["nested"] == {"values": [1]}
    assert stored.latest_feature == [0.5]


def test_mutating_a_snapshot_does_not_change_the_store():
    store = TrajectoryStore()
    store.append_edge_events([_edge_event([{"name": "m"}])])

    store.snapshot_since(0).objects[0].latest_metadata["models"].append({"name": "x"})

    for item in store.snapshot_since(0).objects:
        assert item.latest_metadata["models"] == [{"name": "m"}]
