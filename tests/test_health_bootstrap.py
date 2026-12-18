from __future__ import annotations

import json
import logging
import socket
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
from loguru import logger
from smart_workflow import HealthRuntime, MonitoringClient, TaskContext

from integration.runtime import health_bootstrap
from integration.runtime.health_bootstrap import start_health_reporting
from integration.runtime.health_settings import HealthSettings

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import main as integration_main  # noqa: E402

MCMOT_CLASS = "integration.pipeline.tasks.pipelines:MCMOTPipelineTask"


@pytest.fixture
def loguru_messages():
    messages: list[str] = []
    handler_id = logger.add(lambda message: messages.append(str(message)), level="DEBUG")
    yield messages
    logger.remove(handler_id)


def _schedule(tmp_path) -> Path:
    path = tmp_path / "schedule.json"
    path.write_text(
        json.dumps({"pipelines": {"mcmot": {"class": MCMOT_CLASS}}, "phases": {"working": "mcmot"}})
    )
    return path


def _config(schedule_path, **overrides):
    values = dict(
        pipeline_schedule_path=str(schedule_path) if schedule_path else None,
        loop_interval_seconds=1.0,
        retry_backoff_seconds=10.0,
        mcmot_enabled=False,
        format_task=SimpleNamespace(enabled=True),
        matching_broadcast=SimpleNamespace(enabled=False),
        phase_messaging=SimpleNamespace(enabled=False),
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def _context(config) -> TaskContext:
    return TaskContext(logger=logging.getLogger("bootstrap-test"), config=config, monitor=MonitoringClient())


def _settings(**env: str) -> HealthSettings:
    base = {"INTEGRATION_HEALTH_INSTANCE": "unit-host"}
    base.update(env)
    return HealthSettings.from_env(base)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_disabled_creates_no_health_objects(monkeypatch) -> None:
    context = _context(_config(None))
    original = context.health
    called: list[str] = []
    monkeypatch.setattr(health_bootstrap, "collect_topology", lambda config: called.append("collect"))

    bootstrap = start_health_reporting(context, _settings(INTEGRATION_HEALTH_ENABLED="0"))

    assert bootstrap.monitor is None
    assert bootstrap.status_server is None
    assert bootstrap.health is None
    assert bootstrap.poller is None
    assert context.health is original
    assert context.health.enabled is False
    assert called == []
    bootstrap.stop()


def test_enabled_builds_monitor_runtime_and_status_server(tmp_path) -> None:
    context = _context(_config(_schedule(tmp_path)))
    port = _free_port()
    settings = _settings(
        INTEGRATION_HEALTH_STATUS_PORT=str(port),
        INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS="45",
    )

    bootstrap = start_health_reporting(context, settings)
    try:
        assert isinstance(context.health, HealthRuntime)
        assert context.health is bootstrap.health
        assert context.health.enabled is True
        assert context.health.loop_timeout_s == 45.0
        assert context.health.monitor is bootstrap.monitor
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=3) as response:
            body = json.loads(response.read())
        assert body["service"] == "integration"
        assert body["instance"] == "unit-host"
    finally:
        bootstrap.stop()

    with pytest.raises(OSError):
        urllib.request.urlopen(f"http://127.0.0.1:{port}/status", timeout=1)


def test_status_server_is_optional(tmp_path) -> None:
    context = _context(_config(_schedule(tmp_path)))

    bootstrap = start_health_reporting(context, _settings())
    try:
        assert bootstrap.monitor is not None
        assert bootstrap.status_server is None
    finally:
        bootstrap.stop()


def test_status_server_bind_failure_is_logged_and_ignored(tmp_path, loguru_messages) -> None:
    context = _context(_config(_schedule(tmp_path)))
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]

        bootstrap = start_health_reporting(context, _settings(INTEGRATION_HEALTH_STATUS_PORT=str(port)))
        try:
            assert bootstrap.monitor is not None
            assert bootstrap.status_server is None
            assert context.health.enabled is True
        finally:
            bootstrap.stop()

    assert any("ERROR" in line and str(port) in line for line in loguru_messages)


def test_observation_mode_is_logged(tmp_path, loguru_messages) -> None:
    context = _context(_config(_schedule(tmp_path)))

    bootstrap = start_health_reporting(context, _settings(INTEGRATION_HEALTH_EXIT_ON_FAILURE="0"))
    bootstrap.stop()

    assert any(
        "WARNING" in line and "INTEGRATION_HEALTH_EXIT_ON_FAILURE=0" in line for line in loguru_messages
    )


def test_health_library_logs_reach_loguru(tmp_path, loguru_messages) -> None:
    context = _context(_config(_schedule(tmp_path)))

    bootstrap = start_health_reporting(context, _settings())
    try:
        logging.getLogger("smart_workflow.health").info("summary-line-for-test")
        logging.getLogger("smart_health_record").warning("transition-line-for-test")
    finally:
        bootstrap.stop()

    assert any("INFO" in line and "summary-line-for-test" in line for line in loguru_messages)
    assert any("WARNING" in line and "transition-line-for-test" in line for line in loguru_messages)


# ------------------------------------------------------------------ run_daemon


class _Messaging:
    def __init__(self) -> None:
        self.closed = False

    def subscribe(self, route, handler):  # noqa: ANN001
        return None

    def close(self) -> None:
        self.closed = True


class _Runner:
    instances: list["_Runner"] = []

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        _Runner.instances.append(self)

    def run(self) -> None:
        return None


def _daemon_context(config) -> TaskContext:
    context = _context(config)
    context.set_resource("edge_event_store", SimpleNamespace(add_event=lambda event: None))
    context.set_resource("messaging_client", _Messaging())
    return context


@pytest.fixture
def fake_runner(monkeypatch):
    _Runner.instances = []
    monkeypatch.setattr(integration_main, "WorkflowRunner", _Runner)
    monkeypatch.delenv("INTEGRATION_HEALTH_SERVER_ENABLED", raising=False)
    monkeypatch.setenv("CONFIG_SUMMARY", "0")
    return _Runner


def test_run_daemon_without_health_reporting_keeps_noop_runtime(tmp_path, fake_runner, monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(health_bootstrap, "collect_topology", lambda config: calls.append("collect"))
    context = _daemon_context(_config(_schedule(tmp_path)))

    integration_main.run_daemon(context.config, context=context, health_settings=_settings(INTEGRATION_HEALTH_ENABLED="0"))

    runner = fake_runner.instances[0]
    assert runner.kwargs["health_state"] is None
    assert context.health.enabled is False
    assert calls == []
    assert context.get_resource("messaging_client").closed is True


def test_run_daemon_starts_and_stops_health_reporting(tmp_path, fake_runner, monkeypatch) -> None:
    order: list[str] = []
    real_start = health_bootstrap.start_health_reporting

    def start(context, settings):  # noqa: ANN001
        bootstrap = real_start(context, settings)
        original_stop = bootstrap.stop

        def stop():
            order.append("health.stop")
            original_stop()

        bootstrap.stop = stop
        order.append("health.start")
        return bootstrap

    class Runner(_Runner):
        def run(self) -> None:
            order.append("runner.run")

    monkeypatch.setattr(integration_main, "start_health_reporting", start)
    monkeypatch.setattr(integration_main, "WorkflowRunner", Runner)
    context = _daemon_context(_config(_schedule(tmp_path)))

    integration_main.run_daemon(context.config, context=context, health_settings=_settings())

    assert order == ["health.start", "runner.run", "health.stop"]
    assert isinstance(context.health, HealthRuntime)
    assert context.health.enabled is True
    assert Runner.instances[0].kwargs["context"] is context


def test_run_daemon_stops_the_connection_poller_before_closing_messaging(tmp_path, fake_runner, monkeypatch) -> None:
    # 關閉後的 MessagingClient 被問 is_connected 會重建 MQTT client 並回 False，
    # 結束時就會多一筆「external mqtt: ok -> unavailable」；所以輪詢要先停。
    from integration.runtime.health_externals import ConnectionPoller

    order: list[str] = []
    real_stop = ConnectionPoller.stop

    def poller_stop(self) -> None:  # noqa: ANN001
        order.append("poller.stop")
        real_stop(self)

    class _ConnectedMessaging(_Messaging):
        def is_connected(self, route):  # noqa: ANN001
            return True

        def close(self) -> None:
            order.append("messaging.close")
            super().close()

    monkeypatch.setattr(ConnectionPoller, "stop", poller_stop)
    context = _daemon_context(_config(_schedule(tmp_path)))
    context.set_resource("messaging_client", _ConnectedMessaging())

    integration_main.run_daemon(context.config, context=context, health_settings=_settings())

    assert order[:2] == ["poller.stop", "messaging.close"]


def test_stop_externals_then_stop_is_idempotent(tmp_path) -> None:
    context = _context(_config(_schedule(tmp_path)))
    context.set_resource("messaging_client", SimpleNamespace(is_connected=lambda route: True))

    bootstrap = start_health_reporting(context, _settings())
    poller = bootstrap.poller
    assert poller is not None and poller.running

    bootstrap.stop_externals()
    assert poller.running is False
    assert bootstrap.monitor is not None  # 健康回報其他部分照常，直到 stop()
    bootstrap.stop_externals()
    bootstrap.stop()
    bootstrap.stop()


def test_run_daemon_rejects_loop_timeout_not_above_interval_and_backoff(tmp_path, fake_runner) -> None:
    context = _daemon_context(_config(_schedule(tmp_path), loop_interval_seconds=5.0, retry_backoff_seconds=10.0))

    with pytest.raises(RuntimeError) as excinfo:
        integration_main.run_daemon(
            context.config,
            context=context,
            health_settings=_settings(INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS="15"),
        )

    assert "INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS" in str(excinfo.value)
    assert fake_runner.instances == []


def test_run_daemon_accepts_short_loop_timeout_when_health_is_disabled(tmp_path, fake_runner) -> None:
    context = _daemon_context(_config(_schedule(tmp_path), loop_interval_seconds=5.0, retry_backoff_seconds=10.0))

    integration_main.run_daemon(
        context.config,
        context=context,
        health_settings=_settings(
            INTEGRATION_HEALTH_ENABLED="0", INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS="15"
        ),
    )

    assert len(fake_runner.instances) == 1


def test_enabled_log_lists_extra_nodes(tmp_path, loguru_messages) -> None:
    from integration.runtime.health_topology import HealthNodeSpec

    context = _context(_config(_schedule(tmp_path)))
    context.set_resource(
        "health_extra_nodes",
        [HealthNodeSpec("event-api", "外部 API", lane="background", track_stale=False, stuck_after_s=15.0)],
    )

    bootstrap = start_health_reporting(context, _settings())
    bootstrap.stop()

    enabled = [line for line in loguru_messages if "健康回報已啟用" in line]
    assert len(enabled) == 1
    assert "dispatch" in enabled[0]
    assert "event-api" in enabled[0]


def test_enabled_log_lists_externals(tmp_path, loguru_messages) -> None:
    context = _context(_config(_schedule(tmp_path)))

    bootstrap = start_health_reporting(context, _settings())
    bootstrap.stop()

    enabled = [line for line in loguru_messages if "健康回報已啟用" in line]
    assert len(enabled) == 1
    assert "外部 mqtt" in enabled[0]


def test_connection_externals_are_polled_until_stop(tmp_path) -> None:
    context = _context(_config(_schedule(tmp_path)))
    asked: list[str] = []
    connected = {"value": False}

    def is_connected(route):  # noqa: ANN001
        asked.append(route)
        return connected["value"]

    context.set_resource("messaging_client", SimpleNamespace(is_connected=is_connected))

    bootstrap = start_health_reporting(context, _settings())
    poller = bootstrap.poller
    try:
        assert poller is not None and poller.running
        poller.poll_once()
        bootstrap.monitor.evaluate_once()
        status = bootstrap.monitor.status()
        assert status["externals"]["mqtt"]["state"] == "unavailable"
        assert status["externals"]["mqtt"]["reason"] == "disconnected"
        assert "edge_events" in asked
    finally:
        bootstrap.stop()

    assert poller.running is False
    assert bootstrap.poller is None


def test_no_poller_without_connection_externals(tmp_path) -> None:
    context = _context(_config(_schedule(tmp_path), edge_events=SimpleNamespace(backend="http")))

    bootstrap = start_health_reporting(context, _settings())
    try:
        assert bootstrap.poller is None
    finally:
        bootstrap.stop()


# ------------------------------------------------------------------ background_services


class _Service:
    def __init__(self, name: str, order: list[str], *, fail_start: bool = False, fail_stop: bool = False) -> None:
        self.name = name
        self.order = order
        self.fail_start = fail_start
        self.fail_stop = fail_stop
        self.context = None

    def start(self, context) -> None:  # noqa: ANN001
        self.order.append(f"{self.name}.start")
        if self.fail_start:
            raise RuntimeError(f"{self.name} cannot start")
        self.context = context

    def stop(self) -> None:
        self.order.append(f"{self.name}.stop")
        if self.fail_stop:
            raise RuntimeError(f"{self.name} cannot stop")


def _tracking_health(monkeypatch, order: list[str]) -> None:
    real_start = health_bootstrap.start_health_reporting

    def start(context, settings):  # noqa: ANN001
        bootstrap = real_start(context, settings)
        original_stop = bootstrap.stop

        def stop():
            order.append("health.stop")
            original_stop()

        bootstrap.stop = stop
        order.append("health.start")
        return bootstrap

    monkeypatch.setattr(integration_main, "start_health_reporting", start)


def test_run_daemon_starts_services_before_workflow_and_stops_them_in_reverse(
    tmp_path, fake_runner, monkeypatch
) -> None:
    order: list[str] = []
    _tracking_health(monkeypatch, order)

    class Runner(_Runner):
        def run(self) -> None:
            order.append("runner.run")

    monkeypatch.setattr(integration_main, "WorkflowRunner", Runner)
    context = _daemon_context(_config(_schedule(tmp_path)))
    first, second = _Service("first", order), _Service("second", order)
    context.set_resource("background_services", [first, second])

    integration_main.run_daemon(context.config, context=context, health_settings=_settings())

    assert order == [
        "health.start",
        "first.start",
        "second.start",
        "runner.run",
        "second.stop",
        "first.stop",
        "health.stop",
    ]
    assert first.context is context


def test_service_start_failure_stops_started_services_and_fails(tmp_path, fake_runner, monkeypatch) -> None:
    order: list[str] = []
    _tracking_health(monkeypatch, order)
    context = _daemon_context(_config(_schedule(tmp_path)))
    context.set_resource(
        "background_services",
        [_Service("first", order), _Service("second", order, fail_start=True), _Service("third", order)],
    )

    with pytest.raises(RuntimeError, match="second cannot start"):
        integration_main.run_daemon(context.config, context=context, health_settings=_settings())

    assert order == ["health.start", "first.start", "second.start", "first.stop", "health.stop"]
    assert fake_runner.instances == []
    assert context.get_resource("messaging_client").closed is True


def test_service_stop_failure_is_logged_and_cleanup_continues(
    tmp_path, fake_runner, monkeypatch, loguru_messages
) -> None:
    order: list[str] = []
    _tracking_health(monkeypatch, order)
    context = _daemon_context(_config(_schedule(tmp_path)))
    context.set_resource(
        "background_services",
        [_Service("first", order), _Service("second", order, fail_stop=True)],
    )

    integration_main.run_daemon(context.config, context=context, health_settings=_settings())

    assert order[-3:] == ["second.stop", "first.stop", "health.stop"]
    assert any("WARNING" in line and "second cannot stop" in line for line in loguru_messages)


def test_services_start_when_health_reporting_is_disabled(tmp_path, fake_runner) -> None:
    order: list[str] = []
    context = _daemon_context(_config(_schedule(tmp_path)))
    context.set_resource("background_services", [_Service("only", order)])

    integration_main.run_daemon(
        context.config, context=context, health_settings=_settings(INTEGRATION_HEALTH_ENABLED="0")
    )

    assert order == ["only.start", "only.stop"]


@pytest.mark.parametrize("services", [object(), [object()]])
def test_invalid_background_services_fail_before_starting(tmp_path, fake_runner, services) -> None:
    context = _daemon_context(_config(_schedule(tmp_path)))
    context.set_resource("background_services", services)

    with pytest.raises(RuntimeError, match="background_services"):
        integration_main.run_daemon(context.config, context=context, health_settings=_settings())

    assert fake_runner.instances == []
