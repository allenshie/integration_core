"""Thread-safe in-memory trajectory storage for integration tasks.

The store uses a monotonically increasing watermark for each detection.  A
trajectory is identified by ``(camera_id, local_id)`` and its revision is
incremented for every accepted, non-duplicate detection belonging to that key.
"""

from __future__ import annotations

from collections import deque
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import math
import numbers
from threading import RLock
from typing import Any, Collection, Iterable, Literal, Mapping, Sequence, TypeAlias

from loguru import logger

from integration.api.untracked_report import UntrackedReport


TrajectoryPoint: TypeAlias = tuple[Any, float, float]
Point: TypeAlias = tuple[float, float]
BBox: TypeAlias = tuple[float, float, float, float]
ObjectKey: TypeAlias = tuple[str, str]
LifecycleState: TypeAlias = Literal["active", "idle", "grace", "expired", "removed"]

LOGGER = logger.bind(component=__name__)


class TrajectoryContractError(ValueError):
    """Raised when an event cannot satisfy the local trajectory contract."""

    error_type = "trajectory_contract_error"

    def __init__(self, reason: str, *, path: str) -> None:
        self.reason = reason
        self.path = path
        super().__init__(f"{self.error_type}: {reason} at {path}")


class TimestampContractError(TrajectoryContractError):
    """Raised when an App timestamp cannot satisfy the snapshot contract."""

    error_type = "timestamp_contract_error"


def normalize_utc_timestamp(
    value: Any,
    *,
    path: str,
    required: bool = True,
) -> datetime | None:
    """Normalize a timestamp to UTC, rejecting ambiguous local time."""

    if value is None:
        if required:
            raise TimestampContractError("timestamp is required", path=path)
        return None

    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise TimestampContractError(
                "naive datetime is not allowed; timezone-aware UTC input is required",
                path=path,
            )
        return value.astimezone(timezone.utc)

    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise TimestampContractError("timestamp must be ISO-8601", path=path) from exc
        return normalize_utc_timestamp(parsed, path=path)

    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise TimestampContractError(
            "timestamp must be datetime, ISO-8601 string, or Unix seconds",
            path=path,
        )
    numeric = float(value)
    if not math.isfinite(numeric):
        raise TimestampContractError("timestamp must be finite", path=path)
    try:
        return datetime.fromtimestamp(numeric, tz=timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise TimestampContractError("timestamp is outside supported range", path=path) from exc


@dataclass(frozen=True, slots=True)
class DetectionEvent:
    """A detection accepted by :class:`TrajectoryStore`.

    ``bbox`` is ``(left, top, right, bottom)``.  The stored point is the
    bottom-center of the box, which is the useful contact point for scene
    trajectories.  Mappings with the same field names are accepted too.
    """

    camera_id: str
    local_id: str | int
    bbox: Sequence[float]
    timestamp: Any = None
    class_name: str | None = None
    score: float | None = None
    feature: Any = None
    updated_at: Any = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class TrajectoryObject:
    """Immutable snapshot DTO for one camera/local-id pair."""

    camera_id: str
    local_id: str
    class_name: str
    first_seen_at: Any
    last_observed_at: Any
    last_updated_at: Any
    lifecycle_state: LifecycleState
    latest_timestamp: Any
    revision: int
    local_trajectory: tuple[TrajectoryPoint, ...]
    latest_metadata: Mapping[str, Any]
    latest_bbox: BBox
    latest_point: Point
    ema_point: Point
    latest_score: float | None
    latest_feature: Any
    last_watermark: int
    watermark: int
    # One box per trajectory point; None unless the store keeps them.
    local_boxes: tuple[BBox, ...] | None = None

    @property
    def state(self) -> LifecycleState:
        """Compatibility alias for callers that use a short lifecycle name."""
        return self.lifecycle_state

    @property
    def raw_local_trajectory(self) -> tuple[TrajectoryPoint, ...]:
        """The unmodified local trajectory source of truth."""
        return self.local_trajectory


@dataclass(frozen=True, slots=True)
class TrajectorySnapshot:
    """A consistent view of objects changed after a supplied watermark."""

    objects: tuple[TrajectoryObject, ...]
    high_watermark: int


@dataclass(frozen=True, slots=True)
class LifecycleTransition:
    """A lifecycle transition emitted by :meth:`TrajectoryStore.sweep`."""

    camera_id: str
    local_id: str
    previous_state: LifecycleState
    state: LifecycleState
    at: Any


@dataclass(frozen=True, slots=True)
class TrajectorySweepResult:
    """Summary of a lifecycle sweep."""

    transitions: tuple[LifecycleTransition, ...]
    removed: tuple[ObjectKey, ...]


@dataclass(slots=True)
class _TrajectoryState:
    camera_id: str
    local_id: str
    revision: int
    class_name: str
    first_seen_at: Any
    last_observed_at: Any
    last_updated_at: Any
    lifecycle_state: LifecycleState
    latest_timestamp: Any
    local_trajectory: deque[TrajectoryPoint]
    latest_metadata: dict[str, Any]
    latest_bbox: BBox
    latest_point: Point
    ema_point: Point
    latest_score: float | None
    latest_feature: Any
    last_watermark: int
    # Boxes of ``local_trajectory``, same length; None unless the store keeps them.
    local_boxes: deque[BBox] | None = None


class TrajectoryStore:
    """An in-memory, thread-safe trajectory store.

    ``retention_seconds`` is the semantic trajectory retention window.
    ``max_points`` is only a safety cap.  Object record retention is managed
    independently by :meth:`sweep`; acknowledgement advances the consumer
    watermark and never removes object state.
    ``include_boxes`` also keeps the box of every retained point, which MCMOT
    needs for ``policies.continuity.edge_cut``.
    """

    def __init__(
        self,
        retention: int | None = None,
        ema_alpha: float | None = None,
        retention_seconds: float | None = None,
        max_points: int = 4096,
        idle_after_seconds: float = 5.0,
        grace_after_seconds: float = 15.0,
        expire_after_seconds: float = 30.0,
        remove_after_seconds: float = 60.0,
        max_removed_records: int = 1024,
        include_boxes: bool = False,
    ) -> None:
        if retention is not None:
            # ``retention`` was the old fixed-point API.  Keep it as a
            # compatibility alias for the safety cap, while the time window
            # remains the primary retention semantic.
            if isinstance(retention, bool) or not isinstance(retention, int):
                raise TypeError("retention must be an integer")
            if retention <= 0:
                raise ValueError("retention must be a positive integer")
            max_points = retention
        if isinstance(max_points, bool) or not isinstance(max_points, int) or max_points <= 0:
            raise ValueError("max_points must be a positive integer")
        if retention_seconds is None:
            retention_seconds = 30.0
        if not math.isfinite(float(retention_seconds)) or float(retention_seconds) <= 0:
            raise ValueError("retention_seconds must be positive")
        thresholds = (
            idle_after_seconds,
            grace_after_seconds,
            expire_after_seconds,
            remove_after_seconds,
        )
        if any(not math.isfinite(float(value)) or float(value) < 0 for value in thresholds):
            raise ValueError("lifecycle thresholds must be finite and non-negative")
        if not idle_after_seconds <= grace_after_seconds <= expire_after_seconds <= remove_after_seconds:
            raise ValueError("lifecycle thresholds must be non-decreasing")
        if isinstance(max_removed_records, bool) or not isinstance(max_removed_records, int) or max_removed_records <= 0:
            raise ValueError("max_removed_records must be a positive integer")

        self._max_points = max_points
        self._retention_seconds = float(retention_seconds)
        # ``ema_alpha`` is accepted for API compatibility only.  Raw points
        # are never replaced by a smoothed value in this store.
        _ = ema_alpha
        self._idle_after_seconds = float(idle_after_seconds)
        self._grace_after_seconds = float(grace_after_seconds)
        self._expire_after_seconds = float(expire_after_seconds)
        self._remove_after_seconds = float(remove_after_seconds)
        self._max_removed_records = max_removed_records
        self._include_boxes = bool(include_boxes)
        self._lock = RLock()
        self._objects: dict[ObjectKey, _TrajectoryState] = {}
        self._removed: deque[tuple[ObjectKey, Any]] = deque(maxlen=max_removed_records)
        self._watermark = 0
        self._acknowledged_watermark = 0
        self._untracked = UntrackedReport()

    def append_events(self, events: Iterable[DetectionEvent | Mapping[str, Any]]) -> int:
        """Append detections and return the resulting high watermark.

        Events are normalized before mutating the store, so malformed input
        or an invalid per-object timestamp sequence cannot leave a partially
        appended batch behind.  Idempotent duplicates are removed during the
        preflight and therefore do not consume a revision or watermark.
        """

        return self._append(events)

    def _append(
        self,
        events: Iterable[DetectionEvent | Mapping[str, Any]],
        *,
        shared: Any = None,
    ) -> int:
        """Append events; ``shared`` is a value the store already owns a copy of."""

        normalized = [self._normalize_event(event, shared=shared) for event in events]
        if not normalized:
            with self._lock:
                return self._watermark

        with self._lock:
            accepted = self._preflight_append(normalized)
            for event in accepted:
                self._append_normalized_event(event)

            return self._watermark

    def _preflight_append(self, events: Sequence[DetectionEvent]) -> list[DetectionEvent]:
        """Validate ordering/conflicts before changing any store state."""

        latest_by_key: dict[ObjectKey, tuple[datetime, BBox, Point]] = {}
        accepted: list[DetectionEvent] = []
        for index, event in enumerate(events):
            assert event.timestamp is not None
            key = (event.camera_id, event.local_id)
            point = self.point_from_bbox(event.bbox)
            latest = latest_by_key.get(key)
            if latest is None:
                state = self._objects.get(key)
                if state is not None:
                    latest = (
                        state.latest_timestamp,
                        state.latest_bbox,
                        state.latest_point,
                    )

            if latest is None:
                latest_by_key[key] = (event.timestamp, event.bbox, point)
                accepted.append(event)
                continue

            latest_timestamp, latest_bbox, latest_point = latest
            if event.timestamp < latest_timestamp:
                reason = "timestamp is older than the latest timestamp for this local object"
                LOGGER.warning(
                    "reject trajectory event "
                    f"camera_id={event.camera_id} local_id={event.local_id} "
                    f"reason={reason} path=events[{index}].timestamp"
                )
                raise TrajectoryContractError(
                    reason,
                    path=f"events[{index}].timestamp",
                )
            if event.timestamp == latest_timestamp:
                if event.bbox == latest_bbox and point == latest_point:
                    # Exact replay of the latest point.  It is intentionally
                    # not added to ``accepted`` and consumes no revision or
                    # watermark.
                    continue
                reason = "conflicting duplicate timestamp has a different bbox or bottom-center point"
                LOGGER.warning(
                    "reject trajectory event "
                    f"camera_id={event.camera_id} local_id={event.local_id} "
                    f"reason={reason} path=events[{index}].timestamp"
                )
                raise TrajectoryContractError(
                    reason,
                    path=f"events[{index}].timestamp",
                )

            latest_by_key[key] = (event.timestamp, event.bbox, point)
            accepted.append(event)

        return accepted

    def _append_normalized_event(self, event: DetectionEvent) -> None:
        """Append one already-normalized, preflighted event."""

        assert event.timestamp is not None
        self._watermark += 1
        key = (event.camera_id, event.local_id)
        state = self._objects.get(key)
        if state is None:
            point = self.point_from_bbox(event.bbox)
            state = _TrajectoryState(
                camera_id=event.camera_id,
                local_id=event.local_id,
                revision=0,
                class_name=event.class_name,
                first_seen_at=event.timestamp,
                last_observed_at=event.timestamp,
                last_updated_at=event.updated_at or self._now(),
                lifecycle_state="active",
                latest_timestamp=event.timestamp,
                local_trajectory=deque(maxlen=self._max_points),
                latest_metadata={},
                latest_bbox=event.bbox,
                latest_point=point,
                ema_point=point,
                latest_score=event.score,
                latest_feature=event.feature,
                last_watermark=0,
                local_boxes=deque(maxlen=self._max_points) if self._include_boxes else None,
            )
            self._objects[key] = state

        point = self.point_from_bbox(event.bbox)
        state.revision += 1
        state.local_trajectory.append((event.timestamp, point[0], point[1]))
        if state.local_boxes is not None:
            state.local_boxes.append(event.bbox)
        self._prune_trajectory(state, event.timestamp)
        state.class_name = event.class_name
        if state.first_seen_at is None:
            state.first_seen_at = event.timestamp
        state.last_observed_at = event.timestamp
        state.last_updated_at = event.updated_at or self._now()
        state.lifecycle_state = "active"
        state.latest_timestamp = event.timestamp
        # ``_normalize_event`` already detached both values from the caller.
        state.latest_metadata = event.metadata
        state.latest_bbox = event.bbox
        state.latest_point = point
        # Keep the legacy field aligned to the latest raw point.  No EMA is
        # applied, so raw trajectory remains lossless.
        state.ema_point = point
        state.latest_score = event.score
        state.latest_feature = event.feature
        state.last_watermark = self._watermark

    def sweep(
        self,
        now: Any | None = None,
        *,
        idle_after_seconds: float | None = None,
        grace_after_seconds: float | None = None,
        expire_after_seconds: float | None = None,
        remove_after_seconds: float | None = None,
    ) -> TrajectorySweepResult:
        """Advance lifecycle state and reclaim records past record retention.

        This is explicit store maintenance, independent of MCMOT cadence.
        Trajectory point retention and object record retention are separate:
        points are pruned on append, while records are removed only here.
        """
        now = normalize_utc_timestamp(now or self._now(), path="sweep.now")
        assert now is not None
        thresholds = (
            self._idle_after_seconds if idle_after_seconds is None else float(idle_after_seconds),
            self._grace_after_seconds if grace_after_seconds is None else float(grace_after_seconds),
            self._expire_after_seconds if expire_after_seconds is None else float(expire_after_seconds),
            self._remove_after_seconds if remove_after_seconds is None else float(remove_after_seconds),
        )
        if any(value < 0 or not math.isfinite(value) for value in thresholds):
            raise ValueError("lifecycle thresholds must be finite and non-negative")
        if not thresholds[0] <= thresholds[1] <= thresholds[2] <= thresholds[3]:
            raise ValueError("lifecycle thresholds must be non-decreasing")

        transitions: list[LifecycleTransition] = []
        removed: list[ObjectKey] = []
        with self._lock:
            for key, state in list(self._objects.items()):
                # Point retention is evaluated independently from object
                # record retention, so a no-event maintenance cycle still
                # bounds trajectory memory.
                self._prune_trajectory(state, now)
                age = self._age_seconds(state.last_observed_at, now)
                if age <= thresholds[0]:
                    next_state: LifecycleState = "active"
                elif age <= thresholds[1]:
                    next_state = "idle"
                elif age <= thresholds[2]:
                    next_state = "grace"
                elif age <= thresholds[3]:
                    next_state = "expired"
                elif state.last_watermark <= self._acknowledged_watermark:
                    next_state = "removed"
                else:
                    # An expired record with an unacknowledged revision is
                    # retained for retry.  It can be reclaimed only after the
                    # consumer acknowledges that revision.
                    next_state = "expired"

                previous_state = state.lifecycle_state
                if next_state == "removed":
                    transitions.append(
                        LifecycleTransition(
                            camera_id=state.camera_id,
                            local_id=state.local_id,
                            previous_state=previous_state,
                            state="removed",
                            at=now,
                        )
                    )
                    state.lifecycle_state = "removed"
                    removed.append(key)
                    self._removed.append((key, now))
                    del self._objects[key]
                    continue

                if next_state != previous_state:
                    state.lifecycle_state = next_state
                    transitions.append(
                        LifecycleTransition(
                            camera_id=state.camera_id,
                            local_id=state.local_id,
                            previous_state=previous_state,
                            state=next_state,
                            at=now,
                        )
                    )
        return TrajectorySweepResult(tuple(transitions), tuple(removed))

    def maintenance(self, now: Any | None = None) -> TrajectorySweepResult:
        """Run lifecycle and retention maintenance independently of ingestion.

        The store intentionally has no knowledge of MCMOT cadence.  Its only
        deletion gate is the consumer acknowledgement watermark maintained by
        :meth:`ack`.
        """
        with self._lock:
            untracked = self._untracked.pop_due()
        if untracked is not None:
            LOGGER.info(untracked)
        return self.sweep(now)

    def lifecycle_state(self, camera_id: str, local_id: str | int) -> LifecycleState:
        """Return current lifecycle state, including bounded removed tombstones."""
        key = (str(camera_id), str(local_id))
        with self._lock:
            state = self._objects.get(key)
            if state is not None:
                return state.lifecycle_state
            if any(removed_key == key for removed_key, _at in self._removed):
                return "removed"
            raise KeyError(key)

    def object_count(self) -> int:
        """Return live object-record count, excluding removed tombstones."""
        with self._lock:
            return len(self._objects)

    def snapshot_since(
        self,
        watermark: int,
        class_names: Collection[str] | None = None,
    ) -> TrajectorySnapshot:
        """Return the latest state for objects revised after ``watermark``.

        The returned DTOs own their trajectory and metadata copies, so callers
        may inspect or modify them without racing with future appends.

        ``class_names`` limits the result to objects of those classes, and
        filtered objects are not copied.  ``None`` applies no filter, while an
        empty collection returns no objects.  ``high_watermark`` always covers
        the whole store, so callers can use it as their next starting point.
        """

        watermark = self._validate_watermark(watermark)
        # 【重要節點：單一字串也是 Collection，in 會變成子字串比對，必須拒絕】
        if isinstance(class_names, str):
            raise TypeError("class_names must be a collection of strings, not a string")
        with self._lock:
            objects = tuple(
                self._snapshot_object(state)
                for state in self._objects.values()
                if state.last_watermark > watermark
                and (class_names is None or state.class_name in class_names)
            )
            return TrajectorySnapshot(objects=objects, high_watermark=self._watermark)

    def ack(self, watermark: int) -> int:
        """Advance the acknowledged watermark and return newly acked events.

        The watermark is clamped to the current high watermark.  Object state
        is deliberately not deleted, and a newer revision remains visible even
        when an older snapshot is acknowledged.
        """

        watermark = self._validate_watermark(watermark)
        with self._lock:
            target = min(watermark, self._watermark)
            if target <= self._acknowledged_watermark:
                return 0
            acknowledged = target - self._acknowledged_watermark
            self._acknowledged_watermark = target
            return acknowledged

    @property
    def acknowledged_watermark(self) -> int:
        """Return the highest revision acknowledged by the consumer."""
        with self._lock:
            return self._acknowledged_watermark

    @staticmethod
    def point_from_bbox(bbox: Sequence[float]) -> Point:
        """Calculate a bottom-center point from ``(left, top, right, bottom)``."""

        if len(bbox) != 4:
            raise ValueError("bbox must contain four coordinates")
        values = tuple(float(value) for value in bbox)
        if not all(math.isfinite(value) for value in values):
            raise ValueError("bbox coordinates must be finite")
        left, _top, right, bottom = values
        return ((left + right) / 2.0, bottom)

    @staticmethod
    def _validate_watermark(watermark: int) -> int:
        if isinstance(watermark, bool) or not isinstance(watermark, int):
            raise TypeError("watermark must be an integer")
        if watermark < 0:
            raise ValueError("watermark must be non-negative")
        return watermark

    def _prune_trajectory(self, state: _TrajectoryState, current_timestamp: Any) -> None:
        if not isinstance(current_timestamp, datetime):
            return
        cutoff = current_timestamp - timedelta(seconds=self._retention_seconds)
        points = state.local_trajectory
        # A failed MCMOT attempt leaves the object's revision unacknowledged
        # for retry.  Keep the latest real point as retry evidence even when
        # the normal time window has expired; the deque maxlen still bounds
        # memory usage and acknowledged records retain normal pruning.
        keep = 1 if state.last_watermark > self._acknowledged_watermark else 0
        # Timestamps are strictly increasing, so only the oldest points go.
        while len(points) > keep and points[0][0] < cutoff:
            points.popleft()
        if state.local_boxes is not None:
            while len(state.local_boxes) > len(points):
                state.local_boxes.popleft()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _age_seconds(observed_at: Any, now: Any) -> float:
        if not isinstance(observed_at, datetime) or not isinstance(now, datetime):
            return 0.0
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise TimestampContractError("naive datetime is not allowed", path="last_observed_at")
        if now.tzinfo is None or now.utcoffset() is None:
            raise TimestampContractError("naive datetime is not allowed", path="sweep.now")
        return max(
            0.0,
            (now.astimezone(timezone.utc) - observed_at.astimezone(timezone.utc)).total_seconds(),
        )

    @classmethod
    def _normalize_event(
        cls, event: DetectionEvent | Mapping[str, Any], *, shared: Any = None
    ) -> DetectionEvent:
        if isinstance(event, DetectionEvent):
            camera_id = event.camera_id
            local_id = event.local_id
            bbox = event.bbox
            timestamp = event.timestamp
            class_name = event.class_name
            score = event.score
            feature = event.feature
            updated_at = event.updated_at
            metadata: dict[str, Any] = dict(event.metadata)
        elif isinstance(event, Mapping):
            data = dict(event)
            camera_id = cls._pop_alias(data, ("camera_id", "camera"))
            local_id = cls._pop_alias(data, ("local_id", "track_id", "id"))
            bbox = cls._pop_alias(data, ("bbox", "box"))
            timestamp = cls._pop_alias(data, ("timestamp", "ts", "time"))
            class_name = cls._pop_alias(data, ("class_name", "label"))
            score = cls._pop_alias(data, ("score", "confidence"))
            feature = data.pop("feature", None)
            updated_at = cls._pop_alias(data, ("updated_at", "ingested_at"))
            supplied_metadata = data.pop("metadata", data.pop("meta", None))
            metadata = dict(supplied_metadata) if isinstance(supplied_metadata, Mapping) else {}
            metadata.update(data)
        else:
            raise TypeError("events must contain DetectionEvent or mapping values")

        if camera_id is None or str(camera_id) == "":
            raise ValueError("camera_id is required")
        if local_id is None or str(local_id) == "":
            raise ValueError("local_id is required")
        if bbox is None:
            raise ValueError("bbox is required")
        if not isinstance(class_name, str) or not class_name.strip():
            raise TrajectoryContractError(
                "class_name or label must be a non-empty string",
                path="class_name",
            )

        normalized_bbox = cls._normalize_bbox(bbox)
        timestamp = cls._normalize_timestamp(timestamp, path="timestamp", required=True)
        updated_at = cls._normalize_timestamp(updated_at, path="updated_at", required=False)
        # An edge-provided global_id is an external annotation, never part of
        # the App's formal local-trajectory record.  Formal IDs are assigned by
        # Gallery after matching; dropping the annotation here also prevents a
        # legacy event from overriding a Gallery binding through metadata.
        metadata.pop("global_id", None)
        if timestamp is not None:
            metadata.setdefault("timestamp", timestamp)
        return DetectionEvent(
            camera_id=str(camera_id),
            local_id=str(local_id),
            bbox=normalized_bbox,
            timestamp=timestamp,
            class_name=class_name,
            score=float(score) if score is not None else None,
            feature=deepcopy(feature),
            updated_at=updated_at,
            # The memo leaves ``shared`` as is; everything else is detached from the caller.
            metadata=deepcopy(metadata, {} if shared is None else {id(shared): shared}),
        )

    def append_edge_events(self, events: Iterable[Mapping[str, Any]]) -> int:
        """Append trackable detections from normalized edge events.

        Edge can legitimately emit detections without a tracker identity.  A
        detection without ``local_id``/``track_id`` cannot form a trajectory,
        so it is excluded at this edge-to-trajectory adapter boundary instead
        of being allowed to fail the whole ingestion batch.
        """

        for event in events:
            if not isinstance(event, Mapping):
                LOGGER.warning(
                    "skip malformed edge event reason=event must be a mapping "
                    f"event_type={type(event).__name__}"
                )
                continue
            event_data = dict(event)
            detections = event_data.pop("detections", None)
            if not detections:
                continue
            # One copy per edge event, shared by its detections.  The store never
            # edits it and snapshots copy it again, so callers cannot see the sharing.
            models = None
            if event_data.get("models"):
                # The top-level key is what ends up in ``latest_metadata``.
                models = event_data["models"] = deepcopy(event_data["models"])
            for detection_index, detection in enumerate(detections):
                if not isinstance(detection, Mapping):
                    camera_id = str(event.get("camera_id") or "<unknown>")
                    LOGGER.warning(
                        "skip edge detection without mapping shape "
                        f"camera_id={camera_id} session_id={event.get('session_id')} "
                        f"frame_seq={event.get('frame_seq')} detection_index={detection_index}"
                    )
                    continue

                local_id = self._resolve_edge_local_id(detection)
                if local_id is None:
                    camera_id = str(event.get("camera_id") or "<unknown>")
                    # Expected until the edge tracker confirms the track; summed up by maintenance().
                    with self._lock:
                        self._untracked.add(camera_id)
                    LOGGER.debug(
                        "skip untracked edge detection "
                        f"camera_id={camera_id} session_id={event.get('session_id')} "
                        f"frame_seq={event.get('frame_seq')} detection_index={detection_index} "
                        f"class_name={detection.get('class_name') or detection.get('label') or '<unknown>'}"
                    )
                    continue

                merged = dict(event_data)
                merged.update(detection)
                # Store the resolved identity explicitly.  This also handles
                # payloads that contain ``local_id=None`` alongside a valid
                # ``track_id`` alias.
                merged["local_id"] = local_id
                merged["timestamp"] = event.get("capture_ts") or event.get("timestamp")
                merged["camera_id"] = event.get("camera_id")
                merged["metadata"] = {
                    "session_id": event.get("session_id"),
                    "frame_seq": event.get("frame_seq"),
                    "models": models or [],
                }
                try:
                    self._append([merged], shared=models)
                except (TypeError, ValueError) as exc:
                    camera_id = str(event.get("camera_id") or "<unknown>")
                    LOGGER.warning(
                        "skip malformed edge detection "
                        f"camera_id={camera_id} session_id={event.get('session_id')} "
                        f"frame_seq={event.get('frame_seq')} detection_index={detection_index} "
                        f"reason={exc}"
                    )

        with self._lock:
            return self._watermark

    @staticmethod
    def _pop_alias(data: dict[str, Any], names: Sequence[str]) -> Any:
        """Pop one canonical/legacy alias while preserving non-null fallbacks."""

        selected = None
        for name in names:
            if name not in data:
                continue
            value = data.pop(name)
            if selected is None:
                selected = value
            if value is not None:
                return value
        return selected

    @staticmethod
    def _resolve_edge_local_id(detection: Mapping[str, Any]) -> Any:
        """Return the first non-empty identity alias from an edge detection."""

        for field_name in ("local_id", "track_id", "id"):
            value = detection.get(field_name)
            if value is not None and str(value).strip():
                return value
        return None

    @staticmethod
    def _normalize_bbox(bbox: Sequence[float]) -> BBox:
        try:
            values = tuple(float(value) for value in bbox)
        except (TypeError, ValueError) as exc:
            raise ValueError("bbox must contain numeric coordinates") from exc
        if len(values) != 4:
            raise ValueError("bbox must contain four coordinates")
        if not all(math.isfinite(value) for value in values):
            raise ValueError("bbox coordinates must be finite")
        return values  # type: ignore[return-value]

    @staticmethod
    def _normalize_timestamp(
        value: Any,
        *,
        path: str,
        required: bool,
    ) -> datetime | None:
        return normalize_utc_timestamp(value, path=path, required=required)

    @staticmethod
    def _snapshot_object(state: _TrajectoryState) -> TrajectoryObject:
        return TrajectoryObject(
            camera_id=state.camera_id,
            local_id=state.local_id,
            class_name=state.class_name,
            first_seen_at=deepcopy(state.first_seen_at),
            last_observed_at=deepcopy(state.last_observed_at),
            last_updated_at=deepcopy(state.last_updated_at),
            lifecycle_state=state.lifecycle_state,
            latest_timestamp=deepcopy(state.latest_timestamp),
            revision=state.revision,
            local_trajectory=tuple(state.local_trajectory),
            latest_metadata=deepcopy(state.latest_metadata),
            latest_bbox=state.latest_bbox,
            latest_point=state.latest_point,
            ema_point=state.ema_point,
            latest_score=state.latest_score,
            latest_feature=deepcopy(state.latest_feature),
            last_watermark=state.last_watermark,
            watermark=state.last_watermark,
            local_boxes=None if state.local_boxes is None else tuple(state.local_boxes),
        )


__all__ = [
    "BBox",
    "DetectionEvent",
    "ObjectKey",
    "Point",
    "LifecycleState",
    "LifecycleTransition",
    "TrajectoryPoint",
    "TrajectoryObject",
    "TrajectorySnapshot",
    "TrajectorySweepResult",
    "TrajectoryContractError",
    "TrajectoryStore",
    "TimestampContractError",
    "normalize_utc_timestamp",
]
