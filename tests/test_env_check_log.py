"""啟動時的環境變數檢查：只寫 log、同一個程序只執行一次，並且在載入設定之前執行。"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from loguru import logger

from integration.runtime import env_check

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

CLEAN = {"MCMOT_TRACKING_CONFIG_PATH": "t.yaml", "MCMOT_CAMERA_CONFIG_PATH": "c.yaml", "PATH": "/usr/bin"}


@pytest.fixture
def records(monkeypatch):
    monkeypatch.setattr(env_check, "_done", False)
    found: list[tuple[str, str]] = []
    handler_id = logger.add(lambda m: found.append((m.record["level"].name, m.record["message"])), level="DEBUG")
    yield found
    logger.remove(handler_id)


def test_clean_environment_logs_one_info_line(records) -> None:
    env_check.log_env_check(CLEAN)

    assert records == [("INFO", "環境變數檢查：2 個鍵，沒有問題")]


def test_issues_log_a_summary_then_one_warning_each(records) -> None:
    env_check.log_env_check({**CLEAN, "MQTT_PORT": "abc", "MQTT_HOTS": "x", "MQTT_PASSWORD": "<MQTT_PASSWORD>"})

    assert records[0] == ("WARNING", "環境變數檢查：3 項警告（不影響啟動；各鍵說明見 docs/ENV.md）")
    assert [level for level, _ in records[1:]] == ["WARNING"] * 3
    assert [message.split(":")[0] for _, message in records[1:]] == ["MQTT_HOTS", "MQTT_PASSWORD", "MQTT_PORT"]


def test_runs_only_once_per_process(records) -> None:
    env_check.log_env_check(CLEAN)
    env_check.log_env_check({"MQTT_PORT": "abc"})
    env_check.log_env_check()

    assert len(records) == 1


def test_check_failure_logs_a_single_line_and_does_not_raise(records, monkeypatch) -> None:
    def broken(env):  # noqa: ANN001
        raise RuntimeError("boom")

    monkeypatch.setattr(env_check, "check_env", broken)

    env_check.log_env_check(CLEAN)

    assert len(records) == 1
    assert records[0][0] == "WARNING" and "環境變數檢查失敗，略過" in records[0][1]
    assert "\n" not in records[0][1]


def test_reads_os_environ_by_default(records, monkeypatch) -> None:
    monkeypatch.setenv("MQTT_QOS", "7")

    env_check.log_env_check()

    assert any(message.startswith("MQTT_QOS:") for _, message in records)


def test_main_checks_environment_before_loading_config(monkeypatch) -> None:
    import main as entry

    calls: list[str] = []
    monkeypatch.setattr(entry, "log_env_check", lambda: calls.append("check"))
    monkeypatch.setattr(entry, "load_config", lambda: calls.append("load") or SimpleNamespace(log_level="INFO", mcmot_log_level="WARNING"))
    monkeypatch.setattr(entry, "setup_logging", lambda level, mcmot_level: None)
    monkeypatch.setattr(entry, "run_daemon", lambda config, context=None: calls.append("run"))

    assert entry.main() == 0
    assert calls == ["check", "load", "run"]


def test_main_with_given_config_still_checks_environment(monkeypatch) -> None:
    import main as entry

    calls: list[str] = []
    monkeypatch.setattr(entry, "log_env_check", lambda: calls.append("check"))
    monkeypatch.setattr(entry, "setup_logging", lambda level, mcmot_level: None)
    monkeypatch.setattr(entry, "run_daemon", lambda config, context=None: calls.append("run"))

    entry.main(config=SimpleNamespace(log_level="INFO", mcmot_log_level="WARNING"))

    assert calls == ["check", "run"]


def test_running_main_directly_checks_before_settings_fail_on_import() -> None:
    # settings.py 在 import 時就把 MQTT_PORT 轉成整數；直接執行 main.py 時，警告要先出現。
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "MQTT_PORT": "abc"}
    result = subprocess.run([sys.executable, "main.py"], cwd=PROJECT_ROOT, env=env,
                            capture_output=True, text=True, timeout=60)
    output = result.stdout + result.stderr

    assert result.returncode != 0
    warning = output.index("MQTT_PORT: 不是整數（收到 'abc'）")
    assert warning < output.index("Traceback") < output.index("ValueError")


def test_loading_main_as_a_module_does_not_check(monkeypatch, records) -> None:
    # app 以 spec_from_file_location 載入 main.py：載入本身不做檢查（app 已先呼叫過）。
    monkeypatch.setenv("MQTT_QOS", "7")
    spec = importlib.util.spec_from_file_location("integration_core_entry_under_test", PROJECT_ROOT / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert [m for _, m in records if "環境變數檢查" in m or m.startswith("MQTT_QOS")] == []
    assert env_check._done is False
