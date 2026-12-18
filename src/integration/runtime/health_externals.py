"""外部節點：宣告、合併、登記，以及連線型的輪詢（見 docs/HEALTH.md「外部節點」）。

外部節點從呼叫端記錄「能不能使用對方」（smart-health-record 0.2.0）。用到它的節點在
``HealthNodeSpec.externals`` 宣告；對方無法使用時，節點顯示 ``waiting(external_unavailable)``，
不會另外轉紅。

- **連線型**（例如 MQTT broker）：``ConnectionPoller`` 每秒讀一次 messaging route 的
  ``is_connected``，結果改變時才呼叫 ``set_connected()``；讀到 None（無法判斷）時不更新。
- **請求型**（例如 HTTP API）：呼叫端用 ``health_external()`` 取得 recorder，自己記錄每次請求的結果。
"""
from __future__ import annotations

import dataclasses
import threading
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

from loguru import logger

LOGGER = logger.bind(component=__name__)

MODE_REQUEST = "request"
MODE_CONNECTION = "connection"
MQTT_EXTERNAL = "mqtt"
MQTT_LABEL = "MQTT broker"
MESSAGING_CLIENT_RESOURCE = "messaging_client"
DISCONNECTED_REASON = "disconnected"
POLL_INTERVAL_S = 1.0


@dataclass(frozen=True)
class HealthExternalSpec:
    """節點用到的外部服務。

    ``failure_threshold``、``probe_idle_s`` 只用於請求型（``probe_idle_s`` 為 None 時不探測）；
    ``route`` 只用於連線型：輪詢這個 messaging route 的 ``is_connected``。同一個外部節點可以由
    多個 route 共用（例如所有 mqtt route 共用一條 broker 連線），任一個斷線即視為斷線。
    """

    external_id: str
    label: str
    kind: str
    mode: str = MODE_REQUEST
    failure_threshold: int = 3
    probe_idle_s: float | None = None
    route: str | None = None


@dataclass(frozen=True)
class ResolvedExternal:
    """要登記的外部節點：同 id 只一份（``spec.route`` 為 None），``routes`` 是連線型要輪詢的 route。"""

    spec: HealthExternalSpec
    routes: tuple[str, ...] = ()


def mqtt_external(route: str) -> HealthExternalSpec:
    """所有 mqtt route 共用同一個 messaging client，也就是同一條 broker 連線，所以只有一個 ``mqtt``。"""
    return HealthExternalSpec(MQTT_EXTERNAL, MQTT_LABEL, "mqtt", mode=MODE_CONNECTION, route=route)


def uses_mqtt(section: Any) -> bool:
    """設定區段（例如 ``config.edge_events``）的 backend 是否為 mqtt；未設定時和 messaging client 一樣視為 mqtt。"""
    backend = getattr(section, "backend", None) or "mqtt"
    return str(backend).strip().lower() == "mqtt"


def resolve_externals(specs: Iterable[HealthExternalSpec]) -> list[ResolvedExternal]:
    """依第一次出現的順序合併；同 id 的定義（route 以外）不同時啟動失敗。"""
    definitions: dict[str, HealthExternalSpec] = {}
    routes: dict[str, list[str]] = {}
    for spec in specs:
        definition = dataclasses.replace(spec, route=None)
        existing = definitions.get(spec.external_id)
        if existing is None:
            definitions[spec.external_id] = definition
            routes[spec.external_id] = []
        elif existing != definition:
            raise RuntimeError(
                f"外部節點 {spec.external_id} 的定義和先前的不同：{existing} != {definition}"
            )
        if spec.mode == MODE_CONNECTION and spec.route and spec.route not in routes[spec.external_id]:
            routes[spec.external_id].append(spec.route)
    return [ResolvedExternal(definition, tuple(routes[ext_id])) for ext_id, definition in definitions.items()]


def register_externals(monitor: Any, externals: Iterable[ResolvedExternal]) -> None:
    """在 ``start()`` 之前把外部節點登記到 HealthMonitor；參數不合法時 smart_health 拋 ValueError。"""
    for item in externals:
        spec = item.spec
        monitor.add_external(
            spec.external_id,
            spec.label,
            kind=spec.kind,
            mode=spec.mode,
            failure_threshold=spec.failure_threshold,
            probe_idle_s=spec.probe_idle_s,
        )


class NoopExternal:
    """沒有監控、或外部節點不存在時使用：記錄方法什麼都不做，``next_probe_in_s()`` 回 None（不探測）。"""

    def record_success(self) -> None:
        return None

    def record_failure(self, reason: str, message: Optional[str] = None) -> None:
        return None

    def record_probe_success(self) -> None:
        return None

    def next_probe_in_s(self) -> Optional[float]:
        return None

    def set_connected(self, connected: bool, reason: str = DISCONNECTED_REASON, message: Optional[str] = None) -> None:
        return None

    def set_metric(self, name: str, value: Any) -> None:
        return None


_NOOP_EXTERNAL = NoopExternal()


def health_external(context: Any, external_id: str) -> Any:
    """取得外部節點的 recorder；沒有監控、外部節點不存在或任何錯誤時回傳 no-op。"""
    monitor = getattr(getattr(context, "health", None), "monitor", None)
    lookup = getattr(monitor, "external", None)
    if not callable(lookup):
        return _NOOP_EXTERNAL
    try:
        return lookup(external_id)
    except Exception:  # noqa: BLE001 - 健康記錄不能影響業務
        return _NOOP_EXTERNAL


def _combine(values: Sequence[Any]) -> bool | None:
    """任一 route 為 False 即為斷線；否則有 True 為連上；都無法判斷時為 None。"""
    flags = [value for value in values if isinstance(value, bool)]
    if not flags:
        return None
    return all(flags)


class ConnectionPoller:
    """連線型外部節點的輪詢：獨立的背景執行緒，每秒讀一次連線狀態，改變時才記錄。

    放在獨立執行緒而不是主迴圈：主迴圈卡住或在退避時，broker 的狀態仍會更新。
    ``is_connected`` 只讀 MQTT client 的狀態，不做 I/O，不會阻塞。
    """

    def __init__(
        self,
        context: Any,
        monitor: Any,
        externals: Iterable[ResolvedExternal],
        *,
        interval_s: float = POLL_INTERVAL_S,
    ) -> None:
        self._context = context
        self._monitor = monitor
        self._targets = [
            (item.spec.external_id, item.routes)
            for item in externals
            if item.spec.mode == MODE_CONNECTION and item.routes
        ]
        self._interval_s = interval_s
        self._last: dict[str, bool] = {}
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def has_targets(self) -> bool:
        return bool(self._targets)

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> None:
        if not self._targets or self._thread is not None:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="health-externals", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=self._interval_s + 1.0)

    def poll_once(self) -> None:
        client = self._client()
        if client is None:
            return
        for external_id, routes in self._targets:
            value = _combine([self._read(client, route) for route in routes])
            if value is None or self._last.get(external_id) == value:
                continue
            try:
                recorder = self._monitor.external(external_id)
                if value:
                    recorder.set_connected(True)
                else:
                    recorder.set_connected(False, DISCONNECTED_REASON)
            except Exception:  # noqa: BLE001 - 記錄失敗下一輪再試
                LOGGER.debug(f"外部節點 {external_id} 的連線狀態記錄失敗")
                continue
            self._last[external_id] = value

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.poll_once()
            except Exception:  # noqa: BLE001 - 輪詢執行緒不能結束
                LOGGER.debug("外部節點的連線狀態輪詢失敗")
            self._stop_event.wait(self._interval_s)

    def _client(self) -> Any:
        get_resource = getattr(self._context, "get_resource", None)
        if not callable(get_resource):
            return None
        try:
            return get_resource(MESSAGING_CLIENT_RESOURCE)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _read(client: Any, route: str) -> Any:
        check = getattr(client, "is_connected", None)
        if not callable(check):
            return None
        try:
            return check(route)
        except Exception:  # noqa: BLE001 - 讀取失敗視為無法判斷
            return None


__all__ = [
    "MODE_CONNECTION",
    "MODE_REQUEST",
    "MQTT_EXTERNAL",
    "ConnectionPoller",
    "HealthExternalSpec",
    "NoopExternal",
    "ResolvedExternal",
    "health_external",
    "mqtt_external",
    "register_externals",
    "resolve_externals",
    "uses_mqtt",
]
