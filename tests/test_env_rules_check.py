"""check_env 的規則：每條規則各有會警告與不會警告的案例，以及訊息不印 str／secret 的值。"""
from __future__ import annotations

import json

import pytest

from integration.env_rules import BLANK, INVALID, VALID, check_env, classify_bool, parse_bool

# 不會有任何警告的最小 env：MC-MOT 預設開啟，需要兩個設定檔路徑。
BASE = {
    "MCMOT_TRACKING_CONFIG_PATH": "configs/tracking.yaml",
    "MCMOT_CAMERA_CONFIG_PATH": "configs/camera.yaml",
}
SECRET = "hunter2-Secret"


def _issues(**extra: str) -> list[tuple[str, str]]:
    return [(i.key, i.rule) for i in check_env({**BASE, **extra})]


def _messages(env: dict[str, str]) -> list[str]:
    return [str(i) for i in check_env(env)]


def test_base_env_has_no_issues() -> None:
    assert check_env(BASE) == []


# --- 型別 ---

@pytest.mark.parametrize(("key", "value"), [
    ("LOOP_INTERVAL_SECONDS", "fast"),
    ("PHASE_HEARTBEAT_SECONDS", "1.5"),
    ("MQTT_PORT", "abc"),
    ("MQTT_PORT", "0"),
    ("EDGE_EVENT_PORT", "70000"),
    ("INTEGRATION_HEALTH_SERVER_PORT", "http"),
    ("MQTT_AUTH_ENABLED", "enable"),
    ("CONFIG_SUMMARY", "ture"),
    ("EDGE_EVENT_BACKEND", "kafka"),
    ("PHASE_PUBLISH_BACKEND", "redis"),
    ("EDGE_EVENT_STALE_MODE", "drop"),
    ("LOG_LEVEL", "VERBOSE"),
    ("MQTT_QOS", "3"),
    ("INTEGRATION_HEALTH_STATUS_PORT", "port"),
])
def test_type_errors_warn_and_show_value(key: str, value: str) -> None:
    issues = [i for i in check_env({**BASE, key: value}) if i.rule == "type"]

    assert [i.key for i in issues] == [key]
    assert repr(value) in issues[0].message


@pytest.mark.parametrize(("key", "value"), [
    ("LOOP_INTERVAL_SECONDS", "0.5"),
    ("PHASE_HEARTBEAT_SECONDS", " 60"),
    ("MQTT_PORT", "1883"),
    ("INTEGRATION_HEALTH_STATUS_PORT", "0"),  # 程式接受 0
    ("INTEGRATION_HEALTH_STATUS_PORT", ""),  # 空白是合法的「不啟動」
    ("MQTT_RETAIN", " OFF "),
    ("CONFIG_SUMMARY", "on"),
    ("EDGE_EVENT_BACKEND", " MQTT "),
    ("PHASE_PUBLISH_BACKEND", ""),
    ("EDGE_EVENT_STALE_MODE", "Unknown"),
    ("LOG_LEVEL", "debug"),
    ("LOG_LEVEL", "success"),
    ("MQTT_QOS", " 0"),
    ("UNRELATED_SETTING", "x"),  # 不在前綴內：不檢查
])
def test_valid_or_blank_values_do_not_warn(key: str, value: str) -> None:
    assert check_env({**BASE, key: value}) == []


def test_log_level_with_surrounding_spaces_warns_like_the_program() -> None:
    # 程式以 value.upper() 比對 loguru 的等級，不去空白。
    assert _issues(LOG_LEVEL=" DEBUG") == [("LOG_LEVEL", "type")]


# --- 條件必填 ---

@pytest.mark.parametrize(("extra", "missing"), [
    ({"MCMOT_TRACKING_CONFIG_PATH": ""}, "MCMOT_TRACKING_CONFIG_PATH"),
    ({"MCMOT_CAMERA_CONFIG_PATH": " "}, "MCMOT_CAMERA_CONFIG_PATH"),
    ({"GLOBAL_MAP_VIS_ENABLED": "1"}, "GLOBAL_MAP_VIS_CONFIG_PATH"),
    ({"MQTT_AUTH_ENABLED": "yes", "MQTT_PASSWORD": "p"}, "MQTT_USERNAME"),
    ({"MQTT_AUTH_ENABLED": "yes", "MQTT_USERNAME": "u"}, "MQTT_PASSWORD"),
    ({"PHASE_PUBLISH_BACKEND": "http"}, "PHASE_HTTP_BASE_URL"),
    ({"EDGE_EVENT_BACKEND": "http"}, "PHASE_HTTP_BASE_URL"),  # phase 廣播跟隨 edge 的 backend
    ({"PHASE_BROADCAST_ENABLED": "0", "MATCHING_BROADCAST_ENABLED": "1",
      "MATCHING_BROADCAST_BACKEND": "http"}, "PHASE_HTTP_BASE_URL"),
])
def test_conditionally_required_keys_warn(extra: dict[str, str], missing: str) -> None:
    assert (missing, "required") in _issues(**extra)


@pytest.mark.parametrize("extra", [
    {"MCMOT_ENABLED": "0", "MCMOT_TRACKING_CONFIG_PATH": "", "MCMOT_CAMERA_CONFIG_PATH": ""},
    {"GLOBAL_MAP_VIS_ENABLED": "off"},
    {"MQTT_AUTH_ENABLED": "0"},
    {"MQTT_AUTH_ENABLED": "enable"},  # 無法辨識：用預設值（關閉），只有 type 警告
    {"EDGE_EVENT_BACKEND": "http", "PHASE_BROADCAST_ENABLED": "0"},
    {"EDGE_EVENT_BACKEND": "http", "PHASE_PUBLISH_BACKEND": "mqtt"},
    {"EDGE_EVENT_BACKEND": "http", "PHASE_HTTP_BASE_URL": "http://phase.invalid"},
    {"MATCHING_BROADCAST_BACKEND": "http"},  # matching 廣播預設關閉
])
def test_required_rules_follow_switches_and_backends(extra: dict[str, str]) -> None:
    assert [rule for _, rule in _issues(**extra) if rule == "required"] == []


def test_phase_http_base_url_lists_every_reason() -> None:
    env = {**BASE, "EDGE_EVENT_BACKEND": "http", "MATCHING_BROADCAST_ENABLED": "1"}
    message = next(i.message for i in check_env(env) if i.key == "PHASE_HTTP_BASE_URL")

    assert message == ("未設定或空白（PHASE_BROADCAST_ENABLED 開啟且 phase 廣播走 http 時，"
                       "或 MATCHING_BROADCAST_ENABLED 開啟且 matching 廣播走 http 時需要）")


def test_mcmot_paths_are_required_by_default() -> None:
    issues = check_env({})

    assert [(i.key, i.rule) for i in issues] == [("MCMOT_TRACKING_CONFIG_PATH", "required"),
                                                 ("MCMOT_CAMERA_CONFIG_PATH", "required")]
    assert issues[0].message == "未設定或空白（MCMOT_ENABLED 開啟時需要）"


# --- 佔位字串 ---

def test_placeholder_warns_and_shows_only_the_placeholder() -> None:
    env = {**BASE, "PHASE_HTTP_BASE_URL": f"http://admin:{SECRET}@<PHASE_HOST>/", "MQTT_PORT": "<PORT>"}
    messages = _messages(env)

    assert [(i.key, i.rule) for i in check_env(env)] == [("MQTT_PORT", "placeholder"),
                                                         ("PHASE_HTTP_BASE_URL", "placeholder")]
    assert "<PHASE_HOST>" in messages[1] and SECRET not in "".join(messages) and "admin" not in "".join(messages)


def test_angle_brackets_that_are_not_placeholders_do_not_warn() -> None:
    assert check_env({**BASE, "MQTT_PASSWORD": "a<b>c<Lower>"}) == []


# --- 未知鍵 ---

def test_unknown_key_in_prefix_warns_with_closest_name_and_no_value() -> None:
    issues = check_env({**BASE, "MQTT_PASWORD": SECRET})

    assert [(i.key, i.rule) for i in issues] == [("MQTT_PASWORD", "unknown")]
    assert "MQTT_PASSWORD" in issues[0].message and SECRET not in str(issues[0])


@pytest.mark.parametrize(("key", "closest"), [
    ("MCMOT_ENABLE", "MCMOT_ENABLED"),
    ("MQTT_HOTS", "MQTT_HOST"),
    ("PHASE_TOPC", "PHASE_TOPIC"),
    ("LOOP_INTERVAL_SECOND", "LOOP_INTERVAL_SECONDS"),
    ("INTEGRATION_HEALTH_ENABLE", "INTEGRATION_HEALTH_ENABLED"),
])
def test_small_typos_get_the_closest_name(key: str, closest: str) -> None:
    issues = check_env({**BASE, key: "1"})

    assert [i.rule for i in issues] == ["unknown"]
    assert issues[0].message.endswith(f"最相近的是 {closest}")


@pytest.mark.parametrize("key", ["MQTT_ZZZZZZZZZZZZZZ", "PIPELINE_FOO", "RULES_X"])
def test_unrelated_unknown_key_has_no_hint(key: str) -> None:
    issues = check_env({**BASE, key: "1"})

    assert [i.rule for i in issues] == ["unknown"] and "最相近" not in issues[0].message


def test_hint_never_suggests_removed_or_legacy_keys() -> None:
    # 和舊名 PHASE_MQTT_TOPIC 一樣相近，但只建議現行的鍵。
    message = check_env({**BASE, "PHASE_MQTT_TOPICS": "x"})[0].message

    assert "PHASE_MQTT_TOPIC" not in message


@pytest.mark.parametrize("key", ["PATH", "HOME", "EDGE_CAMERA_ID", "PYTHONPATH", "UV_PYTHON", "LANG"])
def test_keys_outside_prefixes_are_not_checked(key: str) -> None:
    assert check_env({**BASE, key: "anything"}) == []


@pytest.mark.parametrize(("key", "value"), [
    ("MQTT_SERVICE_HOST", "192.0.2.1"),
    ("MQTT_SERVICE_PORT", "1883"),
    ("MQTT_SERVICE_PORT_MQTT", "1883"),
    ("MQTT_PORT_1883_TCP", "tcp://192.0.2.1:1883"),
    ("MQTT_PORT_1883_TCP_PROTO", "tcp"),
    ("MQTT_PORT_1883_TCP_PORT", "1883"),
    ("MQTT_PORT_1883_TCP_ADDR", "192.0.2.1"),
    ("INTEGRATION_SERVICE_HOST", "192.0.2.2"),
    ("INTEGRATION_PORT", "tcp://192.0.2.2:9000"),
    ("PHASE_PORT_9_SCTP", "sctp://192.0.2.3:9"),
])
def test_k8s_link_variables_do_not_warn(key: str, value: str) -> None:
    assert check_env({**BASE, key: value}) == []


def test_listed_port_key_with_k8s_link_value_is_still_type_checked() -> None:
    # Service 名稱為 mqtt 時 k8s 會設定 MQTT_PORT=tcp://...，程式讀 MQTT_PORT 會失敗。
    assert _issues(MQTT_PORT="tcp://192.0.2.1:1883") == [("MQTT_PORT", "type")]


def test_prefix_port_with_plain_value_is_unknown() -> None:
    assert _issues(INTEGRATION_PORT="8081") == [("INTEGRATION_PORT", "unknown")]


# --- 排程檔的 enabled_env ---

def _schedule(tmp_path, enabled_env: str) -> str:
    path = tmp_path / "schedule.json"
    path.write_text(json.dumps({
        "pipelines": {"a": {"class": "x:Y", "enabled_env": enabled_env}, "b": {"class": "x:Z"}},
        "phases": {"working": "a"},
    }))
    return str(path)


def test_schedule_enabled_env_is_a_known_bool_key(tmp_path) -> None:
    env = {**BASE, "PIPELINE_SCHEDULE_PATH": _schedule(tmp_path, "PIPELINE_A_ENABLED"),
           "PIPELINE_A_ENABLED": "0"}

    assert check_env(env) == []
    assert _issues(PIPELINE_SCHEDULE_PATH=env["PIPELINE_SCHEDULE_PATH"], PIPELINE_A_ENABLED="nope") == [
        ("PIPELINE_A_ENABLED", "type")]


def test_relative_schedule_path_uses_config_root(tmp_path) -> None:
    _schedule(tmp_path, "PIPELINE_A_ENABLED")
    env = {**BASE, "CONFIG_ROOT": str(tmp_path), "PIPELINE_SCHEDULE_PATH": "schedule.json",
           "PIPELINE_A_ENABLED": "1"}

    assert check_env(env) == []


@pytest.mark.parametrize("content", ["{not json", "[]", '{"pipelines": []}'])
def test_unreadable_schedule_is_ignored(tmp_path, content: str) -> None:
    path = tmp_path / "schedule.json"
    path.write_text(content)

    assert _issues(PIPELINE_SCHEDULE_PATH=str(path), PIPELINE_A_ENABLED="0") == [
        ("PIPELINE_A_ENABLED", "unknown")]


def test_missing_schedule_is_ignored(tmp_path) -> None:
    assert check_env({**BASE, "PIPELINE_SCHEDULE_PATH": str(tmp_path / "missing.json")}) == []


# --- 舊名 ---

def test_legacy_name_warns() -> None:
    issues = check_env({**BASE, "PHASE_MQTT_TOPIC": "x/phase"})

    assert [(i.key, i.rule) for i in issues] == [("PHASE_MQTT_TOPIC", "legacy")]
    assert "PHASE_TOPIC" in issues[0].message and "目前以 PHASE_MQTT_TOPIC 為準" in issues[0].message


def test_legacy_name_says_which_one_wins() -> None:
    issues = check_env({**BASE, "MATCHING_BROADCAST_RECORDING_PATH": "a.jsonl",
                        "MATCHING_BROADCAST_RECORD_PATH": "b.jsonl",
                        "MATCHING_BROADCAST_OBSERVATION_PATH": "c.jsonl",
                        "EDGE_EVENTS_MQTT_TOPIC": "x/events"})
    by_key = {i.key: i.message for i in issues}

    assert "以 MATCHING_BROADCAST_RECORDING_PATH 為準" in by_key["MATCHING_BROADCAST_RECORD_PATH"]
    assert "以 MATCHING_BROADCAST_RECORDING_PATH 為準" in by_key["MATCHING_BROADCAST_OBSERVATION_PATH"]
    assert "目前以 EDGE_EVENTS_MQTT_TOPIC 為準" in by_key["EDGE_EVENTS_MQTT_TOPIC"]


def test_older_aliases_follow_the_reading_order() -> None:
    issues = check_env({**BASE, "MATCHING_BROADCAST_RECORD_PATH": "b.jsonl",
                        "MATCHING_BROADCAST_OBSERVATION_PATH": "c.jsonl"})
    by_key = {i.key: i.message for i in issues}

    assert "目前以 MATCHING_BROADCAST_RECORD_PATH 為準" in by_key["MATCHING_BROADCAST_RECORD_PATH"]
    assert "以 MATCHING_BROADCAST_RECORD_PATH 為準" in by_key["MATCHING_BROADCAST_OBSERVATION_PATH"]


def test_new_name_alone_does_not_warn() -> None:
    assert check_env({**BASE, "EDGE_EVENTS_TOPIC": "edge/events", "INGESTION_ENGINE_CLASS": "a:B"}) == []


# --- 已移除 ---

@pytest.mark.parametrize("key", ["MCMOT_CONFIG_PATH", "GLOBAL_MAP_VIS_MODE", "MQTT_HEARTBEAT_SECONDS",
                                 "TRACKING_ENGINE_CLASS"])
def test_removed_keys_warn(key: str) -> None:
    issues = check_env({**BASE, key: "1"})

    assert [(i.key, i.rule) for i in issues] == [(key, "removed")]
    assert "程式不再讀取" in issues[0].message


# --- 不洩漏 ---

@pytest.mark.parametrize("key", ["MQTT_PASSWORD", "MQTT_USERNAME", "PHASE_HTTP_BASE_URL", "MQTT_HOST"])
def test_str_and_secret_values_are_never_printed(key: str) -> None:
    env = {**BASE, key: f"<TOKEN>{SECRET}", f"{key}S": SECRET, "MQTT_AUTH_ENABLED": "1"}
    text = "\n".join(_messages(env))

    assert "<TOKEN>" in text and f"{key}S" in text
    assert SECRET not in text


# --- 布林的解析 ---

@pytest.mark.parametrize(("value", "state", "parsed"), [
    (None, BLANK, None), ("", BLANK, None), ("  ", BLANK, None),
    ("1", VALID, True), (" TRUE ", VALID, True), ("yes", VALID, True), ("On", VALID, True),
    ("0", VALID, False), ("false", VALID, False), (" no", VALID, False), ("OFF", VALID, False),
    ("ture", INVALID, None), ("enable", INVALID, None), ("flase", INVALID, None), ("2", INVALID, None),
])
def test_classify_bool(value: str | None, state: str, parsed: bool | None) -> None:
    assert classify_bool(value) == (state, parsed)


@pytest.mark.parametrize("default", [True, False])
def test_parse_bool_uses_default_for_blank_and_unrecognized(default: bool) -> None:
    values = (None, "", " ", "enable", "flase", "1", "off", " Yes ", "ON")

    assert [parse_bool(v, default) for v in values] == [default] * 5 + [True, False, True, True]


def test_invalid_level_message_names_the_default_of_that_key() -> None:
    messages = {i.key: i.message for i in check_env({"LOG_LEVEL": "x", "MCMOT_LOG_LEVEL": "x"})}

    assert "程式會改用 INFO" in messages["LOG_LEVEL"]
    assert "程式會改用 WARNING" in messages["MCMOT_LOG_LEVEL"]
