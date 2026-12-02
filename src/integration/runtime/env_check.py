"""啟動時的環境變數檢查：只寫 log，不改變啟動結果（規則見 docs/ENV.md）。

必須在載入設定之前呼叫：config/settings.py 有些鍵在 import 時就轉成數字，格式錯誤會直接拋例外，
先檢查才能在 log 裡先看到是哪個鍵。同一個程序只執行一次，app 先呼叫時 main() 的呼叫不做事。
"""
from __future__ import annotations

import os
from typing import Mapping, Optional

from loguru import logger

from integration.env_rules import check_env, checked_keys

LOGGER = logger.bind(component="integration.env")
_done = False


def log_env_check(environ: Optional[Mapping[str, str]] = None) -> None:
    """依鍵清單檢查環境變數並寫 log；同一個程序只執行一次。"""
    global _done  # pylint: disable=global-statement
    if _done:
        return
    _done = True
    env = os.environ if environ is None else environ
    try:
        issues = check_env(env)
        count = len(checked_keys(env))
    except Exception as exc:  # noqa: BLE001 - 檢查本身出錯也不能擋啟動
        LOGGER.warning("環境變數檢查失敗，略過（{}）", type(exc).__name__)
        return
    if not issues:
        LOGGER.info("環境變數檢查：{} 個鍵，沒有問題", count)
        return
    LOGGER.warning("環境變數檢查：{} 項警告（不影響啟動；各鍵說明見 docs/ENV.md）", len(issues))
    for issue in issues:
        LOGGER.warning("{}", issue)


__all__ = ["log_env_check"]
