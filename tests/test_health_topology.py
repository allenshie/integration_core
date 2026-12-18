from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from loguru import logger
from smart_workflow import BaseTask, TaskContext, TaskResult

from integration.pipeline.tasks.pipelines import MCMOTPipelineTask
from integration.runtime.health_externals import HealthExternalSpec, mqtt_external
from integration.runtime.health_settings import HealthSettings
from integration.runtime.health_topology import (
    PHASE_NODE,
    HealthNodeSpec,
    build_health_monitor,
    collect_topology,
    derive_stale_after,
    resolve_nodes,
)

MCMOT_CLASS = "integration.pipeline.tasks.pipelines:MCMOTPipelineTask"


class PipelineWithoutNodes(BaseTask):
    name = "plain"

    def run(self, context):  # noqa: ANN001
        return TaskResult()


class PipelineA(BaseTask):
    name = "a"

    @classmethod
    def health_nodes(cls, config):  # noqa: ANN001
        return [
            HealthNodeSpec("load", "載入", stuck_after_s=5.0),
            HealthNodeSpec("rules", "規則", upstream=("load",), stuck_after_s=20.0),
        ]


class PipelineSameRules(BaseTask):
    name = "b"

    @classmethod
    def health_nodes(cls, config):  # noqa: ANN001
        return [
            HealthNodeSpec("other", "其他", stuck_after_s=5.0),
            HealthNodeSpec("rules", "規則", upstream=("load",), stuck_after_s=20.0),
        ]


class PipelineConflictingRules(BaseTask):
    name = "c"

    @classmethod
    def health_nodes(cls, config):  # noqa: ANN001
        return [HealthNodeSpec("rules", "規則", upstream=("other",), stuck_after_s=20.0)]


@pytest.fixture
def loguru_messages():
    messages: list[str] = []
    handler_id = logger.add(lambda message: messages.append(str(message)), level="DEBUG")
    yield messages
    logger.remove(handler_id)


def _config(schedule_path=None, **overrides):
    values = dict(
        pipeline_schedule_path=str(schedule_path) if schedule_path else None,
        loop_interval_seconds=5.0,
        mcmot_enabled=True,
        format_task=SimpleNamespace(enabled=True),
        matching_broadcast=SimpleNamespace(enabled=False),
        phase_messaging=SimpleNamespace(enabled=True),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _schedule(tmp_path, pipelines: dict[str, str], phases: dict[str, str]):
    path = tmp_path / "schedule.json"
    path.write_text(
        json.dumps(
            {
                "pipelines": {name: {"class": cls} for name, cls in pipelines.items()},
                "phases": {phase: {"pipeline": pipeline} for phase, pipeline in phases.items()},
            }
        )
    )
    return path


def _context(config) -> TaskContext:
    return TaskContext(logger=logging.getLogger("health-topology-test"), config=config, monitor=None)


def _by_id(nodes):
    return {node.node_id: node for node in nodes}


def test_mcmot_pipeline_declares_its_nodes() -> None:
    nodes = _by_id(MCMOTPipelineTask.health_nodes(_config()))

    assert list(nodes) == ["ingest", "mcmot", "matching", "format", "rules", "dispatch"]
    assert {node.lane for node in nodes.values()} == {"main"}
    assert nodes["ingest"].upstream == ()
    assert nodes["ingest"].externals == (mqtt_external("edge_events"),)
    assert nodes["ingest"].stale_reason == "no_edge_events"
    assert nodes["mcmot"].upstream == ("ingest",)
    assert nodes["matching"].upstream == ("mcmot",)
    assert nodes["matching"].enabled is False
    assert nodes["matching"].externals == ()
    assert nodes["format"].upstream == ("mcmot",)
    assert nodes["rules"].upstream == ("format",)
    assert nodes["dispatch"].upstream == ("rules",)
    # main lane 的節點一律 10 秒：卡住的節點要比主迴圈 stale 門檻先轉紅
    assert {node_id: node.stuck_after_s for node_id, node in nodes.items()} == {
        "ingest": 10.0,
        "mcmot": 10.0,
        "matching": 10.0,
        "format": 10.0,
        "rules": 10.0,
        "dispatch": 10.0,
    }
    assert all(node.stale_after_s is None for node in nodes.values())


def test_mcmot_pipeline_nodes_follow_feature_flags() -> None:
    config = _config(
        format_task=SimpleNamespace(enabled=False),
        matching_broadcast=SimpleNamespace(enabled=True),
    )
    nodes = _by_id(MCMOTPipelineTask.health_nodes(config))

    assert nodes["mcmot"].enabled is True
    assert nodes["format"].enabled is False
    assert nodes["rules"].upstream == ("mcmot",)
    assert nodes["rules"].enabled is True
    assert nodes["dispatch"].enabled is True
    assert nodes["matching"].enabled is True
    assert nodes["matching"].externals == (mqtt_external("matching_broadcast"),)


def test_mcmot_pipeline_uses_mqtt_only_for_mqtt_routes() -> None:
    config = _config(
        edge_events=SimpleNamespace(backend="http"),
        matching_broadcast=SimpleNamespace(enabled=True, backend="http"),
    )
    nodes = _by_id(MCMOTPipelineTask.health_nodes(config))

    assert nodes["ingest"].externals == ()
    assert nodes["matching"].externals == ()

    config = _config(
        edge_events=SimpleNamespace(backend="http"),
        matching_broadcast=SimpleNamespace(enabled=True, backend="mqtt"),
    )
    nodes = _by_id(MCMOTPipelineTask.health_nodes(config))
    assert nodes["ingest"].externals == ()
    assert nodes["matching"].externals == (mqtt_external("matching_broadcast"),)


def test_mcmot_disabled_disables_every_downstream_node() -> None:
    # MCMOT 停用時 pipeline 不會執行下游；下游節點一併停用（灰），不會顯示 never_succeeded。
    config = _config(
        mcmot_enabled=False,
        format_task=SimpleNamespace(enabled=True),
        matching_broadcast=SimpleNamespace(enabled=True),
    )
    nodes = _by_id(MCMOTPipelineTask.health_nodes(config))

    assert nodes["ingest"].enabled is True
    assert {node_id: nodes[node_id].enabled for node_id in ("mcmot", "matching", "format", "rules", "dispatch")} == {
        "mcmot": False,
        "matching": False,
        "format": False,
        "rules": False,
        "dispatch": False,
    }


def test_collect_topology_reads_the_schedule_without_instances(tmp_path) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})

    topology = collect_topology(_config(path))

    assert list(topology.nodes) == ["ingest", "mcmot", "matching", "format", "rules", "dispatch"]
    assert topology.phase_nodes == {"working": frozenset(topology.nodes)}


def test_collect_topology_registers_identical_nodes_once(tmp_path) -> None:
    path = _schedule(
        tmp_path,
        {"a": f"{__name__}:PipelineA", "b": f"{__name__}:PipelineSameRules"},
        {"day": "a", "night": "b"},
    )

    topology = collect_topology(_config(path))

    assert list(topology.nodes) == ["load", "rules", "other"]
    assert topology.phase_nodes == {
        "day": frozenset({"load", "rules"}),
        "night": frozenset({"other", "rules"}),
    }


def test_collect_topology_rejects_conflicting_definitions(tmp_path) -> None:
    path = _schedule(
        tmp_path,
        {"a": f"{__name__}:PipelineA", "c": f"{__name__}:PipelineConflictingRules"},
        {"day": "a", "night": "c"},
    )

    with pytest.raises(RuntimeError) as excinfo:
        collect_topology(_config(path))

    assert "rules" in str(excinfo.value)


def test_pipeline_without_health_nodes_contributes_nothing(tmp_path, loguru_messages) -> None:
    path = _schedule(
        tmp_path,
        {"plain": f"{__name__}:PipelineWithoutNodes"},
        {"working": "plain", "other": "plain"},
    )

    topology = collect_topology(_config(path))

    assert topology.nodes == {}
    assert topology.phase_nodes == {"working": frozenset(), "other": frozenset()}
    infos = [line for line in loguru_messages if "INFO" in line and "PipelineWithoutNodes" in line]
    assert len(infos) == 1


def test_collect_topology_skips_pipelines_disabled_by_env(tmp_path, monkeypatch) -> None:
    path = tmp_path / "schedule.json"
    path.write_text(
        json.dumps(
            {
                "pipelines": {
                    "a": {"class": f"{__name__}:PipelineA", "enabled_env": "TEST_PIPELINE_A_ENABLED"},
                    "b": {"class": f"{__name__}:PipelineSameRules"},
                },
                "phases": {"working": "b"},
            }
        )
    )
    monkeypatch.setenv("TEST_PIPELINE_A_ENABLED", "0")

    topology = collect_topology(_config(path))

    assert list(topology.nodes) == ["other", "rules"]


def test_derive_stale_after() -> None:
    # 最小 11 秒：比 main lane 的 stuck 門檻（10 秒）長，卡住的節點先轉紅
    assert derive_stale_after(1.0, None) == 11.0
    assert derive_stale_after(5.0, None) == 15.0
    assert derive_stale_after(0.0, None) == 11.0
    assert derive_stale_after(5.0, 42.0) == 42.0


def test_resolve_nodes_adds_phase_node_and_main_loop_stale(tmp_path) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path, loop_interval_seconds=6.0)
    context = _context(config)
    settings = HealthSettings.from_env({})

    nodes = _by_id(resolve_nodes(context, settings, collect_topology(config)))

    assert list(nodes)[-1] == PHASE_NODE
    phase = nodes[PHASE_NODE]
    assert phase.lane == "control"
    assert phase.upstream == ()
    assert phase.stuck_after_s == 10.0
    # phase 在 control lane，不會顯示 lane_blocked；用 loop timeout，pipeline 卡住時才不會先誤報
    assert phase.stale_after_s == 120.0
    assert phase.enabled is True
    assert phase.externals == (mqtt_external("phase_publish"),)
    assert all(node.stale_after_s == 18.0 for node_id, node in nodes.items() if node_id != PHASE_NODE)

    override = HealthSettings.from_env(
        {"INTEGRATION_HEALTH_STALE_AFTER_SECONDS": "40", "INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS": "90"}
    )
    nodes = _by_id(resolve_nodes(context, override, collect_topology(config)))
    assert all(node.stale_after_s == 40.0 for node_id, node in nodes.items() if node_id != PHASE_NODE)
    assert nodes[PHASE_NODE].stale_after_s == 90.0


@pytest.mark.parametrize(
    "phase_messaging",
    [SimpleNamespace(enabled=False), SimpleNamespace(enabled=True, backend="http")],
)
def test_phase_node_has_no_external_without_mqtt_broadcast(tmp_path, phase_messaging) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path, phase_messaging=phase_messaging)

    nodes = _by_id(resolve_nodes(_context(config), HealthSettings(), collect_topology(config)))

    assert nodes[PHASE_NODE].externals == ()


def test_enabled_follows_the_current_phase(tmp_path) -> None:
    path = _schedule(
        tmp_path,
        {"a": f"{__name__}:PipelineA", "b": f"{__name__}:PipelineSameRules"},
        {"day": "a", "night": "b"},
    )
    config = _config(path)
    context = _context(config)
    nodes = _by_id(resolve_nodes(context, HealthSettings(), collect_topology(config)))
    load_enabled = nodes["load"].enabled
    rules_enabled = nodes["rules"].enabled

    assert nodes[PHASE_NODE].enabled is True
    assert load_enabled() is True  # phase 未知
    context.set_resource("phase_task_state", {"last_phase": None})
    assert load_enabled() is True
    context.set_resource("phase_task_state", {"last_phase": "day"})
    assert load_enabled() is True
    assert rules_enabled() is True
    context.set_resource("phase_task_state", {"last_phase": "night"})
    assert load_enabled() is False
    assert rules_enabled() is True
    context.set_resource("phase_task_state", {"last_phase": "not-in-schedule"})
    assert load_enabled() is True


def test_enabled_false_from_pipeline_stays_false(tmp_path) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path, mcmot_enabled=False)
    context = _context(config)
    nodes = _by_id(resolve_nodes(context, HealthSettings(), collect_topology(config)))

    assert nodes["mcmot"].enabled is False
    assert nodes["ingest"].enabled() is True


class PipelineChain(BaseTask):
    name = "chain"

    @classmethod
    def health_nodes(cls, config):  # noqa: ANN001
        return [
            HealthNodeSpec("source", "來源", stuck_after_s=10.0),
            HealthNodeSpec("off-1", "停用 1", upstream=("source",), enabled=False, stuck_after_s=10.0),
            HealthNodeSpec("off-2", "停用 2", upstream=("off-1",), enabled=False, stuck_after_s=10.0),
            HealthNodeSpec("sink", "下游", upstream=("off-2", "source"), stuck_after_s=10.0),
        ]


def test_upstream_skips_statically_disabled_nodes(tmp_path) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path, mcmot_enabled=False)

    nodes = _by_id(resolve_nodes(_context(config), HealthSettings(), collect_topology(config)))

    assert nodes["mcmot"].upstream == ("ingest",)
    assert nodes["matching"].upstream == ("ingest",)
    assert nodes["format"].upstream == ("ingest",)
    assert nodes["rules"].upstream == ("ingest",)
    assert nodes["dispatch"].upstream == ("ingest",)


def test_upstream_skips_consecutive_disabled_nodes(tmp_path) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path, mcmot_enabled=False, format_task=SimpleNamespace(enabled=False))

    nodes = _by_id(resolve_nodes(_context(config), HealthSettings(), collect_topology(config)))

    assert nodes["rules"].upstream == ("ingest",)
    assert nodes["dispatch"].upstream == ("ingest",)

    path = _schedule(tmp_path, {"chain": f"{__name__}:PipelineChain"}, {"working": "chain"})
    config = _config(path)
    nodes = _by_id(resolve_nodes(_context(config), HealthSettings(), collect_topology(config)))
    assert nodes["sink"].upstream == ("source",)  # 跳過兩層，重複的只留一個


def test_monitor_registers_skipped_upstream(tmp_path) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path, mcmot_enabled=False)
    settings = HealthSettings.from_env({"INTEGRATION_HEALTH_INSTANCE": "unit-host"})

    monitor = build_health_monitor(_context(config), settings, collect_topology(config))
    monitor.evaluate_once()
    nodes = {node["id"]: node for node in monitor.topology()["nodes"]}

    assert nodes["format"]["upstream"] == ["ingest"]


def test_phase_disabled_upstream_is_not_skipped(tmp_path) -> None:
    path = _schedule(
        tmp_path,
        {"a": f"{__name__}:PipelineA", "b": f"{__name__}:PipelineSameRules"},
        {"day": "a", "night": "b"},
    )
    config = _config(path)
    context = _context(config)
    context.set_resource("phase_task_state", {"last_phase": "night"})

    nodes = _by_id(resolve_nodes(context, HealthSettings(), collect_topology(config)))

    assert nodes["load"].enabled() is False
    assert nodes["rules"].upstream == ("load",)


def test_enabled_callable_errors_do_not_disable(tmp_path) -> None:
    path = _schedule(tmp_path, {"a": f"{__name__}:PipelineA"}, {"day": "a"})
    config = _config(path)

    class BrokenContext(TaskContext):
        def get_resource(self, key):  # noqa: ANN001
            if key == "phase_task_state":
                raise RuntimeError("broken")
            return super().get_resource(key)

    context = BrokenContext(logger=logging.getLogger("x"), config=config, monitor=None)
    nodes = _by_id(resolve_nodes(context, HealthSettings(), collect_topology(config)))

    assert nodes["load"].enabled() is True


def test_extra_externals_are_merged(tmp_path, loguru_messages) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path)
    context = _context(config)
    context.set_resource(
        "health_extra_externals",
        {
            "dispatch": [mqtt_external("board_command")],
            "ingest": [mqtt_external("edge_events"), "not-a-spec"],
            "no-such-node": [mqtt_external("board_command")],
        },
    )

    nodes = _by_id(resolve_nodes(context, HealthSettings(), collect_topology(config)))

    assert nodes["dispatch"].externals == (mqtt_external("board_command"),)
    assert nodes["dispatch"].external_ids == ("mqtt",)
    assert nodes["ingest"].externals == (mqtt_external("edge_events"),)  # 相同的只留一個
    assert any("WARNING" in line and "no-such-node" in line for line in loguru_messages)
    assert any("WARNING" in line and "not-a-spec" in line for line in loguru_messages)


def test_extra_externals_must_be_a_mapping(tmp_path, loguru_messages) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path)
    context = _context(config)
    context.set_resource("health_extra_externals", ["dispatch"])

    nodes = _by_id(resolve_nodes(context, HealthSettings(), collect_topology(config)))

    assert nodes["dispatch"].externals == ()
    assert any("WARNING" in line and "health_extra_externals" in line for line in loguru_messages)


def test_statically_disabled_nodes_do_not_use_externals(tmp_path) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path, mcmot_enabled=False, edge_events=SimpleNamespace(backend="http"))
    context = _context(config)
    context.set_resource("health_extra_externals", {"dispatch": [mqtt_external("board_command")]})
    settings = HealthSettings.from_env({"INTEGRATION_HEALTH_INSTANCE": "unit-host"})

    nodes = _by_id(resolve_nodes(context, settings, collect_topology(config)))
    assert nodes["dispatch"].externals == ()

    monitor = build_health_monitor(context, settings, collect_topology(config))
    monitor.evaluate_once()
    assert {ext["id"] for ext in monitor.topology()["externals"]} == {"mqtt"}  # 只剩 phase 用到


def test_build_health_monitor_registers_lanes_and_nodes(tmp_path) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path)
    context = _context(config)
    settings = HealthSettings.from_env(
        {"INTEGRATION_HEALTH_SERVICE": "integration", "INTEGRATION_HEALTH_INSTANCE": "unit-host"}
    )

    monitor = build_health_monitor(context, settings, collect_topology(config))
    monitor.evaluate_once()
    topology = monitor.topology()

    assert topology["service"] == "integration"
    assert topology["instance"] == "unit-host"
    lanes = {lane["id"]: lane for lane in topology["lanes"]}
    assert lanes["main"]["sequential"] is True
    assert lanes["main"]["nodes"] == ["ingest", "mcmot", "matching", "format", "rules", "dispatch"]
    assert lanes["control"]["nodes"] == [PHASE_NODE]
    nodes = {node["id"]: node for node in topology["nodes"]}
    assert nodes["ingest"]["externals"] == ["mqtt"]
    assert nodes[PHASE_NODE]["externals"] == ["mqtt"]
    assert nodes["ingest"]["dependencies"] == []
    assert topology["externals"] == [{"id": "mqtt", "label": "MQTT broker", "kind": "mqtt"}]


def test_build_health_monitor_without_externals_has_no_externals(tmp_path) -> None:
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(
        path,
        edge_events=SimpleNamespace(backend="http"),
        phase_messaging=SimpleNamespace(enabled=False),
    )
    settings = HealthSettings.from_env({"INTEGRATION_HEALTH_INSTANCE": "unit-host"})

    monitor = build_health_monitor(_context(config), settings, collect_topology(config))
    monitor.evaluate_once()

    assert "externals" not in monitor.topology()
    assert "externals" not in monitor.status()


# ------------------------------------------------------------------ app 登記的額外節點


def _mcmot_context(tmp_path, extra=None, **overrides):
    path = _schedule(tmp_path, {"mcmot": MCMOT_CLASS}, {"working": "mcmot"})
    config = _config(path, **overrides)
    context = _context(config)
    if extra is not None:
        context.set_resource("health_extra_nodes", extra)
    return config, context


def _api_node(node_id="event-api", **overrides):
    values = dict(lane="background", track_stale=False, stuck_after_s=15.0)
    values.update(overrides)
    return HealthNodeSpec(node_id, f"外部 API {node_id}", **values)


def test_extra_nodes_are_registered_without_phase_condition(tmp_path) -> None:
    extra = [_api_node("event-api"), _api_node("lifecycle-api", enabled=False, stuck_after_s=20.0)]
    config, context = _mcmot_context(tmp_path, extra)
    context.set_resource("phase_task_state", {"last_phase": "not-working"})

    nodes = _by_id(resolve_nodes(context, HealthSettings(), collect_topology(config)))

    api = nodes["event-api"]
    assert api.lane == "background"
    assert api.upstream == ()
    assert api.enabled is True  # 不套用 phase 條件
    assert api.stale_after_s is None  # track_stale=False：不判 stale
    assert api.stuck_after_s == 15.0  # 用宣告的值，不套用主迴圈的 10 秒
    assert nodes["lifecycle-api"].enabled is False
    assert nodes["lifecycle-api"].stuck_after_s == 20.0


def test_extra_nodes_register_background_lane(tmp_path) -> None:
    extra = [_api_node("event-api"), _api_node("lifecycle-api")]
    config, context = _mcmot_context(tmp_path, extra)
    settings = HealthSettings.from_env({"INTEGRATION_HEALTH_INSTANCE": "unit-host"})

    monitor = build_health_monitor(context, settings, collect_topology(config))
    monitor.evaluate_once()
    lanes = {lane["id"]: lane for lane in monitor.topology()["lanes"]}

    assert lanes["background"]["sequential"] is False
    assert lanes["background"]["label"] == "背景工作"
    assert lanes["background"]["nodes"] == ["event-api", "lifecycle-api"]
    assert lanes["main"]["nodes"] == ["ingest", "mcmot", "matching", "format", "rules", "dispatch"]


def test_background_lane_is_only_registered_when_used(tmp_path) -> None:
    extra = [_api_node("watchdog", lane="control")]
    config, context = _mcmot_context(tmp_path, extra)
    settings = HealthSettings.from_env({"INTEGRATION_HEALTH_INSTANCE": "unit-host"})

    monitor = build_health_monitor(context, settings, collect_topology(config))
    monitor.evaluate_once()
    lanes = {lane["id"]: lane for lane in monitor.topology()["lanes"]}

    assert "background" not in lanes
    assert lanes["control"]["nodes"] == [PHASE_NODE, "watchdog"]


@pytest.mark.parametrize(
    ("extra", "keyword"),
    [
        ([_api_node("event-api", lane="main")], "main"),
        ([_api_node("event-api", lane="other")], "other"),
        ([_api_node("dispatch")], "dispatch"),
        ([_api_node(PHASE_NODE)], PHASE_NODE),
        ([_api_node("event-api"), _api_node("event-api")], "event-api"),
        ([_api_node("Event API")], "Event API"),
        ([object()], "health_extra_nodes"),
    ],
)
def test_invalid_extra_nodes_fail_at_startup(tmp_path, extra, keyword) -> None:
    config, context = _mcmot_context(tmp_path, extra)

    with pytest.raises(RuntimeError) as excinfo:
        resolve_nodes(context, HealthSettings(), collect_topology(config))

    assert keyword in str(excinfo.value)


def test_extra_nodes_declare_request_externals(tmp_path) -> None:
    api = HealthExternalSpec("event-api", "Event API", "http", failure_threshold=2, probe_idle_s=60.0)
    config, context = _mcmot_context(tmp_path, [_api_node("event-sender", externals=(api,))])
    settings = HealthSettings.from_env({"INTEGRATION_HEALTH_INSTANCE": "unit-host"})
    now = [0.0]

    monitor = build_health_monitor(context, settings, collect_topology(config), clock=lambda: now[0])
    monitor.evaluate_once()
    monitor.mark_ready()
    nodes = {node["id"]: node for node in monitor.topology()["nodes"]}

    assert nodes["event-sender"]["externals"] == ["event-api"]
    assert monitor.external("event-api").next_probe_in_s() == 0
    recorder = monitor.external("event-api")
    recorder.record_failure("api_server_error", "HTTP 500")
    recorder.record_failure("api_server_error", "HTTP 500")
    now[0] = 31.0  # 節點過了啟動寬限期才會顯示 external_unavailable
    monitor.evaluate_once()
    status = monitor.status()
    assert status["externals"]["event-api"]["state"] == "unavailable"
    assert status["nodes"]["event-sender"]["reason"] == "external_unavailable"


def test_conflicting_external_definitions_fail_at_startup(tmp_path) -> None:
    first = HealthExternalSpec("event-api", "Event API", "http", failure_threshold=3)
    second = HealthExternalSpec("event-api", "Event API", "http", failure_threshold=5)
    config, context = _mcmot_context(
        tmp_path, [_api_node("event-sender", externals=(first,)), _api_node("other", externals=(second,))]
    )

    with pytest.raises(RuntimeError) as excinfo:
        build_health_monitor(context, HealthSettings(), collect_topology(config))

    assert "event-api" in str(excinfo.value)


def test_track_stale_false_disables_stale_for_declared_nodes(tmp_path) -> None:
    path = _schedule(tmp_path, {"plain": f"{__name__}:PipelineNoStale"}, {"working": "plain"})
    config = _config(path)

    nodes = _by_id(resolve_nodes(_context(config), HealthSettings(), collect_topology(config)))

    assert nodes["quiet"].stale_after_s is None
    assert nodes["busy"].stale_after_s == 15.0


class PipelineNoStale(BaseTask):
    name = "no-stale"

    @classmethod
    def health_nodes(cls, config):  # noqa: ANN001
        return [
            HealthNodeSpec("quiet", "沒事件不算異常", track_stale=False, stale_after_s=5.0, stuck_after_s=10.0),
            HealthNodeSpec("busy", "一般節點", upstream=("quiet",), stuck_after_s=10.0),
        ]
