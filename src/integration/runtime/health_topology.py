"""健康回報的架構：節點宣告、從排程收集節點、建立 HealthMonitor。

pipeline 類別以 classmethod ``health_nodes(config)`` 宣告自己的節點（``HealthNodeSpec``）。
HealthMonitor 必須在 ``start()`` 前固定架構，所以在 workflow 啟動前讀排程、只取類別，
不建立 pipeline 實例。

app 另外可以用 context resource ``health_extra_nodes``（``list[HealthNodeSpec]``）登記
背景工作的節點，只能放在 ``background`` 或 ``control`` lane，不套用 phase 條件。

enabled 與依賴的 callable 由 smart_health 的評估執行緒呼叫：一律包成「例外時不阻塞、
不停用」，enabled 失敗時回傳 True，依賴失敗時回傳 None（無法判斷）。
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping

from loguru import logger
from smart_health_record import HealthMonitor
from smart_workflow import TaskContext, TaskError
from smart_workflow.health_runtime import NoopRecorder, RecorderLike

from integration.pipeline.schedule import load_pipeline_schedule, load_task_class
from integration.runtime.health_settings import HealthSettings, is_valid_id

LOGGER = logger.bind(component=__name__)

MAIN_LANE = "main"
CONTROL_LANE = "control"
BACKGROUND_LANE = "background"
LANES = (
    (MAIN_LANE, "pipeline 主迴圈", True),
    (CONTROL_LANE, "phase 控制", False),
)
# 有節點用到才登記
BACKGROUND_LANE_SPEC = (BACKGROUND_LANE, "背景工作", False)
EXTRA_NODE_LANES = (BACKGROUND_LANE, CONTROL_LANE)
PHASE_NODE = "phase"
PHASE_STUCK_AFTER_S = 10.0
STARTUP_GRACE_S = 30.0
ERROR_WINDOW_S = 30.0
MIN_STALE_AFTER_S = 11.0  # 比 main lane 的 stuck 門檻（10 秒）長

MESSAGING_CLIENT_RESOURCE = "messaging_client"
PHASE_STATE_RESOURCE = "phase_task_state"
EXTRA_DEPENDENCIES_RESOURCE = "health_extra_dependencies"
EXTRA_NODES_RESOURCE = "health_extra_nodes"
PHASE_PUBLISH_ROUTE = "phase_publish"

_FALSE_VALUES = {"0", "false", "no", "off"}
_NOOP_RECORDER = NoopRecorder()


@dataclass(frozen=True)
class HealthNodeSpec:
    """pipeline 宣告的健康節點。

    ``dependencies`` 是 ``(依賴名稱, messaging route key)``，以 route 的 ``is_connected`` 判斷；
    ``stale_after_s`` 為 None 時使用主迴圈節點的 stale 門檻；``track_stale=False`` 時不判
    stale（也不判 ``never_succeeded``），適合「沒有工作不算異常」的節點。``enabled=False``
    是靜態停用：下游解析上游時會跳過它，改接它的上游。
    """

    node_id: str
    label: str
    lane: str = MAIN_LANE
    upstream: tuple[str, ...] = ()
    dependencies: tuple[tuple[str, str], ...] = ()
    enabled: bool = True
    stale_after_s: float | None = None
    stuck_after_s: float | None = None
    stale_reason: str = "stale_success"
    track_stale: bool = True


@dataclass(frozen=True)
class HealthTopology:
    """排程中所有 pipeline 的節點（同 id 只一份），以及各 phase 包含的節點。"""

    nodes: Mapping[str, HealthNodeSpec]
    phase_nodes: Mapping[str, frozenset[str]]


@dataclass(frozen=True)
class ResolvedNode:
    """加上 callable 後、可以直接交給 ``HealthMonitor.add_node()`` 的節點。"""

    node_id: str
    label: str
    lane: str
    upstream: tuple[str, ...]
    dependencies: Mapping[str, Callable[[], bool | None]] = field(default_factory=dict)
    enabled: bool | Callable[[], bool] = True
    stale_after_s: float | None = None
    stuck_after_s: float | None = None
    stale_reason: str = "stale_success"


# ---------------------------------------------------------------- recorder helpers


def health_recorder(context: Any, node_id: str) -> RecorderLike:
    """取得節點的 recorder；沒有監控、節點不存在或任何錯誤時回傳 no-op。"""
    health = getattr(context, "health", None)
    lookup = getattr(health, "recorder", None)
    if not callable(lookup):
        return _NOOP_RECORDER
    try:
        return lookup(node_id)
    except Exception:  # noqa: BLE001 - 健康記錄不能影響 pipeline
        return _NOOP_RECORDER


def record_skipped(context: Any, nodes: Iterable[Any]) -> None:
    """沒有執行到的節點記為 skipped（不算成功，持續跳過仍會 stale）。"""
    for node in nodes:
        node_id = getattr(node, "health_node", None)
        if node_id:
            health_recorder(context, node_id).record_skip()


# ---------------------------------------------------------------- collection


def _pipeline_disabled(enabled_env: str | None) -> bool:
    if not enabled_env:
        return False
    return os.getenv(enabled_env, "").strip().lower() in _FALSE_VALUES


def collect_topology(config: Any) -> HealthTopology:
    """讀 ``PIPELINE_SCHEDULE_PATH``，收集排程中所有 pipeline 宣告的節點。"""
    schedule_path = getattr(config, "pipeline_schedule_path", None)
    if not schedule_path:
        raise TaskError("PIPELINE_SCHEDULE_PATH 未設定")
    pipelines, phases, _ = load_pipeline_schedule(schedule_path)

    declared: dict[str, list[HealthNodeSpec]] = {}
    reported: set[type] = set()
    for name, spec in pipelines.items():
        if _pipeline_disabled(spec.enabled_env):
            continue
        pipeline_cls = load_task_class(spec.class_path)
        declare = getattr(pipeline_cls, "health_nodes", None)
        if not callable(declare):
            if pipeline_cls not in reported:
                reported.add(pipeline_cls)
                LOGGER.info(
                    f"pipeline {name}（{pipeline_cls.__name__}）沒有宣告 health_nodes，不貢獻健康節點"
                )
            declared[name] = []
            continue
        declared[name] = list(declare(config))

    nodes: dict[str, HealthNodeSpec] = {}
    for name, specs in declared.items():
        for node in specs:
            existing = nodes.get(node.node_id)
            if existing is None:
                nodes[node.node_id] = node
            elif existing != node:
                raise RuntimeError(
                    f"健康節點 {node.node_id} 在 pipeline {name} 的定義和先前的不同："
                    f"{existing} != {node}"
                )

    phase_nodes = {
        phase: frozenset(node.node_id for node in declared.get(pipeline_name, []))
        for phase, pipeline_name in phases.items()
    }
    return HealthTopology(nodes=nodes, phase_nodes=phase_nodes)


# ---------------------------------------------------------------- callables


def derive_stale_after(loop_interval: float, override: float | None) -> float:
    """主迴圈節點的 stale 門檻：max(11, 3 × 每輪間隔)；有覆寫時用覆寫值。"""
    if override is not None:
        return float(override)
    try:
        interval = max(float(loop_interval or 0.0), 0.0)
    except (TypeError, ValueError):
        interval = 0.0
    return max(MIN_STALE_AFTER_S, 3.0 * interval)


def _guard_enabled(fn: Callable[[], bool]) -> Callable[[], bool]:
    def _enabled() -> bool:
        try:
            return bool(fn())
        except Exception:  # noqa: BLE001 - 判斷失敗時不停用節點
            return True

    return _enabled


def _guard_dependency(fn: Callable[[], Any]) -> Callable[[], bool | None]:
    def _dependency() -> bool | None:
        try:
            value = fn()
        except Exception:  # noqa: BLE001 - 判斷失敗時視為無法判斷
            return None
        return value if isinstance(value, bool) else None

    return _dependency


def _route_dependency(context: Any, route_key: str) -> Callable[[], bool | None]:
    def _connected() -> bool | None:
        client = context.get_resource(MESSAGING_CLIENT_RESOURCE)
        if client is None:
            return None
        return client.is_connected(route_key)

    return _guard_dependency(_connected)


def _phase_enabled(context: Any, node_id: str, phase_nodes: Mapping[str, frozenset[str]]):
    def _enabled() -> bool:
        state = context.get_resource(PHASE_STATE_RESOURCE)
        phase = state.get("last_phase") if isinstance(state, dict) else None
        if phase is None or phase not in phase_nodes:
            return True  # phase 未知（尚未判斷，或排程沒有這個 phase）
        return node_id in phase_nodes[phase]

    return _guard_enabled(_enabled)


def phase_node_spec(config: Any) -> HealthNodeSpec:
    """phase 節點：只記錄「判斷 phase＋需要時推播」，不包含 pipeline 的執行。"""
    phase_cfg = getattr(config, "phase_messaging", None)
    broadcast_enabled = bool(getattr(phase_cfg, "enabled", True)) if phase_cfg is not None else True
    dependencies = ((PHASE_PUBLISH_ROUTE, PHASE_PUBLISH_ROUTE),) if broadcast_enabled else ()
    return HealthNodeSpec(
        PHASE_NODE,
        "phase 判斷與推播",
        lane=CONTROL_LANE,
        dependencies=dependencies,
        stuck_after_s=PHASE_STUCK_AFTER_S,
    )


def effective_upstream(spec: HealthNodeSpec, nodes: Mapping[str, HealthNodeSpec]) -> tuple[str, ...]:
    """解析上游：跳過靜態停用（``enabled=False``）的節點，改接它的上游，可以連續跳過。

    例如 MCMOT 停用時，``format`` 改接 ``ingest``，不會因為上游永遠停用而一直等待。
    phase 條件造成的停用是執行期的判斷，不在此列。
    """
    result: list[str] = []
    visited: set[str] = set()

    def _walk(upstream: Iterable[str]) -> None:
        for node_id in upstream:
            if node_id in visited:
                continue
            visited.add(node_id)
            node = nodes.get(node_id)
            if node is not None and not node.enabled:
                _walk(node.upstream)
            elif node_id not in result:
                result.append(node_id)

    _walk(spec.upstream)
    return tuple(result)


def _extra_dependencies(context: Any, known: Iterable[str]) -> dict[str, dict[str, Callable]]:
    raw = context.get_resource(EXTRA_DEPENDENCIES_RESOURCE)
    if not raw:
        return {}
    if not isinstance(raw, Mapping):
        LOGGER.warning(f"{EXTRA_DEPENDENCIES_RESOURCE} 必須是 {{節點: {{名稱: callable}}}}，已忽略")
        return {}
    known_ids = set(known)
    result: dict[str, dict[str, Callable]] = {}
    for node_id, deps in raw.items():
        if node_id not in known_ids:
            LOGGER.warning(f"{EXTRA_DEPENDENCIES_RESOURCE}：健康節點 {node_id} 不存在，已忽略")
            continue
        if not isinstance(deps, Mapping):
            LOGGER.warning(f"{EXTRA_DEPENDENCIES_RESOURCE}：節點 {node_id} 的依賴必須是 mapping，已忽略")
            continue
        for name, fn in deps.items():
            if not isinstance(name, str) or not is_valid_id(name) or not callable(fn):
                LOGGER.warning(
                    f"{EXTRA_DEPENDENCIES_RESOURCE}：節點 {node_id} 的依賴 {name!r} 格式錯誤，已忽略"
                )
                continue
            result.setdefault(node_id, {})[name] = fn
    return result


def extra_node_specs(context: Any, known: Iterable[str]) -> list[HealthNodeSpec]:
    """讀 ``health_extra_nodes``；lane 不允許、id 不合規或和既有節點重複時啟動失敗。"""
    raw = context.get_resource(EXTRA_NODES_RESOURCE)
    if not raw:
        return []
    if not isinstance(raw, (list, tuple)):
        raise RuntimeError(f"{EXTRA_NODES_RESOURCE} 必須是 HealthNodeSpec 的 list：{type(raw).__name__}")
    seen = set(known)
    specs: list[HealthNodeSpec] = []
    for spec in raw:
        if not isinstance(spec, HealthNodeSpec):
            raise RuntimeError(f"{EXTRA_NODES_RESOURCE} 的元素必須是 HealthNodeSpec：{spec!r}")
        if not is_valid_id(spec.node_id):
            raise RuntimeError(
                f"{EXTRA_NODES_RESOURCE}：節點 id {spec.node_id!r} 不符合 [a-z][a-z0-9_-]*"
            )
        if spec.lane not in EXTRA_NODE_LANES:
            raise RuntimeError(
                f"{EXTRA_NODES_RESOURCE}：節點 {spec.node_id} 的 lane {spec.lane!r} 不允許，"
                f"只能用 {' 或 '.join(EXTRA_NODE_LANES)}"
            )
        if spec.node_id in seen:
            raise RuntimeError(f"{EXTRA_NODES_RESOURCE}：節點 {spec.node_id} 和既有節點重複")
        seen.add(spec.node_id)
        specs.append(spec)
    return specs


def _stale_after(spec: HealthNodeSpec, settings: HealthSettings, main_loop_stale: float) -> float | None:
    if not spec.track_stale:
        return None
    if spec.stale_after_s is not None:
        return spec.stale_after_s
    if spec.node_id == PHASE_NODE:
        return settings.loop_timeout_s
    return main_loop_stale


def resolve_nodes(
    context: TaskContext,
    settings: HealthSettings,
    topology: HealthTopology,
) -> list[ResolvedNode]:
    """把宣告的節點加上 phase 節點、stale 門檻、enabled 與依賴的 callable。

    phase 節點在 ``control`` lane，pipeline 卡住時不會顯示 ``lane_blocked``；它的 stale
    用 loop timeout，避免比卡住的節點先轉紅。
    """
    config = context.config
    stale = derive_stale_after(getattr(config, "loop_interval_seconds", 0.0), settings.stale_after_override)
    specs = list(topology.nodes.values()) + [phase_node_spec(config)]
    extra_nodes = extra_node_specs(context, (spec.node_id for spec in specs))
    extra_ids = {spec.node_id for spec in extra_nodes}
    specs += extra_nodes
    by_id = {spec.node_id: spec for spec in specs}
    extra = _extra_dependencies(context, (spec.node_id for spec in specs))

    resolved: list[ResolvedNode] = []
    for spec in specs:
        dependencies: dict[str, Callable[[], bool | None]] = {
            name: _route_dependency(context, route) for name, route in spec.dependencies
        }
        for name, fn in extra.get(spec.node_id, {}).items():
            if name in dependencies:
                LOGGER.warning(f"{EXTRA_DEPENDENCIES_RESOURCE}：節點 {spec.node_id} 已有依賴 {name}，已忽略")
                continue
            dependencies[name] = _guard_dependency(fn)

        enabled: bool | Callable[[], bool]
        if not spec.enabled:
            enabled = False
        elif spec.node_id == PHASE_NODE or spec.node_id in extra_ids:
            enabled = True
        else:
            enabled = _phase_enabled(context, spec.node_id, topology.phase_nodes)

        resolved.append(
            ResolvedNode(
                node_id=spec.node_id,
                label=spec.label,
                lane=spec.lane,
                upstream=effective_upstream(spec, by_id),
                dependencies=dependencies,
                enabled=enabled,
                stale_after_s=_stale_after(spec, settings, stale),
                stuck_after_s=spec.stuck_after_s,
                stale_reason=spec.stale_reason,
            )
        )
    return resolved


def build_health_monitor(
    context: TaskContext,
    settings: HealthSettings,
    topology: HealthTopology,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> HealthMonitor:
    monitor = HealthMonitor(
        settings.service,
        settings.resolve_instance(),
        wait_for_ready=True,
        clock=clock,
    )
    nodes = resolve_nodes(context, settings, topology)
    lanes = list(LANES)
    if any(node.lane == BACKGROUND_LANE for node in nodes):
        lanes.append(BACKGROUND_LANE_SPEC)
    for lane_id, label, sequential in lanes:
        monitor.add_lane(lane_id, label, sequential=sequential)
    for node in nodes:
        monitor.add_node(
            node.node_id,
            node.label,
            node.lane,
            upstream=node.upstream,
            dependencies=dict(node.dependencies),
            enabled=node.enabled,
            stale_after_s=node.stale_after_s,
            stuck_after_s=node.stuck_after_s,
            startup_grace_s=STARTUP_GRACE_S,
            error_window_s=ERROR_WINDOW_S,
            stale_reason=node.stale_reason,
        )
    return monitor


__all__ = [
    "BACKGROUND_LANE",
    "CONTROL_LANE",
    "MAIN_LANE",
    "PHASE_NODE",
    "HealthNodeSpec",
    "HealthTopology",
    "ResolvedNode",
    "build_health_monitor",
    "collect_topology",
    "derive_stale_after",
    "effective_upstream",
    "extra_node_specs",
    "health_recorder",
    "phase_node_spec",
    "record_skipped",
    "resolve_nodes",
]
