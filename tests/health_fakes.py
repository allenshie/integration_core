"""健康記錄測試共用的假物件：記錄 recorder 呼叫的假 HealthMonitor。"""
from __future__ import annotations

import logging
from typing import Any

from smart_workflow import HealthRuntime, MonitoringClient, TaskContext


class FakeRecorder:
    def __init__(self, node_id: str) -> None:
        self.node_id = node_id
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.metrics: dict[str, Any] = {}

    def record_start(self) -> None:
        self.calls.append(("start", ()))

    def record_success(self) -> None:
        self.calls.append(("success", ()))

    def record_skip(self) -> None:
        self.calls.append(("skip", ()))

    def record_error(self, reason: str, message: str | None = None) -> None:
        self.calls.append(("error", (reason, message)))

    def set_fatal(self, reason: str, message: str | None = None) -> None:
        self.calls.append(("fatal", (reason, message)))

    def set_metric(self, name: str, value: Any) -> None:
        self.metrics[name] = value

    @property
    def outcomes(self) -> list[str]:
        """不含 start 的結果序列。"""
        return [name for name, _ in self.calls if name != "start"]

    def last(self, name: str) -> tuple[Any, ...]:
        for call_name, args in reversed(self.calls):
            if call_name == name:
                return args
        raise AssertionError(f"{self.node_id} 沒有 {name} 記錄")


class FakeMonitor:
    """只提供 HealthRuntime 需要的 recorder()；任何節點都存在。"""

    def __init__(self) -> None:
        self.recorders: dict[str, FakeRecorder] = {}

    def recorder(self, node_id: str) -> FakeRecorder:
        return self.recorders.setdefault(node_id, FakeRecorder(node_id))


def health_context(config: Any, resources: dict[str, Any] | None = None, **runtime_kwargs: Any):
    monitor = FakeMonitor()
    health = HealthRuntime(monitor, **runtime_kwargs)
    context = TaskContext(
        logger=logging.getLogger("health-test"),
        config=config,
        monitor=MonitoringClient(),
        resources=dict(resources or {}),
        health=health,
    )
    return context, monitor
