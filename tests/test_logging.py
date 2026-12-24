from __future__ import annotations

from datetime import datetime, timezone
import io
from pathlib import Path
import sys

from loguru import logger

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from main import setup_logging
from mcmot.core.contracts import (
    MatchingAttemptReport,
    MatchingCameraResult,
    MatchingObjectResult,
)
from mcmot.services.matching_report import MatchingSummaryReporter
from mcmot.utils.logger import get_logger


def _report() -> MatchingAttemptReport:
    return MatchingAttemptReport(
        attempt_id="app-log-attempt",
        timestamp=datetime(2026, 1, 1, tzinfo=timezone.utc),
        status="matched_and_committed",
        high_watermark=1,
        camera_reports=(
            MatchingCameraResult(
                "camera-1",
                (
                    MatchingObjectResult(
                        local_id="1",
                        class_name="car",
                        decision="matched",
                        reason="test",
                    ),
                ),
            ),
        ),
    )


def _remove_handlers(handler_ids: set[int]) -> None:
    for handler_id in handler_ids:
        logger.remove(handler_id)


def test_setup_logging_creates_terminal_sink_with_unified_format(monkeypatch):
    output = io.StringIO()
    monkeypatch.setattr(sys, "stderr", output)

    setup_logging("INFO")
    handler_ids = set(logger._core.handlers)
    try:
        assert len(handler_ids) == 1

        logger.info("integration-important")
        rendered = output.getvalue()
        assert "INFO" in rendered
        assert "integration-important" in rendered
        assert "test_logging" in rendered
    finally:
        _remove_handlers(handler_ids)


def test_setup_logging_replaces_sink_without_duplicate_output(monkeypatch):
    output = io.StringIO()
    monkeypatch.setattr(sys, "stderr", output)

    setup_logging("INFO")
    setup_logging("INFO")
    handler_ids = set(logger._core.handlers)
    try:
        assert len(handler_ids) == 1

        logger.info("one-app-message")
        assert output.getvalue().count("one-app-message") == 1
    finally:
        _remove_handlers(handler_ids)


def test_mcmot_matching_summary_info_reaches_app_sink(monkeypatch):
    output = io.StringIO()
    monkeypatch.setattr(sys, "stderr", output)
    monkeypatch.setenv("MCMOT_MATCHING_SUMMARY", "1")

    setup_logging("INFO")
    handler_ids = set(logger._core.handlers)
    try:
        mcmot_logger = get_logger("integration.matching-summary")

        assert MatchingSummaryReporter(mcmot_logger).emit(_report()) is True
        rendered = output.getvalue()
        assert "matching_attempt id=app-log-attempt" in rendered
        assert "INFO" in rendered
    finally:
        _remove_handlers(handler_ids)


def _render(monkeypatch, *levels: str) -> str:
    """設定 log 後，以 MCMOT 各模組與 app 的名義各寫幾行，回傳輸出。"""
    output = io.StringIO()
    monkeypatch.setattr(sys, "stderr", output)
    setup_logging(*levels)
    handler_ids = set(logger._core.handlers)
    try:
        for module in (
            "mcmot.core.mcmot.telemetry.batch_log",
            "mcmot.core.mcmot.telemetry.state_sizes",
            "mcmot.core.mcmot.gallery_components.matching_diagnostics",
            "integration.pipeline.pipeline",
        ):
            named = logger.patch(lambda record, name=module: record.update(name=name))
            # loguru 以呼叫端的 __name__ 過濾，所以在同名的 namespace 裡呼叫。
            for level in ("debug", "info", "warning"):
                exec(f"log.{level}('{module.rsplit('.', 1)[-1]}-{level}')", {"__name__": module, "log": named})
    finally:
        _remove_handlers(handler_ids)
    return output.getvalue()


def test_mcmot_info_is_hidden_by_default_but_warnings_and_periodic_sizes_stay(monkeypatch):
    rendered = _render(monkeypatch, "INFO")

    assert "batch_log-info" not in rendered
    assert "batch_log-warning" in rendered
    assert "state_sizes-info" in rendered
    # 診斷表格另有自己的開關（MCMOT_MATCHING_DIAGNOSTICS），開啟時不可被擋掉。
    assert "matching_diagnostics-info" in rendered
    assert "pipeline-info" in rendered
    assert "-debug" not in rendered


def test_mcmot_log_level_shows_per_object_results(monkeypatch):
    rendered = _render(monkeypatch, "INFO", "INFO")

    assert "batch_log-info" in rendered
    assert "batch_log-debug" not in rendered


def test_mcmot_log_level_cannot_go_below_the_global_level(monkeypatch):
    rendered = _render(monkeypatch, "WARNING", "DEBUG")

    assert "batch_log-info" not in rendered
    assert "batch_log-warning" in rendered


def test_invalid_mcmot_log_level_falls_back_to_warning(monkeypatch):
    rendered = _render(monkeypatch, "INFO", "verbose")

    assert "batch_log-info" not in rendered
    assert "batch_log-warning" in rendered
