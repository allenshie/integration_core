"""edge 事件接收、phase 與 matching 廣播、MQTT 連線的鍵。"""
from __future__ import annotations

from integration.env_rules._entry import BACKENDS, entry

SPECS = (
    # A 每台主機
    entry("MQTT_CLIENT_ID", "str", "A"),
    # B 機密
    entry("MQTT_PASSWORD", "secret", "B"),
    entry("MQTT_USERNAME", "secret", "B"),
    # C 場域
    entry("EDGE_EVENT_BACKEND", "enum", "C", "http", choices=BACKENDS),
    entry("EDGE_EVENT_HOST", "str", "C", "0.0.0.0"),
    entry("EDGE_EVENT_PORT", "port", "C", "9000"),
    entry("EDGE_EVENTS_TOPIC", "str", "C", "edge/events"),
    entry("MATCHING_BROADCAST_BACKEND", "enum", "C", choices=BACKENDS),  # 未設定時跟隨 phase 廣播
    entry("MATCHING_BROADCAST_ENABLED", "bool", "C", "0"),
    entry("MATCHING_BROADCAST_TOPIC", "str", "C", "integration/matching"),
    entry("MQTT_AUTH_ENABLED", "bool", "C", "0"),
    entry("MQTT_ENABLED", "bool", "C", "0"),
    entry("MQTT_HOST", "str", "C", "localhost"),
    entry("MQTT_PORT", "port", "C", "1883"),
    entry("MQTT_QOS", "enum", "C", "1", choices=("0", "1", "2"), match="int"),
    entry("MQTT_RETAIN", "bool", "C", "1"),
    entry("PHASE_BROADCAST_ENABLED", "bool", "C", "1"),
    entry("PHASE_HTTP_BASE_URL", "str", "C", ""),
    entry("PHASE_PUBLISH_BACKEND", "enum", "C", choices=BACKENDS),  # 未設定時跟隨 EDGE_EVENT_BACKEND
    entry("PHASE_TOPIC", "str", "C", "integration/phase"),
    # F 調校
    entry("EDGE_EVENT_DEDUP_MAX_ENTRIES", "int", "F", "4096"),
    entry("EDGE_EVENT_DEDUP_TTL_SECONDS", "float", "F", "60"),
    entry("EDGE_EVENT_MAX_AGE", "float", "F", "5"),
    entry("MATCHING_BROADCAST_RECORDING_ENABLED", "bool", "F", "0"),
    entry("MATCHING_BROADCAST_RECORDING_PATH", "str", "F", "output/matching/matching_observations.jsonl"),
    entry("PHASE_HEARTBEAT_SECONDS", "int", "F", "600"),
    entry("PHASE_HTTP_TIMEOUT_SECONDS", "float", "F", "5"),
)
