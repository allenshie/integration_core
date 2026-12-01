from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from types import ModuleType, SimpleNamespace

import pytest
from health_fakes import health_context
from test_mcmot_adapter import _TypedStore
from smart_workflow import BaseTask, FatalTaskError, TaskResult

from integration.pipeline.tasks.base import QuietTaskBase
from integration.pipeline.tasks.nodes.event_dispatch.engine import EventDispatchResult
from integration.pipeline.tasks.nodes.event_dispatch.task import EventDispatchTask
from integration.pipeline.tasks.nodes.formatting.task import FormatConversionTask
from integration.pipeline.tasks.nodes.ingestion.task import IngestionTask
from integration.pipeline.tasks.nodes.matching_broadcast.task import MatchingBroadcastTask
from integration.pipeline.tasks.nodes.rules.engine import RuleEngineResult
from integration.pipeline.tasks.nodes.rules.task import RuleEvaluationTask
from integration.pipeline.tasks.nodes.tracking.engine import MCMOTResult
from integration.pipeline.tasks.nodes.tracking.task import MCMOTTask
from integration.pipeline.tasks.pipelines import MCMOTPipelineTask


def _config(**overrides):
    values = dict(
        edge_events=SimpleNamespace(max_age_seconds=60.0),
        edge_event_max_age_seconds=60.0,
        pipeline_summary_interval_seconds=60.0,
        mcmot_enabled=True,
        mcmot_tracking_config_path=None,
        mcmot_camera_config_path=None,
        global_map_visualization_enabled=False,
        matching_broadcast=SimpleNamespace(enabled=True, recording=SimpleNamespace(enabled=False, path=None)),
        format_task=SimpleNamespace(enabled=True, strategy_class=None),
        rules=SimpleNamespace(engine_class=None, detail=None),
        event_dispatch=SimpleNamespace(engine_class=None),
        timezone=timezone.utc,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


class _EventStore:
    def __init__(self, batches):  # noqa: ANN001
        self._batches = list(batches)

    def pop_all(self):
        return self._batches.pop(0) if self._batches else []


def _edge_event(camera_id: str, frame_seq: int) -> dict[str, object]:
    capture = datetime.now(timezone.utc) - timedelta(seconds=1)
    return {
        "camera_id": camera_id,
        "session_id": f"sess-{camera_id}",
        "frame_seq": frame_seq,
        "capture_ts": capture.isoformat(),
        "timestamp": capture.isoformat(),
        "detections": [{"track_id": 1, "class_name": "car", "bbox": [1, 2, 3, 4]}],
    }


def test_tasks_declare_their_health_nodes() -> None:
    assert IngestionTask.health_node == "ingest"
    assert MCMOTTask.health_node == "mcmot"
    assert MatchingBroadcastTask.health_node == "matching"
    assert FormatConversionTask.health_node == "format"
    assert RuleEvaluationTask.health_node == "rules"
    assert EventDispatchTask.health_node == "dispatch"
    assert MCMOTPipelineTask.health_node is None


def test_quiet_task_base_uses_the_workflow_execute() -> None:
    assert QuietTaskBase.execute is BaseTask.execute


# ------------------------------------------------------------------ ingest


def test_ingest_records_success_and_metrics_for_new_events() -> None:
    first = _edge_event("cam-a", 1)
    batch = [first, dict(first), _edge_event("cam-b", 2)]
    context, monitor = health_context(_config(), {"edge_event_store": _EventStore([batch])})

    result = IngestionTask().execute(context)

    recorder = monitor.recorders["ingest"]
    assert result.status == "success"
    assert result.payload["has_new_data"] is True
    assert recorder.outcomes == ["success"]
    assert recorder.metrics["raw"] == 3
    assert recorder.metrics["accepted"] == 2
    assert recorder.metrics["duplicates"] == 1
    assert recorder.metrics["dropped"] == 0
    assert recorder.metrics["cameras"] == 2
    assert "duration_ms" in recorder.metrics


def test_ingest_records_skipped_without_new_events() -> None:
    context, monitor = health_context(_config(), {"edge_event_store": _EventStore([[]])})

    result = IngestionTask().execute(context)

    recorder = monitor.recorders["ingest"]
    assert result.status == "skipped"
    assert result.payload["has_new_data"] is False
    assert recorder.outcomes == ["skip"]
    assert recorder.metrics["raw"] == 0
    assert recorder.metrics["cameras"] == 0


# ------------------------------------------------------------------ mcmot


class _Store:
    def snapshot_since(self, watermark):  # noqa: ANN001
        return SimpleNamespace(objects=(object(),), high_watermark=3)

    def ack(self, watermark):  # noqa: ANN001
        _ = watermark


class _Engine:
    last_successful_watermark = 0

    def __init__(self, *, due: bool = True, result: MCMOTResult | None = None) -> None:
        self._due = due
        self._result = result

    def is_matching_due(self) -> bool:
        return self._due

    def maintain(self) -> None:
        return None

    def get_all_global_objects(self):
        return [{"global_id": "g-1"}]

    def process_trajectory_snapshot(self, snapshot):  # noqa: ANN001
        return self._result


def _mcmot_task(engine: _Engine) -> MCMOTTask:
    task = MCMOTTask()
    task._engine = engine
    return task


def test_mcmot_records_success_when_matching_succeeds() -> None:
    result_value = MCMOTResult(
        tracked_objects=[{"global_id": "g-1"}, {"global_id": "g-2"}],
        global_objects=[{"global_id": "g-1"}],
        success=True,
        matching_performed=True,
        committed_watermark=3,
    )
    context, monitor = health_context(_config(), {"trajectory_store": _Store()})

    result = _mcmot_task(_Engine(result=result_value)).execute(context)

    recorder = monitor.recorders["mcmot"]
    assert result.status == "success"
    assert result.payload["matching_performed"] is True
    assert recorder.outcomes == ["success"]
    assert recorder.metrics["tracked"] == 2
    assert recorder.metrics["global_objects"] == 1


def test_mcmot_records_skipped_when_cadence_not_due() -> None:
    context, monitor = health_context(_config(), {"trajectory_store": _Store()})

    result = _mcmot_task(_Engine(due=False)).execute(context)

    assert result.status == "skipped"
    assert result.payload["reason"] == "cadence_not_due"
    assert monitor.recorders["mcmot"].outcomes == ["skip"]


def test_mcmot_records_skipped_when_disabled() -> None:
    context, monitor = health_context(_config(mcmot_enabled=False))

    result = MCMOTTask().execute(context)

    assert result.status == "skipped"
    assert result.payload["reason"] == "mcmot_disabled"
    assert monitor.recorders["mcmot"].outcomes == ["skip"]


def test_mcmot_records_failed_with_failure_reason() -> None:
    result_value = MCMOTResult(
        tracked_objects=[],
        global_objects=[],
        success=False,
        matching_performed=True,
        reason="schema validation error",
    )
    context, monitor = health_context(_config(), {"trajectory_store": _Store()})

    result = _mcmot_task(_Engine(result=result_value)).execute(context)

    recorder = monitor.recorders["mcmot"]
    assert result.status == "failed"
    assert result.reason == "schema_error"
    assert result.payload["success"] is False
    assert recorder.outcomes == ["error"]
    assert recorder.last("error")[0] == "schema_error"


def _failed_state_module() -> ModuleType:
    from mcmot.core.contracts import MCMOTFailedStateError

    module = ModuleType("mcmot")

    class FailedMCMOT:
        def __init__(self, tracking_config, camera_config):  # noqa: ANN001
            self.config = SimpleNamespace(cameras=[])

        def process_trajectory_snapshot(self, *, objects, high_watermark):  # noqa: ANN001
            raise MCMOTFailedStateError("stopped after an unexpected error") from ValueError("boom")

        def get_all_global_objects(self):
            return []

    module.MCMOT = FailedMCMOT
    return module


def _failed_state_config():
    return _config(
        mcmot_tracking_config_path="/tmp/mcmot-tracking-config.yaml",
        mcmot_camera_config_path="/tmp/mcmot-camera-config.yaml",
    )


def test_mcmot_failed_state_is_fatal_when_health_reporting_is_enabled(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "mcmot", _failed_state_module())
    context, monitor = health_context(_failed_state_config(), {"trajectory_store": _TypedStore()})

    with pytest.raises(FatalTaskError) as excinfo:
        MCMOTTask().execute(context)

    assert excinfo.value.reason == "mcmot_failed"
    assert monitor.recorders["mcmot"].last("fatal")[0] == "mcmot_failed"
    flag = context.health.unrecoverable
    assert flag is not None
    assert flag.reason == "mcmot_failed"
    assert flag.node == "mcmot"


def test_mcmot_failed_state_exits_with_code_1_without_health_reporting(monkeypatch) -> None:
    from smart_workflow import MonitoringClient, TaskContext

    monkeypatch.setitem(sys.modules, "mcmot", _failed_state_module())
    context = TaskContext(
        logger=__import__("logging").getLogger("health-test"),
        config=_failed_state_config(),
        monitor=MonitoringClient(),
        resources={"trajectory_store": _TypedStore()},
    )

    with pytest.raises(SystemExit) as excinfo:
        MCMOTTask().execute(context)

    assert excinfo.value.code == 1


# ------------------------------------------------------------------ matching


@pytest.mark.parametrize(
    ("enabled", "publish_result", "expected_status", "expected_outcome"),
    [
        (True, True, "success", "success"),
        (False, True, "skipped", "skip"),
        (True, False, "failed", "error"),
    ],
)
def test_matching_status_mapping(enabled, publish_result, expected_status, expected_outcome) -> None:
    class Messaging:
        def publish(self, route, payload):  # noqa: ANN001
            return publish_result

    config = _config(
        matching_broadcast=SimpleNamespace(enabled=enabled, recording=SimpleNamespace(enabled=False, path=None))
    )
    context, monitor = health_context(
        config,
        {
            "messaging_client": Messaging(),
            "edge_events": [{"session_id": "s", "frame_seq": 1, "camera_id": "cam-a"}],
            "mc_mot_tracked": [{"camera_id": "cam-a", "local_id": 1, "global_id": 9, "class_name": "car"}],
        },
    )

    result = MatchingBroadcastTask().execute(context)

    assert result.status == expected_status
    assert monitor.recorders["matching"].outcomes == [expected_outcome]
    if expected_status == "failed":
        assert result.reason == "publish_rejected"


# ------------------------------------------------------------------ format / rules


def test_format_records_success() -> None:
    context, monitor = health_context(_config(), {"edge_events": [], "mc_mot_tracked": []})

    result = FormatConversionTask().execute(context)

    assert result.status == "success"
    assert monitor.recorders["format"].outcomes == ["success"]


def test_rules_records_success_and_warning_count() -> None:
    class Engine:
        def process(self, context, payload):  # noqa: ANN001
            events = [
                {"id": str(index), "name": "n", "timestamp": "t", "event_type": "e"}
                for index in range(3)
            ]
            return RuleEngineResult(events=events)

    context, monitor = health_context(_config(), {"rules_payload": {"global_summary": {"total": 4}}})
    task = RuleEvaluationTask(context)
    task._engine = Engine()

    result = task.execute(context)

    recorder = monitor.recorders["rules"]
    assert result.status == "success"
    assert recorder.outcomes == ["success"]
    assert recorder.metrics["warnings"] == 3


# ------------------------------------------------------------------ dispatch


class _DispatchEngine:
    def __init__(self, results: list[EventDispatchResult]) -> None:
        self._results = list(results)

    def dispatch(self, events, context):  # noqa: ANN001
        return self._results.pop(0)


def _rule_events(count: int) -> list[dict[str, str]]:
    return [{"id": str(i), "name": "n", "timestamp": "t", "event_type": "e"} for i in range(count)]


def test_dispatch_records_success_and_failure_with_totals() -> None:
    context, monitor = health_context(_config(), {"rule_events": _rule_events(3)})
    task = EventDispatchTask()
    task._engine = _DispatchEngine(
        [
            EventDispatchResult(dispatched=2, skipped=1, failed=0),
            EventDispatchResult(dispatched=1, skipped=0, failed=2),
            EventDispatchResult(dispatched=0, skipped=0, failed=1),
        ]
    )
    recorder_metrics = lambda: monitor.recorders["dispatch"].metrics  # noqa: E731

    first = task.execute(context)
    assert first.status == "success"
    assert first.payload == {"dispatched": 2, "skipped": 1, "failed": 0}
    assert recorder_metrics()["dispatched"] == 2
    assert recorder_metrics()["skipped"] == 1
    assert recorder_metrics()["failed"] == 0
    assert recorder_metrics()["failed_total"] == 0

    second = task.execute(context)
    assert second.status == "failed"
    assert second.reason == "dispatch_failed"
    assert second.message == "2/3"
    assert recorder_metrics()["failed"] == 2
    assert recorder_metrics()["failed_total"] == 2

    context.set_resource("rule_events", _rule_events(1))
    third = task.execute(context)
    assert third.message == "1/1"
    assert recorder_metrics()["failed_total"] == 3

    recorder = monitor.recorders["dispatch"]
    assert recorder.outcomes == ["success", "error", "error"]
    assert recorder.last("error") == ("dispatch_failed", "1/1")


# ------------------------------------------------------------------ mcmot pipeline


class _Node:
    def __init__(self, health_node: str | None, result: TaskResult | Exception) -> None:
        self.health_node = health_node
        self._result = result
        self.calls = 0

    def execute(self, context):  # noqa: ANN001
        self.calls += 1
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


def _pipeline_nodes(ingest: TaskResult, mcmot: TaskResult | Exception):
    return [
        _Node("ingest", ingest),
        _Node("mcmot", mcmot),
        _Node("matching", TaskResult(status="success")),
        _Node("format", TaskResult(status="success")),
        _Node("rules", TaskResult(status="success")),
        _Node("dispatch", TaskResult(status="success")),
    ]


def _skipped(monitor) -> list[str]:  # noqa: ANN001
    return [node_id for node_id, rec in monitor.recorders.items() if rec.outcomes == ["skip"]]


@pytest.mark.parametrize(
    ("mcmot_payload", "expected_reason"),
    [
        ({"success": True, "matching_performed": False}, "cadence_not_due"),
        ({"success": False, "matching_performed": True}, "mcmot_failed"),
    ],
)
def test_pipeline_records_downstream_nodes_as_skipped_on_early_return(mcmot_payload, expected_reason) -> None:
    context, monitor = health_context(_config(), {"trajectory_store": object()})
    nodes = _pipeline_nodes(
        TaskResult(status="success", payload={"has_new_data": True}),
        TaskResult(status="skipped", payload=mcmot_payload),
    )

    result = MCMOTPipelineTask(context, nodes=nodes).run(context)

    assert result.payload["reason"] == expected_reason
    assert [node.calls for node in nodes] == [1, 1, 0, 0, 0, 0]
    assert sorted(_skipped(monitor)) == ["dispatch", "format", "matching", "rules"]


def test_pipeline_records_downstream_nodes_as_skipped_without_new_data() -> None:
    context, monitor = health_context(_config())
    nodes = _pipeline_nodes(
        TaskResult(status="skipped", payload={"has_new_data": False}),
        TaskResult(status="success"),
    )

    result = MCMOTPipelineTask(context, nodes=nodes).run(context)

    assert result.payload["reason"] == "no_new_data"
    assert [node.calls for node in nodes] == [1, 0, 0, 0, 0, 0]
    assert sorted(_skipped(monitor)) == ["dispatch", "format", "matching", "mcmot", "rules"]


def test_pipeline_records_downstream_nodes_as_skipped_when_a_node_raises() -> None:
    context, monitor = health_context(_config(), {"trajectory_store": object()})
    nodes = _pipeline_nodes(
        TaskResult(status="success", payload={"has_new_data": True}),
        RuntimeError("boom"),
    )

    with pytest.raises(RuntimeError):
        MCMOTPipelineTask(context, nodes=nodes).run(context)

    assert sorted(_skipped(monitor)) == ["dispatch", "format", "matching", "rules"]


def test_pipeline_does_not_mark_executed_nodes_as_skipped() -> None:
    context, monitor = health_context(_config(), {"trajectory_store": object()})
    nodes = _pipeline_nodes(
        TaskResult(status="success", payload={"has_new_data": True}),
        TaskResult(status="success", payload={"success": True, "matching_performed": True}),
    )

    result = MCMOTPipelineTask(context, nodes=nodes).run(context)

    assert result.status == "mcmot_pipeline_done"
    assert [node.calls for node in nodes] == [1, 1, 1, 1, 1, 1]
    assert _skipped(monitor) == []
