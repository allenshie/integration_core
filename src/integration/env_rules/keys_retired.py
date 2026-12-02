"""舊名（G）與已移除（H）的鍵。

G：程式以 `新名稱 or 舊名 or ...` 依序讀取，同一組的舊名依讀取順序排列（新名稱永遠最優先）。
H：程式已不再讀取。
"""
from __future__ import annotations

from integration.env_rules._entry import entry


def _legacy(name: str, replaced_by: str) -> dict:
    return entry(name, "str", "G", replaced_by=replaced_by)


def _removed(name: str) -> dict:
    return entry(name, "str", "H")


SPECS = (
    # G 舊名
    _legacy("EDGE_EVENTS_MQTT_TOPIC", "EDGE_EVENTS_TOPIC"),
    _legacy("INGESTION_HANDLER_CLASS", "INGESTION_ENGINE_CLASS"),
    _legacy("MATCHING_BROADCAST_CHANNEL", "MATCHING_BROADCAST_TOPIC"),
    _legacy("MATCHING_BROADCAST_RECORD_PATH", "MATCHING_BROADCAST_RECORDING_PATH"),
    _legacy("MATCHING_BROADCAST_OBSERVATION_PATH", "MATCHING_BROADCAST_RECORDING_PATH"),
    _legacy("PHASE_MQTT_TOPIC", "PHASE_TOPIC"),
    # H 已移除：視覺化參數改由 GLOBAL_MAP_VIS_CONFIG_PATH 指向的 YAML 設定
    *(_removed(f"GLOBAL_MAP_VIS_{suffix}") for suffix in (
        "CAMERAS", "CLASS_COLORS", "GLOBAL_COLOR", "GLOBAL_RADIUS_RATIO", "LABEL_SCALE", "LABEL_THICKNESS",
        "LOCAL_RADIUS_RATIO", "MODE", "OUTPUT", "RADIUS", "SHOW_CLASS", "SHOW_ID", "SHOW_LEGEND", "WINDOW",
    )),
    _removed("MCMOT_CONFIG_PATH"),  # 改用 MCMOT_TRACKING_CONFIG_PATH 與 MCMOT_CAMERA_CONFIG_PATH
    _removed("MQTT_HEARTBEAT_SECONDS"),  # 改用 PHASE_HEARTBEAT_SECONDS
    _removed("TRACKING_ENGINE_CLASS"),  # MC-MOT 的執行實體固定為 MCMOTEngine
    # 健康狀態改由 smart_health 回報，舊的 monitoring client 不再帶 endpoint
    _removed("MONITOR_ENDPOINT"),
    _removed("INTEGRATION_MONITOR_SERVICE_NAME"),
    _removed("MONITOR_SERVICE_NAME"),
    _removed("MQTT_ENABLED"),  # 讀取了但沒有任何程式使用；是否用 MQTT 由各 backend 決定
)
