"""
V5 Alert Manager - 实时告警管理器
==================================
提供连续亏损告警、异常行为通知、系统健康检查。

用法:
    from engine.alert_manager import alert_manager
    alert_manager.on_trade_result(coin, pnl_r, side)
    alert_manager.check_health() -> list[str]
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

logger = logging.getLogger("alert_manager")
logger.setLevel(logging.INFO)

# 可配置阈值
CONSECUTIVE_LOSS_ALERT = int(os.environ.get("V5_ALERT_CONSECUTIVE_LOSS", "5") or 5)
MAX_DD_PCT_ALERT = float(os.environ.get("V5_ALERT_MAX_DD_PCT", "12.0") or 12.0)
MIN_TRADES_PER_HOUR = int(os.environ.get("V5_ALERT_MIN_TRADES_PER_HOUR", "0") or 0)
ABNORMAL_OMEGA_ALERT = float(os.environ.get("V5_ALERT_ABNORMAL_OMEGA", "8.0") or 8.0)


@dataclass
class CoinState:
    """单个币种的运行时状态追踪"""
    coin: str
    consec_losses: int = 0          # 当前连续亏损
    max_consec_losses: int = 0       # 历史最大连续亏损
    total_trades: int = 0
    wins: int = 0
    losses: int = 0
    total_pnl_r: float = 0.0
    recent_pnl: deque[float] = field(default_factory=lambda: deque(maxlen=100))
    recent_omega: deque[float] = field(default_factory=lambda: deque(maxlen=100))
    last_trade_ts: float = 0.0
    hourly_trades: deque[float] = field(default_factory=lambda: deque(maxlen=60))
    alerts: list[dict] = field(default_factory=list)

    @property
    def win_rate(self) -> float:
        n = self.wins + self.losses
        return self.wins / n if n > 0 else 0.0

    @property
    def recent_win_rate(self) -> float:
        if not self.recent_pnl:
            return 0.0
        wins = sum(1 for r in self.recent_pnl if r > 0)
        return wins / len(self.recent_pnl)


class AlertManager:
    """
    告警管理器 - 单例模式
    
    追踪每个币种的交易状态，在触发阈值时产生告警。
    告警可通过 logging 输出，也可通过回调函数推送。
    """

    _instance: Optional["AlertManager"] = None

    def __init__(self) -> None:
        self.coins: dict[str, CoinState] = defaultdict(
            lambda: CoinState(coin="unknown")
        )
        self._alert_callbacks: list = []
        self._start_ts: float = time.time()
        self._last_health_check: float = 0.0
        self._alert_log_path: Path | None = None
        
        # 初始化告警日志路径
        try:
            from engine.v5_state_dir import resolve_v5_state_dir
            st_dir = resolve_v5_state_dir()
            self._alert_log_path = st_dir / "alerts.jsonl"
            self._alert_log_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            self._alert_log_path = Path("./shared/vault/stargold/alerts.jsonl")
            self._alert_log_path.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def get_instance(cls) -> "AlertManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def register_callback(self, callback) -> None:
        """注册告警回调函数 (用于推送至外部, 如飞书/Telegram)"""
        self._alert_callbacks.append(callback)

    def on_trade_result(
        self,
        coin: str,
        pnl_r: float,
        side: str,
        omega: float = 0.0,
        exit_reason: str = "",
    ) -> None:
        """
        记录一笔交易结果并检查是否需要告警
        
        参数:
            coin: 币种
            pnl_r: R-multiple 收益
            side: LONG/SHORT
            omega: 入场时Omega值
            exit_reason: 出场原因
        """
        state = self.coins[coin.upper()]
        state.coin = coin.upper()
        state.total_trades += 1
        state.total_pnl_r += pnl_r
        state.recent_pnl.append(pnl_r)
        state.last_trade_ts = time.time()
        state.hourly_trades.append(time.time())

        if omega > 0 and not (omega != omega):  # not NaN
            state.recent_omega.append(omega)

        if pnl_r > 0:
            state.wins += 1
            state.consec_losses = 0
        else:
            state.losses += 1
            state.consec_losses += 1
            if state.consec_losses > state.max_consec_losses:
                state.max_consec_losses = state.consec_losses

        # === 告警检查 ===

        # 1. 连续亏损告警
        if state.consec_losses >= CONSECUTIVE_LOSS_ALERT:
            msg = (
                f"[ALERT] {coin} 连续亏损 {state.consec_losses} 笔 "
                f"(阈值={CONSECUTIVE_LOSS_ALERT}) | "
                f"总交易={state.total_trades} 胜率={state.win_rate:.1%} "
                f"最近胜率={state.recent_win_rate:.1%}"
            )
            self._emit_alert(coin, "CONSECUTIVE_LOSS", msg)

        # 2. 异常Omega告警
        if omega >= ABNORMAL_OMEGA_ALERT:
            msg = (
                f"[ALERT] {coin} 异常高Omega {omega:.2f} "
                f"(阈值={ABNORMAL_OMEGA_ALERT}) | side={side}"
            )
            self._emit_alert(coin, "ABNORMAL_OMEGA", msg)

        # 3. 亏损出场告警 (逻辑失效/时间衰减)
        if pnl_r < -0.5 and exit_reason in ("logic_kill", "time_decay", "ghost_guard"):
            msg = (
                f"[ALERT] {coin} 大额亏损出场 R={pnl_r:.2f} | "
                f"原因={exit_reason} | side={side}"
            )
            self._emit_alert(coin, "LARGE_LOSS", msg)

    def on_omega_update(self, coin: str, omega: float) -> None:
        """更新Omega值追踪 (不触发告警, 仅用于健康检查)"""
        if omega > 0 and not (omega != omega):
            state = self.coins[coin.upper()]
            state.coin = coin.upper()
            state.recent_omega.append(omega)

    def check_health(self) -> list[str]:
        """
        系统健康检查 - 每60秒调用一次
        
        返回: 当前活跃告警列表
        """
        now = time.time()
        if now - self._last_health_check < 60.0:
            return []
        self._last_health_check = now

        alerts: list[str] = []
        uptime_hours = (now - self._start_ts) / 3600.0

        for coin, state in self.coins.items():
            if state.total_trades == 0:
                continue

            # 检查最近1小时交易频率
            if MIN_TRADES_PER_HOUR > 0 and state.last_trade_ts > 0:
                recent_hour = sum(
                    1 for t in state.hourly_trades
                    if now - t < 3600.0
                )
                if recent_hour < MIN_TRADES_PER_HOUR and uptime_hours > 1:
                    msg = (
                        f"[HEALTH] {coin} 近1小时仅 {recent_hour} 笔交易 "
                        f"(阈值={MIN_TRADES_PER_HOUR}) | 总交易={state.total_trades}"
                    )
                    alerts.append(msg)

            # 检查回撤 (基于R的估算)
            if state.recent_pnl:
                equity = 0.0
                peak = 0.0
                max_dd = 0.0
                for r in state.recent_pnl:
                    equity += r
                    if equity > peak:
                        peak = equity
                    dd = peak - equity
                    if dd > max_dd:
                        max_dd = dd
                dd_pct = max_dd * 0.05 * 100  # 估算DD%
                if dd_pct >= MAX_DD_PCT_ALERT:
                    msg = (
                        f"[HEALTH] {coin} 近100笔估算回撤 {dd_pct:.1f}% "
                        f"(阈值={MAX_DD_PCT_ALERT}%) | 建议暂停该币种"
                    )
                    alerts.append(msg)

        return alerts

    def _emit_alert(self, coin: str, alert_type: str, message: str) -> None:
        """发出告警 - 记录日志 + 写告警文件 + 回调"""
        logger.warning(message)

        # 记录到币种状态
        state = self.coins[coin.upper()]
        alert_record = {
            "ts": int(time.time() * 1000),
            "coin": coin.upper(),
            "alert_type": alert_type,
            "message": message,
        }
        state.alerts.append(alert_record)

        # 写告警日志文件
        try:
            if self._alert_log_path:
                with open(self._alert_log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(alert_record, ensure_ascii=False) + "\n")
        except Exception:
            pass

        # 调用回调
        for cb in self._alert_callbacks:
            try:
                cb(alert_record)
            except Exception:
                pass

    def get_state_summary(self) -> dict:
        """返回所有币种的运行状态摘要"""
        summary = {}
        for coin, state in self.coins.items():
            if state.total_trades == 0:
                continue
            summary[coin] = {
                "total_trades": state.total_trades,
                "win_rate": round(state.win_rate * 100, 1),
                "recent_win_rate": round(state.recent_win_rate * 100, 1),
                "consec_losses": state.consec_losses,
                "total_pnl_r": round(state.total_pnl_r, 2),
                "alerts_count": len(state.alerts),
            }
        return summary


# 全局单例
alert_manager = AlertManager.get_instance()
