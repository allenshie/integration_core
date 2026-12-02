"""健康回報（INTEGRATION_HEALTH_*）與 k8s probe（INTEGRATION_HEALTH_SERVER_*）的鍵。"""
from __future__ import annotations

from integration.env_rules._entry import entry

SPECS = (
    # A 每台主機
    entry("INTEGRATION_HEALTH_INSTANCE", "str", "A"),  # 未設定時用主機名稱
    # C 場域
    entry("INTEGRATION_HEALTH_ENABLED", "bool", "C", "1"),
    entry("INTEGRATION_HEALTH_EXIT_ON_FAILURE", "bool", "C", "1"),
    entry("INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS", "float", "C", "120"),
    entry("INTEGRATION_HEALTH_STATUS_HOST", "str", "C", "127.0.0.1"),
    entry("INTEGRATION_HEALTH_STATUS_PORT", "int", "C"),  # 未設定時不啟動 StatusServer；程式接受 0
    # D 專案
    entry("INTEGRATION_HEALTH_SERVICE", "str", "D", "integration"),
    # E 平台
    entry("INTEGRATION_HEALTH_LIVENESS_TIMEOUT_SECONDS", "float", "E", "30"),
    entry("INTEGRATION_HEALTH_READINESS_TIMEOUT_SECONDS", "float", "E", "30"),
    entry("INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS", "float", "E", "5"),
    entry("INTEGRATION_HEALTH_SERVER_ENABLED", "bool", "E", "0"),
    entry("INTEGRATION_HEALTH_SERVER_HOST", "str", "E", "0.0.0.0"),
    entry("INTEGRATION_HEALTH_SERVER_PORT", "port", "E", "8081"),
    entry("INTEGRATION_HEALTH_STARTUP_GRACE_SECONDS", "float", "E", "10"),
    # F 調校
    entry("INTEGRATION_HEALTH_STALE_AFTER_SECONDS", "float", "F"),  # 未設定時由 LOOP_INTERVAL_SECONDS 推算
    entry("INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS", "float", "F", "60"),
)
