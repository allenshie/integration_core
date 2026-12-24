"""Entry point for the integration daemon."""
from __future__ import annotations

import os
import sys
from contextlib import suppress
from pathlib import Path

from loguru import logger

CURRENT_DIR = Path(__file__).resolve().parent
PARENT_DIR = CURRENT_DIR.parent
SRC_DIR = CURRENT_DIR / "src"

if __package__ in {None, ""}:  # support running via `python main.py`
    for path in (PARENT_DIR, SRC_DIR):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))

from dotenv import load_dotenv

# 先載入 repo 根目錄/.env（若有），再載入 integration/.env 覆寫
load_dotenv(PARENT_DIR / ".env")
load_dotenv(CURRENT_DIR / ".env", override=True)

from integration.utils.paths import set_core_root

set_core_root(CURRENT_DIR)

if __name__ == "__main__":
    # 直接執行時在 import settings 之前檢查：settings.py 在 import 時就把部分鍵轉成數字，格式錯誤會直接
    # 拋例外。被 app 載入時不做（app 已先檢查；同一個程序只執行一次，main() 的呼叫也不會重複）。
    from integration.runtime.env_check import log_env_check as _check_env_before_settings

    _check_env_before_settings()

from integration.config.settings import AppConfig, load_config
from integration.api.event_store import EdgeEventStore
from integration.api.trajectory_store import TrajectoryStore
from integration.pipeline.pipeline import InitPipelineTask
from integration.pipeline.control.scheduler import PipelineScheduler
from integration.pipeline.control import PhaseTask
from integration.runtime.background_services import (
    start_background_services,
    stop_background_services,
)
from integration.runtime.config_summary import log_config_summary, should_print_config_summary
from integration.runtime.env_check import log_env_check
from integration.runtime.edge_runtime import (
    close_messaging_client,
    init_messaging_client,
    start_edge_event_receiver,
)
from integration.runtime.health_bootstrap import start_health_reporting
from integration.runtime.health_runtime import start_health_server, stop_health_server
from integration.runtime.health_settings import HealthSettings
from smart_workflow import (
    MonitoringClient,
    TaskContext,
    Workflow,
    WorkflowRunner,
)

LOGGER = logger.bind(component=__name__)

LOG_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level:<8}</level> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
    "<level>{message}</level>"
)
_LOG_LEVELS = {"TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"}
# 不受 MCMOT_LOG_LEVEL 限制（仍受 LOG_LEVEL 限制）：每 60 秒一行的物件數量，以及另有開關的診斷報表。
_MCMOT_UNRESTRICTED_MODULES = (
    "mcmot.core.mcmot.telemetry.state_sizes",
    "mcmot.core.mcmot.gallery_components.matching_diagnostics",
    "mcmot.services.matching_report",
)


def safe_loop_interval_seconds(value: float) -> float:
    """Keep the outer runner from spinning when phase throttling is disabled."""
    try:
        return max(float(value), 0.01)
    except (TypeError, ValueError):
        return 0.01


def setup_logging(level: str = "INFO", mcmot_level: str = "WARNING") -> None:
    """設定終端機 log。``mcmot_level`` 只再限制 MCMOT，不會比 ``level`` 輸出更多。"""
    level_name = str(level or "INFO").upper()
    if level_name not in _LOG_LEVELS:
        level_name = "INFO"
    mcmot_level_name = str(mcmot_level or "WARNING").upper()
    if mcmot_level_name not in _LOG_LEVELS:
        mcmot_level_name = "WARNING"

    logger.remove()
    logger.add(
        sys.stderr,
        level=level_name,
        format=LOG_FORMAT,
        filter={"mcmot": mcmot_level_name, **dict.fromkeys(_MCMOT_UNRESTRICTED_MODULES, True)},
        colorize=sys.stderr.isatty(),
        backtrace=False,
        diagnose=False,
    )


def build_context(config: AppConfig) -> TaskContext:
    # TaskContext 一定要有 monitor；健康狀態改由 smart_health 回報，不給 endpoint 時 client 不送任何資料，
    # 也不會發出淘汰警告。
    monitor = MonitoringClient(None)
    context = TaskContext(logger=LOGGER, config=config, monitor=monitor)
    scheduler_cfg = getattr(config, "scheduler", None)
    engine_class = getattr(scheduler_cfg, "engine_class", None) if scheduler_cfg else None
    context.set_resource(
        "scheduler",
        PipelineScheduler(config.working_windows, config.timezone, engine_class, context=context),
    )
    context.set_resource("edge_event_store", EdgeEventStore())
    trajectory_config = config.trajectory_store
    context.set_resource(
        "trajectory_store",
        TrajectoryStore(
            retention_seconds=trajectory_config.retention_seconds,
            max_points=trajectory_config.max_points,
            idle_after_seconds=trajectory_config.idle_after_seconds,
            grace_after_seconds=trajectory_config.grace_after_seconds,
            expire_after_seconds=trajectory_config.expire_after_seconds,
            remove_after_seconds=trajectory_config.remove_after_seconds,
            max_removed_records=trajectory_config.max_removed_records,
            include_boxes=trajectory_config.include_boxes,
        ),
    )
    return context


def build_workflow() -> Workflow:
    workflow = Workflow()
    workflow.add_startup_task(lambda: InitPipelineTask())
    workflow.set_loop(lambda: PhaseTask())
    return workflow


def run_daemon(
    config: AppConfig,
    context: TaskContext | None = None,
    health_settings: HealthSettings | None = None,
) -> None:
    settings = health_settings or HealthSettings.from_env()
    safe_loop_interval = safe_loop_interval_seconds(config.loop_interval_seconds)
    if settings.enabled:
        settings.check_loop_timeout(safe_loop_interval, config.retry_backoff_seconds)

    if context is None:
        context = build_context(config)
    # INTEGRATION_HEALTH_ENABLED=1 時建立 HealthMonitor、StatusServer 與 HealthRuntime（context.health）。
    health_bootstrap = start_health_reporting(context, settings)
    try:
        init_messaging_client(config, context, LOGGER)

        if should_print_config_summary():
            log_config_summary(config, context, LOGGER)

        store = context.require_resource("edge_event_store")
        start_edge_event_receiver(config, context, store, LOGGER)

        workflow = build_workflow()
        health_server, health_state = start_health_server(context, LOGGER)
    except BaseException:
        health_bootstrap.stop()
        raise

    services: list = []
    try:
        # app 登記的背景服務（context resource background_services）：健康回報建立之後、workflow 之前啟動
        services = start_background_services(context)
        runner = WorkflowRunner(
            context=context,
            workflow=workflow,
            loop_interval=safe_loop_interval,
            retry_backoff=config.retry_backoff_seconds,
            health_state=health_state,
        )
        runner.run()
    finally:
        stop_background_services(services)
        # 先停外部節點的輪詢，才不會在 messaging client 關閉後記下一筆 mqtt 斷線
        health_bootstrap.stop_externals()
        close_messaging_client(context)
        stop_health_server(health_server)
        health_bootstrap.stop()


def main(config: AppConfig | None = None, context: TaskContext | None = None) -> int:
    # 載入設定之前檢查：格式錯誤的鍵讓 load_config() 失敗時，log 裡先看得到是哪個鍵。
    log_env_check()
    if config is None:
        config = load_config()
    setup_logging(config.log_level, config.mcmot_log_level)
    run_daemon(config, context=context)
    return 0


if __name__ == "__main__":
    with suppress(SystemExit):
        sys.exit(main())
