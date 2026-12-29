"""Adapter around the external MCMOT package."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import islice, repeat
import math
from operator import attrgetter, is_, lt
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Sequence

from loguru import logger as loguru_logger

from integration.api.trajectory_store import (
    TimestampContractError,
    TrajectoryContractError,
    normalize_utc_timestamp,
)
from integration.utils.paths import get_config_root


def _is_canonical_trajectory(points: Any) -> bool:
    """Return whether every point is already in the form sent to MCMOT.

    The whole trajectory is resent every batch and the store has normalized it,
    so all points are checked at once instead of one by one.  Only tuples of
    tuples qualify because the caller hands them out without a copy.  Never
    raises: anything else is left to the per-point code, which normalizes it or
    reports the error.

    Keep this out of ``trajectory_store``: the replay tool replaces ``datetime``
    there, which would make the exact type checks fail.
    """
    if type(points) is not tuple or not points:
        return False
    if not all(map(is_, map(type, points), repeat(tuple))) or set(map(len, points)) != {3}:
        return False
    timestamps, xs, ys = zip(*points)
    return (
        all(map(is_, map(type, timestamps), repeat(datetime)))
        and all(map(is_, map(attrgetter("tzinfo"), timestamps), repeat(timezone.utc)))
        and all(map(lt, timestamps, islice(timestamps, 1, None)))
        and all(map(is_, map(type, xs), repeat(float)))
        and all(map(is_, map(type, ys), repeat(float)))
        and all(map(math.isfinite, xs))
        and all(map(math.isfinite, ys))
    )


@dataclass
class MCMOTResult:
    tracked_objects: List[Dict[str, Any]]
    global_objects: List[Dict[str, Any]]
    success: bool = True
    matching_performed: bool = True
    committed_watermark: int | None = None
    reason: str | None = None
    attempt_report: Any | None = None


class MCMOTEngine:
    """Adapter that feeds integration events into the external MCMOT engine."""

    def __init__(
        self,
        tracking_config: str | None = None,
        camera_config: str | None = None,
        logger: Any | None = None,
    ) -> None:
        self._log = logger or loguru_logger.bind(component="integration.mcmot.engine")
        self._tracking_config_path = self._resolve_config_path(
            tracking_config,
            "MCMOT_TRACKING_CONFIG_PATH",
        )
        self._camera_config_path = self._resolve_config_path(
            camera_config,
            "MCMOT_CAMERA_CONFIG_PATH",
        )
        self._engine = self._initialize_engine(
            self._tracking_config_path,
            self._camera_config_path,
        )
        self.config = self._engine.config
        self._last_successful_watermark = int(
            getattr(self._engine, "last_successful_watermark", 0) or 0
        )
        self._last_attempt_report: Any | None = None
        # global_id → 已放進 new_points 的最新一點時間
        self._last_sent_at: Dict[Any, datetime] = {}
        camera_count = len(getattr(self.config, "cameras", []) or [])
        self._log.info(f"MC-MOT engine ready with {camera_count} cameras")

    @property
    def last_successful_watermark(self) -> int:
        return int(
            getattr(self._engine, "last_successful_watermark", self._last_successful_watermark)
            or self._last_successful_watermark
        )

    def is_matching_due(self) -> bool:
        """Ask MCMOT whether a matching attempt should be started."""
        checker = getattr(self._engine, "is_matching_due", None)
        if not callable(checker):
            # Keep compatibility with older external MCMOT builds; they still
            # perform their own cadence decision inside process_trajectory_snapshot.
            return True
        return bool(checker())

    def maintain(self) -> None:
        """Run MCMOT lifecycle maintenance without reading a snapshot."""
        maintainer = getattr(self._engine, "maintain", None)
        if callable(maintainer):
            maintainer()

    def get_all_global_objects(self) -> List[Dict[str, Any]]:
        """Return the current global objects for a cadence-skipped cycle."""
        getter = getattr(self._engine, "get_all_global_objects", None)
        if not callable(getter):
            return []
        return self._serialize_batch_global(getter() or [])

    @property
    def last_attempt_report(self) -> Any | None:
        """Return the latest typed attempt report for exception reporting."""
        return self._last_attempt_report

    def process_trajectory_snapshot(self, snapshot: Any) -> MCMOTResult:
        """將完整軌跡快照交給 MCMOT library 的協調流程。

        ``self._engine`` 是 MCMOT library 的 ``MCMOT`` facade；此處呼叫
        ``process_trajectory_snapshot()`` 後，會由 facade 轉交給
        ``MCMOTCoordinator.process_trajectory_snapshot()``。App adapter
        只負責資料格式轉換與結果反序列化，不在此處拆 camera 或執行 matching。
        """
        self._last_attempt_report = None
        objects = [self._serialize_trajectory_object(obj) for obj in snapshot.objects]
        high_watermark = int(snapshot.high_watermark)
        # 這是 App → MCMOT facade → MCMOTCoordinator 的正式 typed snapshot 入口。
        processor = getattr(self._engine, "process_trajectory_snapshot", None)
        if processor is None:
            raise RuntimeError("MCMOT library does not expose process_trajectory_snapshot")

        raw_result = processor(objects=objects, high_watermark=high_watermark)
        if isinstance(raw_result, MCMOTResult):
            self._last_attempt_report = raw_result.attempt_report
            return raw_result

        if isinstance(raw_result, Mapping):
            raw_globals = list(raw_result.get("global_objects") or [])
            result = MCMOTResult(
                tracked_objects=self._serialize_batch_tracked(raw_result.get("tracked_objects") or []),
                global_objects=self._serialize_batch_global(raw_globals),
                success=bool(raw_result.get("success", False)),
                matching_performed=bool(raw_result.get("matching_performed", False)),
                committed_watermark=raw_result.get("committed_watermark"),
                reason=raw_result.get("reason"),
                attempt_report=raw_result.get(
                    "attempt_report",
                    raw_result.get("matching_attempt"),
                ),
            )
        else:
            raw_globals = list(getattr(raw_result, "global_objects", None) or [])
            result = MCMOTResult(
                tracked_objects=self._serialize_batch_tracked(getattr(raw_result, "tracked_objects", []) or []),
                global_objects=self._serialize_batch_global(raw_globals),
                success=bool(getattr(raw_result, "success", False)),
                matching_performed=bool(getattr(raw_result, "matching_performed", False)),
                committed_watermark=getattr(raw_result, "committed_watermark", None),
                reason=getattr(raw_result, "reason", None),
                attempt_report=getattr(
                    raw_result,
                    "attempt_report",
                    getattr(raw_result, "matching_attempt", None),
                ),
            )

        self._last_attempt_report = result.attempt_report

        if result.success and result.matching_performed:
            self._attach_new_points(raw_globals, result.global_objects)

        if result.success and result.committed_watermark is not None:
            self._last_successful_watermark = max(
                self._last_successful_watermark,
                int(result.committed_watermark),
            )
        return result

    def _serialize_batch_tracked(self, objects: Iterable[Any]) -> List[Dict[str, Any]]:
        serialized: List[Dict[str, Any]] = []
        for item in objects:
            if isinstance(item, Mapping) and "global_position" in item:
                serialized.append(dict(item))
                continue
            if isinstance(item, Mapping):
                camera_id = str(item.get("camera_id") or "")
                serialized.extend(self._serialize_tracked(camera_id, [dict(item)]))
            else:
                camera_id = str(getattr(item, "camera_id", ""))
                serialized.extend(self._serialize_tracked(camera_id, [item]))
        return serialized

    def _serialize_batch_global(self, objects: Iterable[Any]) -> List[Dict[str, Any]]:
        serialized: List[Dict[str, Any]] = []
        for item in objects:
            if isinstance(item, Mapping):
                payload = dict(item)
                trajectory = payload.get("trajectory")
                if isinstance(trajectory, (list, tuple)):
                    # 與物件路徑一致，只保留最後一點（見 _serialize_global）。
                    payload["trajectory"] = list(trajectory[-1:])
                serialized.append(payload)
            else:
                serialized.append(self._serialize_global(item))
        return serialized

    def _attach_new_points(self, raw_globals: List[Any], serialized: List[Dict[str, Any]]) -> None:
        """在每個 global 加上 ``new_points``：上次配對成功之後新增的軌跡點，由舊到新，沒有新點時為空清單。

        只在配對成功時呼叫；失敗或未到配對時間的那一輪不更新已送出時間，點會併入下一次成功的輪次。
        MCMOT 只在 global 軌跡尾端加入較晚的點（嚴格遞增），所以用時間就能分出新點，成本只與新點數有關。
        mapping 形式的 global（只保留最後一點）不加這個欄位。
        """
        # 只留現存 global 的時間：MCMOT 移除的 global_id 不會再使用。
        sent_times: Dict[Any, datetime] = {}
        for raw, payload in zip(raw_globals, serialized):
            if isinstance(raw, Mapping):
                continue
            trajectory = getattr(raw, "trajectory", None) or []
            global_id = getattr(raw, "global_id", None)
            sent_at = self._last_sent_at.get(global_id)
            start = 0 if sent_at is None else bisect_right(trajectory, sent_at, key=lambda point: point[0])
            payload["new_points"] = [self._serialize_point(point) for point in trajectory[start:]]
            if trajectory:
                sent_times[global_id] = trajectory[-1][0]
        self._last_sent_at = sent_times

    @staticmethod
    def _serialize_trajectory_object(obj: Any) -> Dict[str, Any]:
        metadata = dict(getattr(obj, "latest_metadata", {}) or {})
        # The trajectory snapshot is a local-input DTO.  A legacy edge event
        # may carry a global_id annotation in metadata, but it must not cross
        # the App/MCMOT boundary as a formal Gallery ID.
        metadata.pop("global_id", None)

        class_name = getattr(obj, "class_name", None)
        if not isinstance(class_name, str) or not class_name.strip():
            raise TrajectoryContractError(
                "class_name must be a non-empty string",
                path="snapshot.class_name",
            )

        points = getattr(obj, "local_trajectory", ())
        if _is_canonical_trajectory(points):
            local_trajectory = points
        else:
            local_trajectory = []
            previous_timestamp: datetime | None = None
            for index, point in enumerate(points):
                if not isinstance(point, Sequence) or len(point) != 3:
                    raise TimestampContractError(
                        "trajectory point must be [timestamp, x, y]",
                        path=f"snapshot.local_trajectory[{index}]",
                    )
                timestamp = normalize_utc_timestamp(
                    point[0],
                    path=f"snapshot.local_trajectory[{index}][0]",
                )
                assert timestamp is not None
                if previous_timestamp is not None and timestamp <= previous_timestamp:
                    raise TrajectoryContractError(
                        "trajectory timestamps must be strictly increasing",
                        path=f"snapshot.local_trajectory[{index}][0]",
                    )
                local_trajectory.append(
                    [
                        timestamp,
                        point[1],
                        point[2],
                    ]
                )
                previous_timestamp = timestamp
            if not local_trajectory:
                raise TimestampContractError(
                    "trajectory must be non-empty",
                    path="snapshot.local_trajectory",
                )

        def optional_timestamp(field_name: str) -> datetime | None:
            return normalize_utc_timestamp(
                getattr(obj, field_name, None),
                path=f"snapshot.{field_name}",
                required=False,
            )

        # Sent only when the store keeps boxes: older MCMOT versions reject the field.
        local_boxes = getattr(obj, "local_boxes", None)
        boxes_field = {} if local_boxes is None else {"local_boxes": local_boxes}

        return {
            "camera_id": getattr(obj, "camera_id", metadata.get("camera_id")),
            "local_id": getattr(obj, "local_id", metadata.get("local_id")),
            "class_name": class_name,
            "bbox": list(getattr(obj, "latest_bbox", metadata.get("bbox", [])) or []),
            "score": getattr(obj, "latest_score", None),
            "feature": getattr(obj, "latest_feature", None),
            "first_seen_at": optional_timestamp("first_seen_at"),
            "last_observed_at": optional_timestamp("last_observed_at"),
            "last_updated_at": optional_timestamp("last_updated_at"),
            "lifecycle_state": getattr(obj, "lifecycle_state", "active"),
            "timestamp": normalize_utc_timestamp(
                getattr(obj, "latest_timestamp", metadata.get("timestamp")),
                path="snapshot.timestamp",
            ),
            "local_trajectory": local_trajectory,
            **boxes_field,
            "revision": int(getattr(obj, "revision", 0)),
            "watermark": int(getattr(obj, "watermark", getattr(obj, "last_watermark", 0)) or 0),
            "metadata": metadata,
        }

    def _initialize_engine(self, tracking_config_path: str, camera_config_path: str):
        try:
            from mcmot import MCMOT as EngineClass
        except ModuleNotFoundError as exc:
            raise RuntimeError(
                "MCMOT package is required when MC-MOT is enabled. "
                "Install the MCMOT submodule before enabling tracking.",
            ) from exc

        return EngineClass(
            tracking_config=tracking_config_path,
            camera_config=camera_config_path,
        )

    @staticmethod
    def _resolve_config_path(raw: str | None, env_name: str) -> str:
        if raw is None or not str(raw).strip():
            raise ValueError(f"{env_name} must be set when MC-MOT is enabled")
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = (get_config_root() / path).resolve()
        return str(path)

    def _serialize_tracked(self, camera_id: str, tracked: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        payload: List[Dict[str, Any]] = []
        for item in tracked:
            global_position = self._extract_latest_xy(item.get("global_trajectory"))
            payload.append(
                {
                    "camera_id": camera_id,
                    "class_name": item.get("class_name"),
                    "local_id": item.get("local_id"),
                    "global_id": item.get("global_id"),
                    "bbox": item.get("bbox"),
                    "score": item.get("score"),
                    "timestamp": self._to_iso(item.get("timestamp")),
                    "global_position": global_position,
                }
            )
        return payload

    def _serialize_global(self, obj: Any) -> Dict[str, Any]:
        # 【重要節點：只轉換最後一點】下游（formatting、全域地圖、matching broadcast 與其錄製）
        # 只讀取 trajectory[-1]；只轉換最後一點，成本不隨 MCMOT global 軌跡長度成長。
        # 需要整段新軌跡的下游改讀 new_points（見 _attach_new_points）。
        trajectory = getattr(obj, "trajectory", []) or []
        update_time = getattr(obj, "update_time", None)
        return {
            "global_id": getattr(obj, "global_id", None),
            "class_name": getattr(obj, "class_name", None),
            "camera_id": getattr(obj, "camera_id", None),
            "trajectory": [self._serialize_point(trajectory[-1])] if trajectory else [],
            "updated_at": self._to_iso(update_time),
        }

    def _serialize_point(self, entry: Any) -> Dict[str, Any]:
        ts, x, y = entry
        return {
            "timestamp": self._to_iso(ts),
            "x": float(x),
            "y": float(y),
        }

    @staticmethod
    def _to_iso(value: Any) -> str | None:
        if value is None:
            return None
        timestamp = normalize_utc_timestamp(value, path="output.timestamp")
        assert timestamp is not None
        return timestamp.isoformat().replace("+00:00", "Z")

    @staticmethod
    def _extract_latest_xy(trajectory: Any) -> Dict[str, float] | None:
        if not trajectory:
            return None
        try:
            last = trajectory[-1]
        except (TypeError, IndexError):
            return None
        x: float | None
        y: float | None
        if isinstance(last, Mapping):
            x = last.get("x")
            y = last.get("y")
        elif isinstance(last, Sequence) and len(last) >= 3:
            x = last[1]
            y = last[2]
        else:
            return None
        if x is None or y is None:
            return None
        try:
            return {"x": float(x), "y": float(y)}
        except (TypeError, ValueError):
            return None
