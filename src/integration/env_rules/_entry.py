"""鍵清單各領域模組共用的寫法：每個鍵寫成一個 dict，由 keys.py 轉成 KeySpec。

只用標準函式庫，也不 import keys.py（避免循環 import）。
"""
from __future__ import annotations

# loguru 認得的等級名稱（程式以 value.upper() 比對，不認得時改用 INFO）。
LOG_LEVELS = ("TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL")
# integration_core 只建立 http 與 mqtt 的連線設定。
BACKENDS = ("http", "mqtt")


def entry(name: str, type_: str, category: str, default: str | None = None, **extra) -> dict:
    return {"name": name, "type": type_, "category": category, "default": default, **extra}
