"""健康回報（smart-health）的設定。

環境變數一律以 ``INTEGRATION_HEALTH_`` 開頭；k8s probe 的 ``INTEGRATION_HEALTH_SERVER_*``
由 ``runtime/health_runtime.py`` 處理，兩者各自設定、可以任意組合。
"""
from __future__ import annotations

import os
import re
import socket
from dataclasses import dataclass
from typing import Mapping

from loguru import logger

LOGGER = logger.bind(component=__name__)

_FALSE_VALUES = {"0", "false", "no", "off"}
# smart-health 的 id 規則（service、lane、node 共用）
_ID_RE = re.compile(r"[a-z][a-z0-9_-]*")
DEFAULT_INSTANCE = "default"


def parse_env_bool(value: str | None, default: bool) -> bool:
    """和 ``config/settings.py`` 的 ``_env_bool`` 相同的解析，但空白值視為未設定。"""
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in _FALSE_VALUES


def _text(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value is None or not value.strip():
        return None
    return value.strip()


def _number(env: Mapping[str, str], name: str, kind: type, *, minimum: float, strict: bool = False):
    raw = _text(env, name)
    if raw is None:
        return None
    try:
        value = kind(raw)
    except ValueError as exc:
        label = "整數" if kind is int else "數字"
        raise RuntimeError(f"{name} 必須是{label}：{raw!r}") from exc
    if value != value or (value <= minimum if strict else value < minimum):  # NaN 也擋下
        relation = "大於" if strict else "大於或等於"
        raise RuntimeError(f"{name} 必須{relation} {minimum:g}：{raw!r}")
    return value


def is_valid_id(value: str) -> bool:
    return bool(_ID_RE.fullmatch(value or ""))


@dataclass(frozen=True)
class HealthSettings:
    enabled: bool = True                        # INTEGRATION_HEALTH_ENABLED：總開關
    exit_on_failure: bool = True                # INTEGRATION_HEALTH_EXIT_ON_FAILURE：0 為觀察模式
    status_host: str = "127.0.0.1"              # INTEGRATION_HEALTH_STATUS_HOST
    status_port: int | None = None              # INTEGRATION_HEALTH_STATUS_PORT：未設定時不啟動 StatusServer
    loop_timeout_s: float = 120.0               # INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS
    stale_after_override: float | None = None   # INTEGRATION_HEALTH_STALE_AFTER_SECONDS
    report_interval_s: float = 5.0              # INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS
    summary_interval_s: float = 60.0            # INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS
    service: str = "integration"                # INTEGRATION_HEALTH_SERVICE
    instance: str | None = None                 # INTEGRATION_HEALTH_INSTANCE：未設定時用主機名稱

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "HealthSettings":
        env = os.environ if environ is None else environ
        port = _number(env, "INTEGRATION_HEALTH_STATUS_PORT", int, minimum=0)
        if port is not None and port > 65535:
            raise RuntimeError(f"INTEGRATION_HEALTH_STATUS_PORT 必須介於 0 與 65535：{port}")
        loop_timeout = _number(env, "INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS", float, minimum=0, strict=True)
        stale = _number(env, "INTEGRATION_HEALTH_STALE_AFTER_SECONDS", float, minimum=0, strict=True)
        report = _number(env, "INTEGRATION_HEALTH_REPORT_INTERVAL_SECONDS", float, minimum=0, strict=True)
        summary = _number(env, "INTEGRATION_HEALTH_SUMMARY_INTERVAL_SECONDS", float, minimum=0)
        service = _text(env, "INTEGRATION_HEALTH_SERVICE") or cls.service
        if not is_valid_id(service):
            raise RuntimeError(
                f"INTEGRATION_HEALTH_SERVICE 格式錯誤，需符合 [a-z][a-z0-9_-]*：{service!r}"
            )
        return cls(
            enabled=parse_env_bool(env.get("INTEGRATION_HEALTH_ENABLED"), True),
            exit_on_failure=parse_env_bool(env.get("INTEGRATION_HEALTH_EXIT_ON_FAILURE"), True),
            status_host=_text(env, "INTEGRATION_HEALTH_STATUS_HOST") or cls.status_host,
            status_port=port,
            loop_timeout_s=loop_timeout if loop_timeout is not None else cls.loop_timeout_s,
            stale_after_override=stale,
            report_interval_s=report if report is not None else cls.report_interval_s,
            summary_interval_s=summary if summary is not None else cls.summary_interval_s,
            service=service,
            instance=_text(env, "INTEGRATION_HEALTH_INSTANCE"),
        )

    @property
    def summary_ok_interval_s(self) -> float | None:
        """全部節點正常時的摘要間隔；0 或不大於有異常時的間隔時回傳 None（等同沒設）。"""
        if self.summary_interval_s > self.report_interval_s:
            return self.summary_interval_s
        return None

    def resolve_instance(self) -> str:
        """HealthMonitor 的 instance；先轉小寫，仍不符合 id 規則時寫 WARNING，改用 ``default``。"""
        value = self.instance if self.instance is not None else socket.gethostname()
        value = value.lower()
        if is_valid_id(value):
            return value
        source = "INTEGRATION_HEALTH_INSTANCE" if self.instance is not None else "主機名稱"
        LOGGER.warning(
            f"健康回報的 instance（{source}：{value!r}）不符合 [a-z][a-z0-9_-]*，改用 {DEFAULT_INSTANCE}"
        )
        return DEFAULT_INSTANCE

    def check_loop_timeout(self, loop_interval: float, retry_backoff: float) -> None:
        """loop timeout 必須大於每輪間隔加上退避時間，否則正常的退避會被判成主迴圈卡住。"""
        if self.loop_timeout_s > loop_interval + retry_backoff:
            return
        raise RuntimeError(
            "INTEGRATION_HEALTH_LOOP_TIMEOUT_SECONDS"
            f"（{self.loop_timeout_s:g}）必須大於 LOOP_INTERVAL_SECONDS（{loop_interval:g}）"
            f"＋ RETRY_BACKOFF_SECONDS（{retry_backoff:g}）"
        )


__all__ = ["DEFAULT_INSTANCE", "HealthSettings", "is_valid_id", "parse_env_bool"]
