"""啟動、排程、pipeline 插件、MC-MOT、視覺化與軌跡保存的鍵。"""
from __future__ import annotations

from integration.env_rules._entry import LOG_LEVELS, entry

SPECS = (
    # C 場域
    entry("APP_TIMEZONE", "str", "C", "Asia/Taipei"),
    entry("MCMOT_CAMERA_CONFIG_PATH", "str", "C"),
    entry("MCMOT_TRACKING_CONFIG_PATH", "str", "C"),
    # D 專案
    entry("CONFIG_ROOT", "str", "D"),  # 未設定時用 integration_core 目錄
    entry("EVENT_DISPATCH_ENGINE_CLASS", "str", "D"),
    entry("FORMAT_STRATEGY_CLASS", "str", "D"),
    entry("FORMAT_TASK_ENABLED", "bool", "D", "1"),
    entry("INGESTION_ENGINE_CLASS", "str", "D"),
    entry("LOG_LEVEL", "enum", "D", "INFO", choices=LOG_LEVELS, match="upper"),
    entry("MCMOT_ENABLED", "bool", "D", "1"),
    entry("PHASE_CHANGE_ENGINE_CLASS", "str", "D"),
    entry("PHASE_ENGINE_CLASS", "str", "D"),
    entry("PIPELINE_SCHEDULE_PATH", "str", "D"),
    entry("PIPELINE_SELECTOR_CLASS", "str", "D"),
    entry("PIPELINE_TASK_CLASSES", "str", "D"),
    entry("RULES_DETAIL", "str", "D"),
    entry("RULES_ENGINE_CLASS", "str", "D"),
    entry("SCHEDULER_ENGINE_CLASS", "str", "D"),
    entry("SW_CORE_ROOT", "str", "D"),  # 程式啟動時寫入
    # F 調校
    entry("CONFIG_SUMMARY", "bool", "F", "0"),
    entry("EDGE_EVENT_STALE_MODE", "enum", "F", "freeze", choices=("freeze", "unknown")),
    entry("EDGE_EVENT_STALE_SECONDS", "int", "F", "0"),
    entry("EDGE_EVENT_UNKNOWN_PHASE", "str", "F", "unknown"),
    entry("GLOBAL_MAP_VIS_CONFIG_PATH", "str", "F"),
    entry("GLOBAL_MAP_VIS_ENABLED", "bool", "F", "0"),
    entry("LOOP_INTERVAL_SECONDS", "float", "F", "5"),
    entry("MCMOT_LOG_LEVEL", "enum", "F", "WARNING", choices=LOG_LEVELS, match="upper"),
    entry("MCMOT_MATCHING_DIAGNOSTICS", "bool", "F", "0"),  # 由 MCMOT 讀取
    entry("MCMOT_MATCHING_DIAGNOSTICS_CAMERAS", "str", "F"),  # 由 MCMOT 讀取
    entry("MCMOT_MATCHING_REPORT_DIAGNOSTICS", "bool", "F", "0"),  # 由 MCMOT 讀取
    entry("MCMOT_MATCHING_SUMMARY", "bool", "F", "0"),  # 由 MCMOT 讀取
    entry("NON_WORKING_IDLE_SECONDS", "float", "F", "30"),
    entry("PHASE_STABLE_SECONDS", "int", "F", "180"),
    entry("PIPELINE_SLEEP_SECONDS", "str", "F"),
    entry("PIPELINE_SUMMARY_INTERVAL_SECONDS", "float", "F", "60"),
    entry("RETRY_BACKOFF_SECONDS", "float", "F", "10"),
    entry("TRAJECTORY_EXPIRE_AFTER_SECONDS", "float", "F", "30"),
    entry("TRAJECTORY_GRACE_AFTER_SECONDS", "float", "F", "15"),
    entry("TRAJECTORY_IDLE_AFTER_SECONDS", "float", "F", "5"),
    entry("TRAJECTORY_INCLUDE_BOXES", "bool", "F", "0"),
    entry("TRAJECTORY_MAX_POINTS", "int", "F", "4096"),
    entry("TRAJECTORY_MAX_REMOVED_RECORDS", "int", "F", "1024"),
    entry("TRAJECTORY_REMOVE_AFTER_SECONDS", "float", "F", "60"),
    entry("TRAJECTORY_RETENTION_SECONDS", "float", "F", "30"),
)
