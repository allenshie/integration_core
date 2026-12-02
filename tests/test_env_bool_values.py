"""布林環境變數的解析：所有讀布林值的地方都用 env_rules.parse_bool。

1/true/yes/on 為開啟、0/false/no/off 為關閉（去空白、不分大小寫）；未設定、空白與無法辨識的值用預設值。
"""
from __future__ import annotations

import json
import logging

import pytest
from smart_workflow import BaseTask, TaskContext, TaskResult

from integration.config import settings
from integration.env_rules import KEYS, parse_bool
from integration.pipeline.pipeline import InitPipelineTask
from integration.pipeline.schedule import PipelineSpec
from integration.runtime import health_runtime
from integration.runtime.config_summary import should_print_config_summary
from integration.runtime.health_settings import HealthSettings
from integration.runtime.health_topology import HealthNodeSpec, collect_topology

# (值, 預期)：None 表示用該鍵的預設值。
ROWS = [
    ("off", False), ("OFF", False), (" 0", False), (" No ", False), ("false", False),
    ("1 ", True), ("yes", True), ("On", True),
    ("", None), ("  ", None), ("ture", None), ("enable", None), ("flase", None),
]


def _expected(name: str, expected: bool | None) -> bool:
    return parse_bool(KEYS[name].default, False) if expected is None else expected


# --- config/settings.py ---

SETTINGS_BOOLS = ["MQTT_ENABLED", "MQTT_RETAIN", "MQTT_AUTH_ENABLED", "FORMAT_TASK_ENABLED",
                  "PHASE_BROADCAST_ENABLED", "MCMOT_ENABLED", "GLOBAL_MAP_VIS_ENABLED",
                  "MATCHING_BROADCAST_ENABLED", "MATCHING_BROADCAST_RECORDING_ENABLED"]


@pytest.mark.parametrize(("value", "expected"), ROWS)
@pytest.mark.parametrize("name", SETTINGS_BOOLS)
def test_settings_env_bool(monkeypatch, name: str, value: str, expected: bool | None) -> None:
    monkeypatch.setenv(name, value)

    assert settings._env_bool(name, _expected(name, None)) is _expected(name, expected)


@pytest.mark.parametrize(("value", "expected"), [("enable", None), ("", None), ("on", True), ("0", False)])
def test_load_config_reads_bools_at_call_time(monkeypatch, value: str, expected: bool | None) -> None:
    monkeypatch.setenv("MATCHING_BROADCAST_ENABLED", value)
    monkeypatch.setenv("MCMOT_ENABLED", "0")

    config = settings.load_config()

    assert config.matching_broadcast.enabled is _expected("MATCHING_BROADCAST_ENABLED", expected)


@pytest.mark.parametrize("value", ["", "enable", "flase"])
def test_mcmot_stays_enabled_for_blank_or_unrecognized_values(monkeypatch, value: str) -> None:
    monkeypatch.setenv("MCMOT_ENABLED", value)
    monkeypatch.delenv("MCMOT_TRACKING_CONFIG_PATH", raising=False)

    with pytest.raises(RuntimeError, match="MCMOT_TRACKING_CONFIG_PATH"):
        settings.load_config()


# --- runtime/health_settings.py、health_runtime.py ---

HEALTH_BOOLS = {
    "INTEGRATION_HEALTH_ENABLED": lambda s: s.enabled,
    "INTEGRATION_HEALTH_EXIT_ON_FAILURE": lambda s: s.exit_on_failure,
}


@pytest.mark.parametrize(("value", "expected"), ROWS)
@pytest.mark.parametrize("name", sorted(HEALTH_BOOLS))
def test_health_settings_bool(name: str, value: str, expected: bool | None) -> None:
    assert HEALTH_BOOLS[name](HealthSettings.from_env({name: value})) is _expected(name, expected)


@pytest.mark.parametrize(("value", "expected"), ROWS + [(None, None)])
def test_health_server_switch(monkeypatch, value: str | None, expected: bool | None) -> None:
    if value is None:
        monkeypatch.delenv("INTEGRATION_HEALTH_SERVER_ENABLED", raising=False)
    else:
        monkeypatch.setenv("INTEGRATION_HEALTH_SERVER_ENABLED", value)

    assert health_runtime.is_health_enabled() is _expected("INTEGRATION_HEALTH_SERVER_ENABLED", expected)


# --- CONFIG_SUMMARY（runtime/config_summary.py 與 pipeline/pipeline.py 共用） ---

@pytest.mark.parametrize(("value", "expected"), ROWS + [(None, None)])
def test_config_summary_switch(monkeypatch, value: str | None, expected: bool | None) -> None:
    if value is None:
        monkeypatch.delenv("CONFIG_SUMMARY", raising=False)
    else:
        monkeypatch.setenv("CONFIG_SUMMARY", value)

    assert should_print_config_summary() is _expected("CONFIG_SUMMARY", expected)


class _QuietPipeline(BaseTask):
    name = "quiet"

    def __init__(self, context=None) -> None:  # noqa: ANN001
        self.context = context

    @classmethod
    def health_nodes(cls, config):  # noqa: ANN001
        return [HealthNodeSpec("quiet_node", "quiet")]

    def run(self, context) -> TaskResult:  # noqa: ANN001
        return TaskResult(status="ok")


def _schedule(tmp_path, enabled_env: str | None = None) -> str:
    pipeline = {"class": f"{__name__}:_QuietPipeline"}
    if enabled_env:
        pipeline["enabled_env"] = enabled_env
    path = tmp_path / "schedule.json"
    path.write_text(json.dumps({"pipelines": {"quiet": pipeline}, "phases": {"working": "quiet"}}))
    return str(path)


class _Config:
    def __init__(self, schedule_path: str) -> None:
        self.pipeline_schedule_path = schedule_path


def _init_pipelines(tmp_path, caplog, enabled_env: str | None = None):
    context = TaskContext(logger=logging.getLogger("env-bool-test"), config=_Config(_schedule(tmp_path, enabled_env)),
                          monitor=None)
    with caplog.at_level(logging.INFO, logger="env-bool-test"):
        InitPipelineTask().run(context)
    return context


@pytest.mark.parametrize(("value", "printed"), [("on", True), ("1", True), ("enable", False), ("", False)])
def test_pipeline_registry_summary_follows_config_summary(monkeypatch, tmp_path, caplog, value: str,
                                                          printed: bool) -> None:
    monkeypatch.setenv("CONFIG_SUMMARY", value)

    _init_pipelines(tmp_path, caplog)

    assert ("pipeline registry summary" in caplog.text) is printed


# --- 排程的 enabled_env（pipeline/pipeline.py 與 runtime/health_topology.py 共用） ---

@pytest.mark.parametrize(("value", "enabled"), [
    (None, True), ("", True), ("enable", True), ("1", True), ("On", True),
    ("0", False), ("off", False), (" NO ", False),
])
def test_pipeline_spec_enabled_env(value: str | None, enabled: bool) -> None:
    spec = PipelineSpec(name="a", class_path="x:Y", kwargs={}, enabled_env="PIPELINE_A_ENABLED")
    environ = {} if value is None else {"PIPELINE_A_ENABLED": value}

    assert spec.is_enabled(environ) is enabled


def test_pipeline_spec_without_enabled_env_is_enabled() -> None:
    assert PipelineSpec(name="a", class_path="x:Y", kwargs={}).is_enabled({"X": "0"}) is True


@pytest.mark.parametrize(("value", "registered"), [("off", False), ("enable", True), ("", True)])
def test_pipeline_registry_skips_disabled_pipelines(monkeypatch, tmp_path, caplog, value: str,
                                                    registered: bool) -> None:
    monkeypatch.setenv("PIPELINE_QUIET_ENABLED", value)
    monkeypatch.delenv("CONFIG_SUMMARY", raising=False)

    if registered:
        context = _init_pipelines(tmp_path, caplog, "PIPELINE_QUIET_ENABLED")
        assert list(context.get_resource("pipeline_registry")) == ["working"]
    else:
        with pytest.raises(Exception, match="quiet"):
            _init_pipelines(tmp_path, caplog, "PIPELINE_QUIET_ENABLED")


@pytest.mark.parametrize(("value", "collected"), [("off", False), ("enable", True), (" YES", True)])
def test_health_topology_skips_disabled_pipelines(monkeypatch, tmp_path, value: str, collected: bool) -> None:
    monkeypatch.setenv("PIPELINE_QUIET_ENABLED", value)
    config = _Config(_schedule(tmp_path, "PIPELINE_QUIET_ENABLED"))
    config.loop_interval_seconds = 5.0

    topology = collect_topology(config)

    assert ("quiet_node" in topology.nodes) is collected
