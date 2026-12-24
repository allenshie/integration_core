"""環境變數鍵清單（integration.env_rules.keys）和程式、範本一致。"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from integration.env_rules import KEYS, PREFIXES, KeySpec, all_keys, all_prefixes, parse_bool, register
from integration.env_rules import keys as keys_module
from integration.env_rules import register_prefixes

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
ENV_RULES = SRC / "integration" / "env_rules"
KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
# 讀環境變數的函式：第一個參數是鍵名（_text、_number 是第二個）。
READERS = {"getenv", "get", "_env_bool", "_env_path"}
ENV_ARG_READERS = {"_text", "_number"}
# 列在清單裡、但 integration_core 不讀的鍵：由依賴的套件讀取。
READ_BY_OTHER_PACKAGES = {
    "MCMOT_MATCHING_DIAGNOSTICS": "MCMOT",
    "MCMOT_MATCHING_DIAGNOSTICS_CAMERAS": "MCMOT",
    "MCMOT_MATCHING_REPORT_DIAGNOSTICS": "MCMOT",
    "MCMOT_MATCHING_SUMMARY": "MCMOT",
}


def _src_files() -> list[Path]:
    return [p for p in SRC.rglob("*.py") if ENV_RULES not in p.parents] + [ROOT / "main.py"]


def _call_name(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _string(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and KEY_RE.match(node.value):
        return node.value
    return None


def _read_keys(paths) -> set[str]:
    """靜態掃描：getenv、environ.get、env.get、_env_*、_text、_number 讀取的鍵名常數，以及 os.environ[...]。"""
    found: set[str] = set()
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            key = None
            if isinstance(node, ast.Call) and node.args:
                name = _call_name(node)
                if name in READERS:
                    key = _string(node.args[0])
                elif name in ENV_ARG_READERS and len(node.args) > 1:
                    key = _string(node.args[1])
            elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) \
                    and node.value.attr == "environ":
                key = _string(node.slice)
            if key:
                found.add(key)
    return found


def _env_example_keys(path: Path) -> set[str]:
    keys = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s*#?\s*([A-Z][A-Z0-9_]*)=", line)
        if match:
            keys.add(match.group(1))
    return keys


def test_every_key_read_by_src_is_listed() -> None:
    missing = sorted(k for k in _read_keys(_src_files()) if k not in KEYS)

    assert missing == []


def test_listed_keys_are_read_by_src_and_removed_keys_are_not() -> None:
    read = _read_keys(_src_files())
    unread = sorted(n for n, s in KEYS.items()
                    if s.category != "H" and n not in READ_BY_OTHER_PACKAGES and n not in read)
    removed_but_read = sorted(n for n, s in KEYS.items() if s.category == "H" and n in read)

    assert unread == []
    assert removed_but_read == []


def test_keys_read_by_other_packages_are_listed() -> None:
    assert set(READ_BY_OTHER_PACKAGES) <= set(KEYS)


def test_env_example_keys_are_listed() -> None:
    missing = sorted(_env_example_keys(ROOT / ".env.example") - set(KEYS))

    assert missing == []


def test_key_counts_per_category() -> None:
    counts: dict[str, int] = {}
    for spec in KEYS.values():
        counts[spec.category] = counts.get(spec.category, 0) + 1

    assert counts == {"A": 2, "B": 2, "C": 24, "D": 17, "E": 7, "F": 34, "G": 6, "H": 21}
    assert len(KEYS) == 113


def test_legacy_names_point_to_current_keys() -> None:
    for spec in KEYS.values():
        if spec.replaced_by:
            assert spec.replaced_by in KEYS and KEYS[spec.replaced_by].category not in {"G", "H"}


# 只剩已移除鍵的前綴：保留，讓同前綴的其他舊鍵仍被當成未知鍵提醒。
PREFIXES_OF_REMOVED_KEYS = {"MONITOR_"}


def test_every_prefix_has_a_current_key_and_is_not_too_broad() -> None:
    for prefix in PREFIXES:
        assert prefix.endswith("_") and prefix != "EDGE_"
        if prefix in PREFIXES_OF_REMOVED_KEYS:
            assert any(n.startswith(prefix) and s.category == "H" for n, s in KEYS.items()), prefix
            assert not any(n.startswith(prefix) and s.category != "H" for n, s in KEYS.items()), prefix
            continue
        assert any(n.startswith(prefix) and s.category not in {"G", "H"} for n, s in KEYS.items()), prefix


def test_register_adds_keys_and_rejects_conflicts(monkeypatch) -> None:
    monkeypatch.setattr(keys_module, "_REGISTERED", {})
    spec = KeySpec("APP_ONLY_SETTING", "str", "D")

    register(spec)
    register(spec)  # 同內容重複註冊沒有作用

    assert all_keys()["APP_ONLY_SETTING"] is spec
    with pytest.raises(ValueError, match="APP_ONLY_SETTING"):
        register(KeySpec("APP_ONLY_SETTING", "int", "D"))
    with pytest.raises(ValueError, match="MQTT_HOST"):
        register(KeySpec("MQTT_HOST", "str", "D"))
    assert "APP_ONLY_SETTING" not in KEYS


def test_register_prefixes_adds_prefixes_and_rejects_invalid(monkeypatch) -> None:
    monkeypatch.setattr(keys_module, "_REGISTERED_PREFIXES", [])

    register_prefixes("APP_ONLY_")
    register_prefixes("APP_ONLY_", "MQTT_")  # 同名重複註冊沒有作用

    assert all_prefixes().count("APP_ONLY_") == 1 and all_prefixes().count("MQTT_") == 1
    for bad in ("APP_ONLY", "app_", "", "EDGE_"):
        with pytest.raises(ValueError):
            register_prefixes(bad)
    assert "APP_ONLY_" not in PREFIXES


def test_keyspec_rejects_inconsistent_fields() -> None:
    with pytest.raises(ValueError):
        KeySpec("X_SETTING", "enum", "F")
    with pytest.raises(ValueError):
        KeySpec("X_SETTING", "str", "G")
    with pytest.raises(ValueError):
        KeySpec("X_SETTING", "text", "F")
    with pytest.raises(ValueError):
        KeySpec("X_SETTING", "str", "Z")


def test_import_does_not_load_other_integration_modules_or_dependencies() -> None:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import integration.env_rules as r; "
        "r.check_env({}); "
        "print(','.join(m for m in sys.modules if m.startswith(('integration.', 'loguru', 'smart_', 'mcmot', "
        "'dotenv', 'yaml')) and not m.startswith('integration.env_rules')))"
    )
    result = subprocess.run([sys.executable, "-I", "-c", code, str(SRC)], capture_output=True, text=True, check=True)

    assert result.stdout.strip() == ""


# --- 預設值：清單和程式一致 ---

def _typed(spec: KeySpec, value):
    if spec.type == "bool":
        return parse_bool(value, False)
    if spec.type in {"int", "port"} or spec.match == "int":
        return int(value)
    if spec.type == "float":
        return float(value)
    return value


def _literal_defaults(paths) -> dict[str, set]:
    """os.getenv("K", "v")、os.environ.get("K", "v")、_env_bool("K", True) 寫在程式裡的預設值。"""
    found: dict[str, set] = {}
    for path in paths:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and _call_name(node) in {"getenv", "get", "_env_bool"}):
                continue
            if len(node.args) != 2 or not isinstance(node.args[1], ast.Constant):
                continue
            key = _string(node.args[0])
            if key in KEYS:
                found.setdefault(key, set()).add(node.args[1].value)
    return found


def test_literal_defaults_in_src_match_the_list() -> None:
    mismatched = {}
    for key, values in _literal_defaults(_src_files()).items():
        spec = KEYS[key]
        expected = _typed(spec, spec.default) if spec.default is not None else None
        actual = {v if isinstance(v, bool) else _typed(spec, v) for v in values}
        if actual != {expected}:
            mismatched[key] = (sorted(map(str, values)), spec.default)

    assert mismatched == {}


LOADED_DEFAULTS = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from integration.config.settings import load_config
from integration.runtime.health_settings import HealthSettings
from mcmot.core.mcmot.telemetry.settings import DiagnosticsSettings

c = load_config()
h = HealthSettings.from_env({})
d = DiagnosticsSettings.from_env({})
values = {
    "APP_TIMEZONE": str(c.timezone),
    "LOG_LEVEL": c.log_level,
    "MCMOT_LOG_LEVEL": c.mcmot_log_level,
    "LOOP_INTERVAL_SECONDS": c.loop_interval_seconds,
    "PIPELINE_SUMMARY_INTERVAL_SECONDS": c.pipeline_summary_interval_seconds,
    "NON_WORKING_IDLE_SECONDS": c.non_working_idle_seconds,
    "RETRY_BACKOFF_SECONDS": c.retry_backoff_seconds,
    "MCMOT_ENABLED": c.mcmot_enabled,
    "GLOBAL_MAP_VIS_ENABLED": c.global_map_visualization_enabled,
    "FORMAT_TASK_ENABLED": c.format_task.enabled,
    "MQTT_HOST": c.mqtt.host,
    "MQTT_PORT": c.mqtt.port,
    "MQTT_QOS": c.mqtt.qos,
    "MQTT_RETAIN": c.mqtt.retain,
    "MQTT_AUTH_ENABLED": c.mqtt.auth_enabled,
    "PHASE_HEARTBEAT_SECONDS": c.phase_messaging.heartbeat_seconds,
    "EDGE_EVENT_BACKEND": c.edge_events.backend,
    "EDGE_EVENTS_TOPIC": c.edge_events.channel,
    "EDGE_EVENT_HOST": c.edge_events.host,
    "EDGE_EVENT_PORT": c.edge_events.port,
    "EDGE_EVENT_MAX_AGE": c.edge_events.max_age_seconds,
    "EDGE_EVENT_DEDUP_TTL_SECONDS": c.edge_events.dedup_ttl_seconds,
    "EDGE_EVENT_DEDUP_MAX_ENTRIES": c.edge_events.dedup_max_entries,
    "TRAJECTORY_RETENTION_SECONDS": c.trajectory_store.retention_seconds,
    "TRAJECTORY_MAX_POINTS": c.trajectory_store.max_points,
    "TRAJECTORY_IDLE_AFTER_SECONDS": c.trajectory_store.idle_after_seconds,
    "TRAJECTORY_GRACE_AFTER_SECONDS": c.trajectory_store.grace_after_seconds,
    "TRAJECTORY_EXPIRE_AFTER_SECONDS": c.trajectory_store.expire_after_seconds,
    "TRAJECTORY_REMOVE_AFTER_SECONDS": c.trajectory_store.remove_after_seconds,
    "TRAJECTORY_MAX_REMOVED_RECORDS": c.trajectory_store.max_removed_records,
    "TRAJECTORY_INCLUDE_BOXES": c.trajectory_store.include_boxes,
    "PHASE_BROADCAST_ENABLED": c.phase_messaging.enabled,
    "PHASE_TOPIC": c.phase_messaging.channel,
    "PHASE_HTTP_BASE_URL": c.phase_http.base_url,
    "PHASE_HTTP_TIMEOUT_SECONDS": c.phase_http.timeout_seconds,
    "MATCHING_BROADCAST_ENABLED": c.matching_broadcast.enabled,
    "MATCHING_BROADCAST_TOPIC": c.matching_broadcast.channel,
    "MATCHING_BROADCAST_RECORDING_ENABLED": c.matching_broadcast.recording.enabled,
    "MATCHING_BROADCAST_RECORDING_PATH": c.matching_broadcast.recording.path,
    "INTEGRATION_HEALTH_ENABLED": h.enabled,
    "INTEGRATION_HEALTH_EXIT_ON_FAILURE": h.exit_on_failure,
    "INTEGRATION_HEALTH_STATUS_HOST": h.status_host,
    "INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS": h.loop_timeout_s,
    "INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS": h.report_interval_s,
    "INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS": h.summary_interval_s,
    "INTEGRATION_HEALTH_SERVICE": h.service,
    "MCMOT_MATCHING_DIAGNOSTICS": d.matching_enabled,
    "MCMOT_MATCHING_SUMMARY": d.summary_enabled,
    "MCMOT_MATCHING_REPORT_DIAGNOSTICS": d.report_flow_enabled,
}
print(json.dumps(values))
"""
# 程式推算或不使用預設值：清單的 default 為 None。
DERIVED = {"MCMOT_TRACKING_CONFIG_PATH": "t.yaml", "MCMOT_CAMERA_CONFIG_PATH": "c.yaml"}


def _loaded_defaults() -> dict:
    # settings.py 的 dataclass 預設值在 import 時讀取，所以在乾淨的環境變數下另開程序載入。
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **DERIVED}
    result = subprocess.run([sys.executable, "-I", "-c", LOADED_DEFAULTS, str(SRC)], env=env,
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_defaults_match_loaded_config_and_health_settings() -> None:
    actual = _loaded_defaults()
    expected = {name: _typed(KEYS[name], KEYS[name].default) for name in actual}

    assert actual == expected


def test_loaded_defaults_cover_every_defaulted_key_of_settings() -> None:
    read = _read_keys([SRC / "integration" / "config" / "settings.py",
                       SRC / "integration" / "runtime" / "health_settings.py"])
    defaulted = {n for n, s in KEYS.items() if n in read and s.default is not None and s.category not in {"G", "H"}}
    covered = set(_loaded_defaults())

    assert defaulted - covered == set()
    assert {n for n in READ_BY_OTHER_PACKAGES if KEYS[n].default is not None} <= covered
