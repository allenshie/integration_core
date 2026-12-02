"""MONITOR_ENDPOINT 等三個鍵與 MQTT_ENABLED 已移除：程式不再讀取，設定時只有啟動檢查的警告。"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import subprocess
import sys
import warnings
from pathlib import Path

import pytest
import smart_workflow
from loguru import logger

from integration.config.settings import AppConfig, MqttConfig
from integration.env_rules import KEYS, check_env

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import main as integration_main  # noqa: E402

MONITOR_KEYS = ("MONITOR_ENDPOINT", "INTEGRATION_MONITOR_SERVICE_NAME", "MONITOR_SERVICE_NAME")
BASE = {"MCMOT_TRACKING_CONFIG_PATH": "t.yaml", "MCMOT_CAMERA_CONFIG_PATH": "c.yaml"}


def _set_monitor_env(monkeypatch, configured: bool) -> None:
    for key in MONITOR_KEYS:
        monkeypatch.delenv(key, raising=False)
    if configured:
        monkeypatch.setenv("MONITOR_ENDPOINT", "http://monitor.invalid:9400")
        monkeypatch.setenv("INTEGRATION_MONITOR_SERVICE_NAME", "integration-x")
        monkeypatch.setenv("MONITOR_SERVICE_NAME", "integration-y")


@pytest.mark.parametrize("configured", [False, True], ids=["unset", "set"])
def test_build_context_creates_client_without_endpoint(monkeypatch, configured: bool) -> None:
    _set_monitor_env(monkeypatch, configured)
    calls: list[tuple[tuple, dict]] = []

    class _Recorder:
        def __init__(self, *args, **kwargs) -> None:
            calls.append((args, kwargs))

    monkeypatch.setattr(integration_main, "MonitoringClient", _Recorder)

    context = integration_main.build_context(AppConfig())

    assert calls == [((None,), {})]
    assert isinstance(context.monitor, _Recorder)


@pytest.mark.parametrize("configured", [False, True], ids=["unset", "set"])
def test_build_context_does_not_warn_about_the_deprecated_client(monkeypatch, caplog, configured: bool) -> None:
    _set_monitor_env(monkeypatch, configured)
    found: list[str] = []
    handler_id = logger.add(lambda m: found.append(m.record["message"]), level="WARNING")
    try:
        with warnings.catch_warnings(record=True) as caught, caplog.at_level(logging.WARNING):
            warnings.simplefilter("always")
            context = integration_main.build_context(AppConfig())
    finally:
        logger.remove(handler_id)

    assert isinstance(context.monitor, smart_workflow.MonitoringClient)
    assert context.monitor.monitor_endpoint is None
    assert [w for w in caught if issubclass(w.category, DeprecationWarning)] == []
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    assert found == []


# settings.py 在 import 時就讀環境變數，所以在設定了 MONITOR_ENDPOINT 的新程序裡載入設定。
FRESH_PROCESS = r"""
import json, logging, sys, warnings
sys.path[:0] = [sys.argv[1], sys.argv[2]]
warnings.simplefilter("always")
logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    import main
    from integration.config.settings import load_config
    context = main.build_context(load_config())
print(json.dumps({
    "endpoint": context.monitor.monitor_endpoint,
    "deprecations": [str(w.message) for w in caught if issubclass(w.category, DeprecationWarning)],
}))
"""


def test_monitor_endpoint_in_the_environment_is_ignored_at_load_time() -> None:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "MCMOT_ENABLED": "0",
           "MONITOR_ENDPOINT": "http://monitor.invalid:9400", "INTEGRATION_MONITOR_SERVICE_NAME": "integration-x"}
    result = subprocess.run([sys.executable, "-c", FRESH_PROCESS, str(PROJECT_ROOT), str(PROJECT_ROOT / "src")],
                            env=env, cwd=PROJECT_ROOT, capture_output=True, text=True, check=True)
    data = json.loads(result.stdout.strip().splitlines()[-1])

    assert data == {"endpoint": None, "deprecations": []}
    assert "MonitoringClient" not in result.stderr


def test_app_config_has_no_monitor_fields() -> None:
    names = {f.name for f in dataclasses.fields(AppConfig)}

    assert "monitor_endpoint" not in names
    assert "monitor_service_name" not in names


def test_mqtt_config_has_no_enabled_field() -> None:
    assert "enabled" not in {f.name for f in dataclasses.fields(MqttConfig)}


@pytest.mark.parametrize("key", [*MONITOR_KEYS, "MQTT_ENABLED"])
def test_removed_keys_are_listed_as_removed(key: str) -> None:
    assert KEYS[key].category == "H"


@pytest.mark.parametrize("key", [*MONITOR_KEYS, "MQTT_ENABLED"])
def test_removed_keys_only_warn_that_they_can_be_deleted(key: str) -> None:
    issues = check_env({**BASE, key: "1"})

    assert [(i.key, i.rule) for i in issues] == [(key, "removed")]
    assert issues[0].message == "程式不再讀取，可以刪除"
