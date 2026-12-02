"""app 登記的背景服務：在 workflow 開始前依序啟動，結束時反序停止。

context resource ``background_services`` 是一個 list，元素要有 ``start(context)`` 與
``stop()``。``start`` 拋例外時先停掉已啟動的服務，再把例外往外拋（啟動失敗）；
``stop`` 的例外只寫 WARNING，不影響其他清理。
"""
from __future__ import annotations

from typing import Any, Sequence

from loguru import logger

LOGGER = logger.bind(component=__name__)

BACKGROUND_SERVICES_RESOURCE = "background_services"


def _service_name(service: Any) -> str:
    return getattr(service, "name", None) or type(service).__name__


def _configured_services(context: Any) -> list[Any]:
    raw = context.get_resource(BACKGROUND_SERVICES_RESOURCE)
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise RuntimeError(f"{BACKGROUND_SERVICES_RESOURCE} 必須是 list：{type(raw).__name__}")
    for service in raw:
        if not callable(getattr(service, "start", None)) or not callable(getattr(service, "stop", None)):
            raise RuntimeError(
                f"{BACKGROUND_SERVICES_RESOURCE} 的元素必須有 start(context) 與 stop()：{service!r}"
            )
    return list(raw)


def start_background_services(context: Any) -> list[Any]:
    """依序啟動背景服務，回傳已啟動的服務（交給 ``stop_background_services``）。"""
    started: list[Any] = []
    for service in _configured_services(context):
        try:
            service.start(context)
        except BaseException:
            stop_background_services(started)
            raise
        started.append(service)
    return started


def stop_background_services(services: Sequence[Any]) -> None:
    """反序停止背景服務；個別失敗只寫 WARNING。"""
    for service in reversed(list(services)):
        try:
            service.stop()
        except Exception as exc:  # noqa: BLE001 - 清理不能中斷
            LOGGER.warning(f"背景服務 {_service_name(service)} 停止失敗：{exc}")


__all__ = ["BACKGROUND_SERVICES_RESOURCE", "start_background_services", "stop_background_services"]
