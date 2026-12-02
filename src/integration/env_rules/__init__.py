"""環境變數的鍵清單與檢查（只用標準函式庫，不載入 integration 的其他模組），說明見 docs/ENV.md。"""
from __future__ import annotations

from integration.env_rules.check import (
    BLANK,
    INVALID,
    PLACEHOLDER_RE,
    VALID,
    Issue,
    check_env,
    checked_keys,
    classify_bool,
    is_k8s_link,
    parse_bool,
    schedule_bool_keys,
)
from integration.env_rules.keys import (
    BACKENDS,
    CATEGORIES,
    KEYS,
    LOG_LEVELS,
    PREFIXES,
    TYPES,
    KeySpec,
    all_keys,
    all_prefixes,
    register,
    register_prefixes,
)

__all__ = [
    "BACKENDS",
    "BLANK",
    "CATEGORIES",
    "INVALID",
    "KEYS",
    "LOG_LEVELS",
    "PLACEHOLDER_RE",
    "PREFIXES",
    "TYPES",
    "VALID",
    "Issue",
    "KeySpec",
    "all_keys",
    "all_prefixes",
    "check_env",
    "checked_keys",
    "classify_bool",
    "is_k8s_link",
    "parse_bool",
    "register",
    "register_prefixes",
    "schedule_bool_keys",
]
