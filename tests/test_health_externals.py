from __future__ import annotations

import logging
import threading
from types import SimpleNamespace

import pytest
from smart_health_record import HealthMonitor
from smart_workflow import TaskContext

from integration.runtime.health_externals import (
    MQTT_EXTERNAL,
    ConnectionPoller,
    HealthExternalSpec,
    health_external,
    mqtt_external,
    register_externals,
    resolve_externals,
    uses_mqtt,
)


def _http(external_id="event-api", **overrides):
    values = dict(label="Event API", kind="http")
    values.update(overrides)
    return HealthExternalSpec(external_id, **values)


def test_mqtt_external_is_a_connection_external() -> None:
    spec = mqtt_external("edge_events")

    assert spec.external_id == MQTT_EXTERNAL == "mqtt"
    assert spec.label == "MQTT broker"
    assert spec.kind == "mqtt"
    assert spec.mode == "connection"
    assert spec.route == "edge_events"


@pytest.mark.parametrize(
    ("section", "expected"),
    [
        (None, True),
        (SimpleNamespace(), True),
        (SimpleNamespace(backend=None), True),
        (SimpleNamespace(backend=" MQTT "), True),
        (SimpleNamespace(backend="http"), False),
    ],
)
def test_uses_mqtt_follows_messaging_defaults(section, expected) -> None:
    assert uses_mqtt(section) is expected


def test_resolve_externals_registers_each_id_once_and_collects_routes() -> None:
    resolved = resolve_externals(
        [
            mqtt_external("edge_events"),
            _http("event-api", probe_idle_s=60.0),
            mqtt_external("phase_publish"),
            mqtt_external("edge_events"),
            _http("event-api", probe_idle_s=60.0),
        ]
    )

    assert [item.spec.external_id for item in resolved] == ["mqtt", "event-api"]
    assert resolved[0].routes == ("edge_events", "phase_publish")
    assert resolved[0].spec.route is None
    assert resolved[1].routes == ()
    assert resolved[1].spec.probe_idle_s == 60.0


def test_resolve_externals_rejects_conflicting_definitions() -> None:
    with pytest.raises(RuntimeError) as excinfo:
        resolve_externals([_http("event-api", failure_threshold=3), _http("event-api", failure_threshold=5)])

    assert "event-api" in str(excinfo.value)


def _monitor(*specs: HealthExternalSpec, clock=None) -> HealthMonitor:
    now = clock or (lambda: 0.0)
    monitor = HealthMonitor("integration", "unit-host", clock=now)
    monitor.add_lane("main", "主迴圈")
    register_externals(monitor, resolve_externals(specs))
    monitor.add_node("node", "節點", "main", externals=[spec.external_id for spec in specs])
    return monitor


def test_register_externals_passes_threshold_and_probe() -> None:
    monitor = _monitor(_http("event-api", failure_threshold=2, probe_idle_s=30.0), mqtt_external("edge_events"))
    monitor.evaluate_once()

    externals = {item["id"]: item for item in monitor.topology()["externals"]}
    assert externals == {
        "event-api": {"id": "event-api", "label": "Event API", "kind": "http"},
        "mqtt": {"id": "mqtt", "label": "MQTT broker", "kind": "mqtt"},
    }
    api = monitor.external("event-api")
    assert api.next_probe_in_s() == 0  # 有 probe_idle_s：還沒有結果時立刻探測
    assert monitor.external("mqtt").next_probe_in_s() is None
    api.record_failure("api_unreachable", "refused")
    api.record_failure("api_unreachable", "refused")
    monitor.evaluate_once()
    assert monitor.status()["externals"]["event-api"]["state"] == "unavailable"  # 門檻 2


def test_health_external_returns_noop_without_monitor() -> None:
    context = TaskContext(logger=logging.getLogger("x"), config=SimpleNamespace(), monitor=None)

    external = health_external(context, "event-api")

    external.record_success()
    external.record_failure("api_unreachable", "x")
    external.record_probe_success()
    external.set_connected(False)
    external.set_metric("last_status", 200)
    assert external.next_probe_in_s() is None


def test_health_external_returns_the_registered_recorder() -> None:
    monitor = _monitor(_http("event-api"))
    context = SimpleNamespace(health=SimpleNamespace(monitor=monitor))

    assert health_external(context, "event-api") is monitor.external("event-api")
    assert health_external(context, "no-such").next_probe_in_s() is None


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def set_connected(self, *args) -> None:  # noqa: ANN002
        self.calls.append(args)


class _Client:
    def __init__(self, values) -> None:  # noqa: ANN001
        self.values = values
        self.asked: list[str] = []

    def is_connected(self, route):  # noqa: ANN001
        self.asked.append(route)
        value = self.values[route]
        if isinstance(value, Exception):
            raise value
        return value


def _poller(client, routes=("edge_events",)):
    context = TaskContext(logger=logging.getLogger("poller-test"), config=SimpleNamespace(), monitor=None)
    if client is not None:
        context.set_resource("messaging_client", client)
    recorder = _Recorder()
    resolved = resolve_externals([mqtt_external(route) for route in routes])
    monitor = SimpleNamespace(external=lambda external_id: recorder)
    return ConnectionPoller(context, monitor, resolved), recorder, context


def test_poller_records_only_changes() -> None:
    client = _Client({"edge_events": True})
    poller, recorder, _ = _poller(client)

    poller.poll_once()
    poller.poll_once()
    client.values["edge_events"] = False
    poller.poll_once()
    poller.poll_once()
    client.values["edge_events"] = True
    poller.poll_once()

    assert recorder.calls == [(True,), (False, "disconnected"), (True,)]


@pytest.mark.parametrize("value", [None, "yes", RuntimeError("boom")])
def test_poller_ignores_unknown_values(value) -> None:
    poller, recorder, _ = _poller(_Client({"edge_events": value}))

    poller.poll_once()

    assert recorder.calls == []


def test_poller_waits_for_the_messaging_client() -> None:
    poller, recorder, context = _poller(None)

    poller.poll_once()
    assert recorder.calls == []

    context.set_resource("messaging_client", _Client({"edge_events": True}))
    poller.poll_once()
    assert recorder.calls == [(True,)]


def test_poller_treats_any_disconnected_route_as_down() -> None:
    client = _Client({"edge_events": True, "phase_publish": False})
    poller, recorder, _ = _poller(client, routes=("edge_events", "phase_publish"))

    poller.poll_once()
    assert recorder.calls == [(False, "disconnected")]

    client.values["phase_publish"] = None  # 無法判斷的 route 不影響結果
    poller.poll_once()
    assert recorder.calls == [(False, "disconnected"), (True,)]
    assert client.asked == ["edge_events", "phase_publish", "edge_events", "phase_publish"]


def test_poller_without_connection_externals_does_not_start() -> None:
    context = TaskContext(logger=logging.getLogger("x"), config=SimpleNamespace(), monitor=None)
    poller = ConnectionPoller(context, SimpleNamespace(), resolve_externals([_http()]))

    poller.start()

    assert poller.running is False
    poller.stop()


def test_poller_thread_polls_until_stopped() -> None:
    polled = threading.Event()

    class _SignalClient(_Client):
        def is_connected(self, route):  # noqa: ANN001
            polled.set()
            return super().is_connected(route)

    poller, recorder, _ = _poller(_SignalClient({"edge_events": True}))
    poller.start()
    try:
        assert polled.wait(2.0)
        assert poller.running is True
    finally:
        poller.stop()

    assert poller.running is False
    assert recorder.calls == [(True,)]


def test_poller_drives_the_external_state() -> None:
    now = [0.0]
    monitor = _monitor(mqtt_external("edge_events"), clock=lambda: now[0])
    context = TaskContext(logger=logging.getLogger("x"), config=SimpleNamespace(), monitor=None)
    client = _Client({"edge_events": False})
    context.set_resource("messaging_client", client)
    poller = ConnectionPoller(context, monitor, resolve_externals([mqtt_external("edge_events")]))

    monitor.evaluate_once()  # 開始計時
    poller.poll_once()
    now[0] = 31.0  # 節點過了啟動寬限期才會顯示 external_unavailable
    monitor.evaluate_once()
    status = monitor.status()

    assert status["externals"]["mqtt"]["state"] == "unavailable"
    assert status["externals"]["mqtt"]["reason"] == "disconnected"
    assert status["nodes"]["node"]["state"] == "waiting"
    assert status["nodes"]["node"]["reason"] == "external_unavailable"
