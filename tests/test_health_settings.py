from __future__ import annotations

import pytest
from loguru import logger

from integration.runtime import health_runtime
from integration.env_rules import parse_bool
from integration.runtime.health_settings import HealthSettings


@pytest.fixture
def loguru_messages():
    messages: list[str] = []
    handler_id = logger.add(lambda message: messages.append(str(message)), level="DEBUG")
    yield messages
    logger.remove(handler_id)


def test_defaults_when_nothing_is_set() -> None:
    settings = HealthSettings.from_env({})

    assert settings.enabled is True
    assert settings.exit_on_failure is True
    assert settings.status_host == "127.0.0.1"
    assert settings.status_port is None
    assert settings.loop_timeout_s == 120.0
    assert settings.stale_after_override is None
    assert settings.report_interval_s == 5.0
    assert settings.summary_interval_s == 60.0
    assert settings.summary_ok_interval_s == 60.0
    assert settings.service == "integration"
    assert settings.instance is None


def test_blank_values_fall_back_to_defaults() -> None:
    env = {
        "INTEGRATION_HEALTH_ENABLED": "  ",
        "INTEGRATION_HEALTH_EXIT_ON_FAILURE": "",
        "INTEGRATION_HEALTH_STATUS_HOST": " ",
        "INTEGRATION_HEALTH_STATUS_PORT": "",
        "INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS": " ",
        "INTEGRATION_HEALTH_STALE_AFTER_SECONDS": "",
        "INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS": "",
        "INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS": "",
        "INTEGRATION_HEALTH_SERVICE": "",
        "INTEGRATION_HEALTH_INSTANCE": " ",
    }

    assert HealthSettings.from_env(env) == HealthSettings.from_env({})


@pytest.mark.parametrize("value", ["0", "off", "OFF", "false", "no", " Off "])
def test_off_values_disable_flags(value: str) -> None:
    settings = HealthSettings.from_env(
        {"INTEGRATION_HEALTH_ENABLED": value, "INTEGRATION_HEALTH_EXIT_ON_FAILURE": value}
    )

    assert settings.enabled is False
    assert settings.exit_on_failure is False


def test_health_bools_use_the_shared_parse_bool_rules() -> None:
    assert parse_bool(None, True) is True
    assert parse_bool("", False) is False
    assert parse_bool("   ", True) is True
    assert parse_bool("1", False) is True
    assert parse_bool("yes", False) is True
    assert parse_bool("anything", False) is False  # 無法辨識：用預設值
    assert parse_bool("off", True) is False
    assert HealthSettings.from_env({"INTEGRATION_HEALTH_EXIT_ON_FAILURE": "anything"}).exit_on_failure is True


def test_explicit_values_are_parsed() -> None:
    settings = HealthSettings.from_env(
        {
            "INTEGRATION_HEALTH_STATUS_HOST": "0.0.0.0",
            "INTEGRATION_HEALTH_STATUS_PORT": "18081",
            "INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS": "45.5",
            "INTEGRATION_HEALTH_STALE_AFTER_SECONDS": "12",
            "INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS": "2",
            "INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS": "30",
            "INTEGRATION_HEALTH_SERVICE": "integration-test",
            "INTEGRATION_HEALTH_INSTANCE": "node-a",
        }
    )

    assert settings.status_host == "0.0.0.0"
    assert settings.status_port == 18081
    assert settings.loop_timeout_s == 45.5
    assert settings.stale_after_override == 12.0
    assert settings.report_interval_s == 2.0
    assert settings.summary_interval_s == 30.0
    assert settings.summary_ok_interval_s == 30.0
    assert settings.service == "integration-test"
    assert settings.resolve_instance() == "node-a"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("INTEGRATION_HEALTH_STATUS_PORT", "abc"),
        ("INTEGRATION_HEALTH_STATUS_PORT", "8081.5"),
        ("INTEGRATION_HEALTH_STATUS_PORT", "70000"),
        ("INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS", "soon"),
        ("INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS", "0"),
        ("INTEGRATION_HEALTH_STALE_AFTER_SECONDS", "-1"),
        ("INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS", "x"),
        ("INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS", "nan"),
        ("INTEGRATION_HEALTH_SERVICE", "Integration"),
    ],
)
def test_invalid_values_fail_with_key_name(name: str, value: str) -> None:
    with pytest.raises(RuntimeError) as excinfo:
        HealthSettings.from_env({name: value})

    assert name in str(excinfo.value)


@pytest.mark.parametrize("summary", ["0", "5", "3"])
def test_summary_ok_interval_is_unset_when_not_longer_than_report_interval(summary: str) -> None:
    settings = HealthSettings.from_env(
        {
            "INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS": "5",
            "INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS": summary,
        }
    )

    assert settings.summary_ok_interval_s is None


def test_instance_defaults_to_hostname(monkeypatch) -> None:
    monkeypatch.setattr("socket.gethostname", lambda: "host-01")

    assert HealthSettings.from_env({}).resolve_instance() == "host-01"


def test_invalid_instance_falls_back_to_default_with_warning(monkeypatch, loguru_messages) -> None:
    monkeypatch.setattr("socket.gethostname", lambda: "Host.Example")

    assert HealthSettings.from_env({}).resolve_instance() == "default"
    assert any("WARNING" in line and "default" in line for line in loguru_messages)

    loguru_messages.clear()
    settings = HealthSettings.from_env({"INTEGRATION_HEALTH_INSTANCE": "9node"})
    assert settings.resolve_instance() == "default"
    assert any("INTEGRATION_HEALTH_INSTANCE" in line for line in loguru_messages)


def test_uppercase_hostname_is_lowercased(monkeypatch, loguru_messages) -> None:
    monkeypatch.setattr("socket.gethostname", lambda: "Edge-Host-01")

    assert HealthSettings.from_env({}).resolve_instance() == "edge-host-01"
    assert not any("WARNING" in line for line in loguru_messages)


def test_uppercase_instance_setting_is_lowercased() -> None:
    settings = HealthSettings.from_env({"INTEGRATION_HEALTH_INSTANCE": "Node-A"})

    assert settings.resolve_instance() == "node-a"


def test_loop_timeout_must_exceed_interval_plus_backoff() -> None:
    settings = HealthSettings.from_env({"INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS": "15"})

    settings.check_loop_timeout(5, 9.5)
    with pytest.raises(RuntimeError) as excinfo:
        settings.check_loop_timeout(5, 10)

    message = str(excinfo.value)
    for key in (
        "INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS",
        "LOOP_INTERVAL_SECONDS",
        "RETRY_BACKOFF_SECONDS",
    ):
        assert key in message
    for value in ("15", "5", "10"):
        assert value in message


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, False), ("", False), ("  ", False), ("1", True), ("off", False), ("true", True)],
)
def test_probe_server_flag_uses_the_same_parsing(monkeypatch, value, expected) -> None:
    if value is None:
        monkeypatch.delenv("INTEGRATION_HEALTH_SERVER_ENABLED", raising=False)
    else:
        monkeypatch.setenv("INTEGRATION_HEALTH_SERVER_ENABLED", value)

    assert health_runtime.is_health_enabled() is expected
