"""程式會讀的環境變數鍵清單（單一來源），說明見 docs/ENV.md。

只用標準函式庫，也不 import integration 的其他模組：啟動時的檢查與外部工具都直接 import 這個套件，
不會載入 integration.config 等。預設值仍由讀取的程式決定；這裡的 default 是文件用的字串，
測試會比對兩邊一致。各領域的鍵寫在 keys_*.py，這裡匯總。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from integration.env_rules import keys_health, keys_messaging, keys_retired, keys_runtime
from integration.env_rules._entry import BACKENDS, LOG_LEVELS

# 型別：str、int、float、bool、port（1～65535）、enum、secret（帳密，含帳密的 URL 也算）。
TYPES = ("str", "int", "float", "bool", "port", "enum", "secret")
# 分類：A 每台主機、B 機密、C 場域、D 專案、E 平台、F 調校、G 舊名、H 已移除。
CATEGORIES = {
    "A": "每台主機",
    "B": "機密",
    "C": "場域",
    "D": "專案",
    "E": "平台",
    "F": "調校",
    "G": "舊名",
    "H": "已移除",
}
# 列舉比對前的正規化，和讀取的程式相同：lower 為去空白後轉小寫，upper 只轉大寫（log 等級），
# int 為轉成整數後比對。
MATCH_MODES = ("lower", "upper", "int")
# 前綴：大寫字母開頭、以底線結尾。
_PREFIX_RE = re.compile(r"^[A-Z][A-Z0-9_]*_$")
# 太寬的前綴會把其他程式（例如 edge）的鍵當成未知鍵。
_TOO_BROAD_PREFIXES = frozenset({"EDGE_"})


@dataclass(frozen=True)
class KeySpec:
    name: str
    type: str
    category: str
    default: str | None = None  # None：未設定時不使用，或由程式推算
    choices: tuple[str, ...] = ()  # 只有 enum 才有
    replaced_by: str | None = None  # 只有 G 類（舊名）才有
    match: str = "lower"  # enum 的比對方式，見 MATCH_MODES

    def __post_init__(self) -> None:
        if self.type not in TYPES:
            raise ValueError(f"{self.name}: unknown type {self.type!r}")
        if self.category not in CATEGORIES:
            raise ValueError(f"{self.name}: unknown category {self.category!r}")
        if (self.type == "enum") != bool(self.choices):
            raise ValueError(f"{self.name}: choices are required for enum and only for enum")
        if (self.category == "G") != bool(self.replaced_by):
            raise ValueError(f"{self.name}: replaced_by is required for category G and only for G")
        if self.match not in MATCH_MODES:
            raise ValueError(f"{self.name}: unknown match mode {self.match!r}")


_SPECS = tuple(
    KeySpec(**item)
    for module in (keys_runtime, keys_messaging, keys_health, keys_retired)
    for item in module.SPECS
)

KEYS: dict[str, KeySpec] = {spec.name: spec for spec in _SPECS}
if len(KEYS) != len(_SPECS):  # pragma: no cover - 清單寫錯時 import 就失敗
    raise ValueError("duplicate key in env key list")

# 未知鍵的範圍：符合前綴、但不在清單內的鍵，啟動時會警告。
PREFIXES = (
    "INTEGRATION_",
    "EDGE_EVENT_",
    "EDGE_EVENTS_",
    "MCMOT_",
    "MATCHING_BROADCAST_",
    "PHASE_",
    "PIPELINE_",
    "TRAJECTORY_",
    "MQTT_",
    "GLOBAL_MAP_VIS_",
    "MONITOR_",
    "RULES_",
    "FORMAT_",
    "INGESTION_",
    "SCHEDULER_",
    "NON_WORKING_",
    "RETRY_",
    "LOOP_",
)

# app 等外部程式以 register()、register_prefixes() 補上自己讀的鍵與前綴。
_REGISTERED: dict[str, KeySpec] = {}
_REGISTERED_PREFIXES: list[str] = []


def register(*specs: KeySpec) -> None:
    """補上外部程式讀的鍵。同名同內容重複註冊沒有作用；同名但內容不同時拋 ValueError。"""
    for spec in specs:
        existing = KEYS.get(spec.name) or _REGISTERED.get(spec.name)
        if existing is None:
            _REGISTERED[spec.name] = spec
        elif existing != spec:
            raise ValueError(f"{spec.name} is already registered with a different spec")


def register_prefixes(*prefixes: str) -> None:
    """補上外部程式的前綴。已有的前綴重複註冊沒有作用；格式不對或太寬時拋 ValueError。"""
    for prefix in prefixes:
        if not _PREFIX_RE.match(prefix or "") or prefix in _TOO_BROAD_PREFIXES:
            raise ValueError(f"invalid env key prefix {prefix!r}")
        if prefix not in PREFIXES and prefix not in _REGISTERED_PREFIXES:
            _REGISTERED_PREFIXES.append(prefix)


def all_keys() -> dict[str, KeySpec]:
    """integration_core 的清單加上 register() 補上的鍵。"""
    merged = dict(KEYS)
    merged.update(_REGISTERED)
    return merged


def all_prefixes() -> tuple[str, ...]:
    """integration_core 的前綴加上 register_prefixes() 補上的前綴。"""
    return PREFIXES + tuple(_REGISTERED_PREFIXES)


__all__ = [
    "BACKENDS",
    "CATEGORIES",
    "KEYS",
    "KeySpec",
    "LOG_LEVELS",
    "PREFIXES",
    "TYPES",
    "all_keys",
    "all_prefixes",
    "register",
    "register_prefixes",
]
