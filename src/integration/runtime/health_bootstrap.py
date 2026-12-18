"""啟動與停止健康回報：建立 HealthMonitor、StatusServer 與 HealthRuntime，結束時依序停止。

INTEGRATION_HEALTH_ENABLED=0 時什麼都不建立：沒有 HealthMonitor、沒有 StatusServer，
``TaskContext.health`` 維持 smart-workflow 的 no-op，行為和導入前相同。

有連線型的外部節點（例如 ``mqtt``）時，另外啟動 ``ConnectionPoller`` 每秒讀一次連線狀態。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Callable

from loguru import logger
from smart_health_record import HealthMonitor, StatusServer
from smart_workflow import HealthRuntime, TaskContext

from integration.runtime.health_externals import ConnectionPoller
from integration.runtime.health_settings import HealthSettings
from integration.runtime.health_topology import (
    PHASE_NODE,
    build_health_monitor,
    collect_topology,
    node_externals,
    resolve_nodes,
)

LOGGER = logger.bind(component=__name__)

# smart-workflow 與 smart_health 使用標準 logging；這些 logger 轉送到 loguru，
# 狀態改變、定期摘要與無法恢復的 CRITICAL 才會和其他 log 一起輸出。
BRIDGED_LOGGERS = ("smart_workflow.health", "smart_workflow.task", "smart_health_record")


class _LoguruHandler(logging.Handler):
    """把標準 logging 的紀錄轉送到 loguru，保留原本的 logger 名稱、函式與行號。"""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - 格式錯誤時退回原始訊息
            message = str(record.msg)

        def _patch(entry: dict[str, Any]) -> None:
            entry["name"] = record.name
            entry["function"] = record.funcName
            entry["line"] = record.lineno

        logger.patch(_patch).opt(exception=record.exc_info).log(level, message)


def bridge_health_logs() -> None:
    """讓健康回報相關的標準 logging 紀錄改由 loguru 輸出（重複呼叫不會重複輸出）。"""
    for name in BRIDGED_LOGGERS:
        std_logger = logging.getLogger(name)
        for handler in list(std_logger.handlers):
            if isinstance(handler, _LoguruHandler):
                std_logger.removeHandler(handler)
        std_logger.addHandler(_LoguruHandler())
        std_logger.setLevel(logging.DEBUG)  # 由 loguru 的 LOG_LEVEL 過濾
        std_logger.propagate = False


def _exit_process(code: int) -> None:
    """判斷為無法恢復時結束程式；獨立成函式，測試可以替換。"""
    os._exit(code)


@dataclass
class HealthBootstrap:
    settings: HealthSettings
    monitor: HealthMonitor | None = None
    status_server: StatusServer | None = None
    health: HealthRuntime | None = None
    poller: ConnectionPoller | None = None

    def stop_externals(self) -> None:
        """停止外部節點的輪詢；要在關閉 messaging client 之前呼叫（重複呼叫沒有作用）。

        關閉後的 MessagingClient 被問 ``is_connected`` 時會重建 MQTT client 並回 False，
        輪詢若還在跑，結束時就會多記一筆 ``mqtt`` 斷線。
        """
        poller, self.poller = self.poller, None
        if poller is not None:
            _stop("外部節點輪詢", poller.stop)

    def stop(self) -> None:
        """依序停止外部節點的輪詢、StatusServer、HealthMonitor；各自攔截例外，不影響其他清理。"""
        self.stop_externals()
        if self.status_server is not None:
            _stop("StatusServer", self.status_server.stop)
        if self.monitor is not None:
            _stop("HealthMonitor", self.monitor.stop)


def _stop(label: str, fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning(f"健康回報的 {label} 停止失敗：{exc}")


def start_health_reporting(context: TaskContext, settings: HealthSettings) -> HealthBootstrap:
    """依設定建立 HealthMonitor、StatusServer 與 HealthRuntime，並放進 ``context.health``。"""
    bootstrap = HealthBootstrap(settings=settings)
    if not settings.enabled:
        return bootstrap

    bridge_health_logs()
    topology = collect_topology(context.config)
    nodes = resolve_nodes(context, settings, topology)
    externals = node_externals(nodes)
    monitor = build_health_monitor(context, settings, topology, nodes=nodes)
    monitor.start()
    bootstrap.monitor = monitor
    poller = ConnectionPoller(context, monitor, externals)
    if poller.has_targets:
        poller.start()
        bootstrap.poller = poller

    if settings.status_port is not None:
        server = StatusServer(monitor, port=settings.status_port, host=settings.status_host)
        try:
            server.start()
        except OSError as exc:
            LOGGER.error(
                f"健康狀態服務無法綁定 {settings.status_host}:{settings.status_port}，程式繼續執行：{exc}"
            )
        else:
            bootstrap.status_server = server
            LOGGER.info(f"健康狀態服務已啟動：{settings.status_host}:{server.port}")

    health = HealthRuntime(
        monitor,
        loop_timeout_s=settings.loop_timeout_s,
        summary_interval_s=settings.report_interval_s,
        summary_ok_interval_s=settings.summary_ok_interval_s,
        exit_on_unrecoverable=settings.exit_on_failure,
        exit_fn=lambda code: _exit_process(code),
    )
    context.health = health
    bootstrap.health = health
    extra = [
        node["id"] for node in monitor.topology()["nodes"]
        if node["id"] not in topology.nodes and node["id"] != PHASE_NODE
    ]
    extra_text = f"、{', '.join(extra)}" if extra else ""
    external_text = f"；外部 {', '.join(item.spec.external_id for item in externals)}" if externals else ""
    LOGGER.info(
        f"健康回報已啟用：service={settings.service} 節點 {', '.join(topology.nodes) or '-'}、phase{extra_text}"
        f"{external_text}；loop timeout {settings.loop_timeout_s:g} 秒"
    )
    if not settings.exit_on_failure:
        LOGGER.warning("健康回報為觀察模式（INTEGRATION_HEALTH_EXIT_ON_FAILURE=0）：判斷為無法恢復時不結束程式")
    return bootstrap


__all__ = ["BRIDGED_LOGGERS", "HealthBootstrap", "bridge_health_logs", "start_health_reporting"]
