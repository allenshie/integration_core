from __future__ import annotations

from types import SimpleNamespace

import pytest
from health_fakes import health_context
from smart_workflow import BaseTask, TaskError

from integration.pipeline.control.phase_task import PhaseTask
from integration.pipeline.control.scheduler import Phase


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Scheduler:
    def __init__(self, phase_name: str) -> None:
        self.phase_name = phase_name

    def current_phase(self, now=None) -> Phase:  # noqa: ANN001
        return Phase(name=self.phase_name, is_working_hours=True)


class _ChangeEngine:
    def on_phase_change(self, old_phase, new_phase, context) -> None:  # noqa: ANN001
        return None


class _Messaging:
    def __init__(self, result: bool | Exception = True) -> None:
        self.result = result
        self.calls = 0

    def publish(self, route_key, payload):  # noqa: ANN001
        self.calls += 1
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class _Pipeline:
    """執行時檢查 phase 節點的記錄，並把時鐘往前推，模擬耗時的 pipeline。"""

    def __init__(self, monitor, clock: _Clock) -> None:  # noqa: ANN001
        self.monitor = monitor
        self.clock = clock
        self.phase_calls_seen: list[list[str]] = []

    def execute(self, context) -> None:  # noqa: ANN001
        recorder = self.monitor.recorders.get("phase")
        self.phase_calls_seen.append([name for name, _ in recorder.calls] if recorder else [])
        self.clock.now += 100.0


def _build(broadcast_enabled: bool, messaging: _Messaging | None = None, phase_name: str = "working"):
    clock = _Clock()
    config = SimpleNamespace(
        phase_task=SimpleNamespace(engine_class=None),
        phase_change=SimpleNamespace(engine_class=None),
        phase_messaging=SimpleNamespace(
            enabled=broadcast_enabled,
            backend="mqtt",
            heartbeat_seconds=300,
            channel="integration/phase",
        ),
    )
    context, monitor = health_context(config, clock=clock)
    pipeline = _Pipeline(monitor, clock)
    context.set_resource("scheduler", _Scheduler(phase_name))
    context.set_resource("phase_task_change_engine", _ChangeEngine())
    context.set_resource("pipeline_registry", {"working": pipeline})
    context.set_resource("pipeline_policies", {})
    if messaging is not None:
        context.set_resource("messaging_client", messaging)
    return context, monitor, pipeline, clock


def test_phase_task_uses_the_workflow_execute() -> None:
    assert PhaseTask.execute is BaseTask.execute
    assert PhaseTask.health_node is None


def test_phase_record_excludes_pipeline_execution() -> None:
    context, monitor, pipeline, _ = _build(broadcast_enabled=True, messaging=_Messaging())

    result = PhaseTask().execute(context)

    recorder = monitor.recorders["phase"]
    assert result.status == "phase_pipeline"
    assert pipeline.phase_calls_seen == [["start", "success"]]
    assert recorder.outcomes == ["success"]
    assert recorder.metrics["duration_ms"] < 1000.0
    assert context.health.task_success_counts() == {"phase": 1}


def test_phase_records_success_for_rounds_without_publish() -> None:
    messaging = _Messaging()
    context, monitor, pipeline, _ = _build(broadcast_enabled=True, messaging=messaging)
    task = PhaseTask()

    task.execute(context)
    task.execute(context)

    assert messaging.calls == 1  # 第二輪 phase 不變，不需推播
    assert monitor.recorders["phase"].outcomes == ["success", "success"]
    assert len(pipeline.phase_calls_seen) == 2


def test_phase_records_success_when_broadcast_is_disabled() -> None:
    messaging = _Messaging()
    context, monitor, _, _ = _build(broadcast_enabled=False, messaging=messaging)

    PhaseTask().execute(context)

    assert messaging.calls == 0
    assert monitor.recorders["phase"].outcomes == ["success"]


@pytest.mark.parametrize("publish_result", [False, RuntimeError("broker down")])
def test_phase_records_publish_failed(publish_result) -> None:
    context, monitor, pipeline, _ = _build(broadcast_enabled=True, messaging=_Messaging(publish_result))

    result = PhaseTask().execute(context)

    recorder = monitor.recorders["phase"]
    assert result.status == "phase_pipeline"
    assert recorder.outcomes == ["error"]
    assert recorder.last("error")[0] == "publish_failed"
    assert len(pipeline.phase_calls_seen) == 1


def test_phase_records_publish_failed_without_messaging_client() -> None:
    context, monitor, _, _ = _build(broadcast_enabled=True, messaging=None)

    PhaseTask().execute(context)

    assert monitor.recorders["phase"].last("error")[0] == "publish_failed"


def test_missing_pipeline_is_not_recorded_on_phase() -> None:
    context, monitor, _, _ = _build(broadcast_enabled=False, phase_name="unknown")

    with pytest.raises(TaskError):
        PhaseTask().execute(context)

    assert monitor.recorders["phase"].outcomes == ["success"]


def test_phase_resolution_errors_are_recorded() -> None:
    context, monitor, _, _ = _build(broadcast_enabled=False)

    class BrokenEngine:
        def resolve(self, context):  # noqa: ANN001
            raise RuntimeError("clock broken")

    context.set_resource("phase_task_engine", BrokenEngine())

    with pytest.raises(RuntimeError):
        PhaseTask().execute(context)

    assert monitor.recorders["phase"].last("error")[0] == "exception"
