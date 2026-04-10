"""
健康检查模块 — 12币种交易系统可观测性

功能:
- 每币种心跳检测 (最后活动时间)
- WebSocket连接状态监控
- 进程/端口存活检查
- 异常静默检测 (超过N秒无更新 → 告警)
- 健康状态写入磁盘供看板读取
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

HEALTH_STATE_PATH = Path("data/dashboard_state/health.json")

# 超过这个时间没有收到K线更新，视为"掉线"
STALE_THRESHOLD_S = 300.0  # 5分钟 (3分钟K线 + 2分钟缓冲)


@dataclass
class SymbolHealth:
    """单个币种的健康状态。"""
    symbol: str = ""
    is_alive: bool = False
    last_kline_ts: float = 0.0      # 最后一根K线时间戳
    last_heartbeat_ts: float = 0.0  # 最后一次心跳时间戳
    kline_count: int = 0            # 收到的K线总数
    error_count: int = 0            # 错误计数
    last_error: str = ""            # 最后一个错误
    ws_connected: bool = False      # WebSocket是否连接
    latency_ms: float = 0.0        # 最近一次K线延迟(ms)


@dataclass
class SystemHealth:
    """系统级健康状态。"""
    symbols: dict[str, SymbolHealth] = field(default_factory=dict)
    ws_connected: bool = False
    engine_started_at: float = 0.0
    last_check_ts: float = 0.0
    total_errors: int = 0
    stale_symbols: list[str] = field(default_factory=list)
    dashboard_port: int = 8501
    ranking_port: int = 5183


class HealthMonitor:
    """
    健康监控器 — 集成到heartbeat循环中。

    用法:
        monitor = HealthMonitor(symbols)
        # 在heartbeat中:
        monitor.record_kline(symbol, bar_ts)
        monitor.record_heartbeat(symbol)
        monitor.record_error(symbol, error_msg)
        # 定期检查:
        health = monitor.check()
        monitor.flush()  # 写入磁盘
    """

    def __init__(self, symbols: list[str]) -> None:
        self._health = SystemHealth(engine_started_at=time.time())
        for sym in symbols:
            self._health.symbols[sym] = SymbolHealth(symbol=sym)
        HEALTH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)

    def record_kline(self, symbol: str, bar_ts: float) -> None:
        """记录收到一根K线。"""
        sh = self._health.symbols.get(symbol)
        if not sh:
            return
        now = time.time()
        sh.last_kline_ts = now
        sh.kline_count += 1
        sh.is_alive = True
        # 计算延迟: 当前时间 - K线时间戳
        if bar_ts > 0:
            sh.latency_ms = max(0, (now - bar_ts / 1000) * 1000)

    def record_heartbeat(self, symbol: str) -> None:
        """记录心跳。"""
        sh = self._health.symbols.get(symbol)
        if sh:
            sh.last_heartbeat_ts = time.time()

    def record_error(self, symbol: str, error_msg: str) -> None:
        """记录错误。"""
        sh = self._health.symbols.get(symbol)
        if sh:
            sh.error_count += 1
            sh.last_error = str(error_msg)[:200]
        self._health.total_errors += 1

    def set_ws_connected(self, connected: bool) -> None:
        """设置WebSocket连接状态。"""
        self._health.ws_connected = connected
        for sh in self._health.symbols.values():
            sh.ws_connected = connected

    def check(self) -> SystemHealth:
        """执行健康检查，返回当前状态。"""
        now = time.time()
        self._health.last_check_ts = now
        self._health.stale_symbols = []

        for sym, sh in self._health.symbols.items():
            # 检查是否掉线
            if sh.last_kline_ts > 0:
                age = now - sh.last_kline_ts
                if age > STALE_THRESHOLD_S:
                    sh.is_alive = False
                    self._health.stale_symbols.append(sym)
                else:
                    sh.is_alive = True
            else:
                # 从未收到过K线
                if now - self._health.engine_started_at > STALE_THRESHOLD_S:
                    sh.is_alive = False
                    self._health.stale_symbols.append(sym)

        if self._health.stale_symbols:
            logger.warning(
                "[HealthMonitor] %d symbols stale: %s",
                len(self._health.stale_symbols),
                ", ".join(self._health.stale_symbols),
            )

        return self._health

    def flush(self) -> None:
        """写入健康状态到磁盘。"""
        data = {
            "ws_connected": self._health.ws_connected,
            "engine_started_at": self._health.engine_started_at,
            "last_check_ts": self._health.last_check_ts,
            "total_errors": self._health.total_errors,
            "stale_symbols": self._health.stale_symbols,
            "dashboard_port": self._health.dashboard_port,
            "ranking_port": self._health.ranking_port,
            "symbols": {
                sym: asdict(sh)
                for sym, sh in self._health.symbols.items()
            },
        }
        try:
            import os
            tmp = HEALTH_STATE_PATH.with_suffix(".tmp")
            with open(tmp, "w") as f:
                json.dump(data, f)
            os.replace(tmp, HEALTH_STATE_PATH)
        except Exception as e:
            logger.error("[HealthMonitor] Failed to flush: %s", e)

    @property
    def stale_count(self) -> int:
        return len(self._health.stale_symbols)

    @property
    def all_alive(self) -> bool:
        return all(sh.is_alive for sh in self._health.symbols.values())

    def get_summary(self) -> dict[str, Any]:
        """获取简要健康摘要。"""
        alive = sum(1 for sh in self._health.symbols.values() if sh.is_alive)
        total = len(self._health.symbols)
        return {
            "alive": alive,
            "total": total,
            "ws_connected": self._health.ws_connected,
            "stale_symbols": self._health.stale_symbols,
            "total_errors": self._health.total_errors,
            "uptime_s": time.time() - self._health.engine_started_at,
        }
