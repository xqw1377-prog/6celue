"""
V5 Learning Loop — 交易学习与自适应调参
========================================
从 APT OS 借鉴: 根据历史交易结果自动调整入场/出场参数。

核心功能:
1. 追踪每个(omega_range, coin)组合的表现
2. 根据胜率/盈亏自动微调 omega_low 和 edge_threshold
3. 分析不同退出原因的表现, 给出优化建议
4. 状态持久化, 重启后继续学习

用法:
    from engine.learning_loop import learning_loop
    learning_loop.on_trade_result(coin, pnl_r, omega_low, omega_high, edge_thr, exit_reason, ...)
    adjustments = learning_loop.get_adjustments(coin, omega_low, edge_thr)
"""

from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional
from statistics import mean, stdev


@dataclass
class BucketStats:
    """参数区间的交易统计"""
    key: str  # 标识 (coin|omega_low|edge|exit_reason)
    count: int = 0
    wins: int = 0
    total_pnl_r: float = 0.0
    pnl_r_list: list[float] = field(default_factory=list)
    
    @property
    def win_rate(self) -> float:
        return self.wins / self.count if self.count > 0 else 0.0
    
    @property
    def avg_pnl_r(self) -> float:
        return self.total_pnl_r / self.count if self.count > 0 else 0.0
    
    def update(self, pnl_r: float, is_win: bool) -> None:
        self.count += 1
        if is_win:
            self.wins += 1
        self.total_pnl_r += pnl_r
        self.pnl_r_list.append(pnl_r)
        # 只保留最近100笔
        if len(self.pnl_r_list) > 100:
            self.pnl_r_list = self.pnl_r_list[-100:]
    
    def to_dict(self) -> dict:
        return {
            "count": self.count,
            "win_rate": round(self.win_rate, 3),
            "avg_pnl_r": round(self.avg_pnl_r, 4),
            "pnl_std": round(stdev(self.pnl_r_list), 4) if len(self.pnl_r_list) > 1 else 0.0,
        }


@dataclass
class CoinConfigState:
    """
    单个币种的自适应状态
    
    omega_low 和 edge_thr 会根据历史表现自动微调。
    调整幅度受 max_adjust_pct 限制防止过度优化。
    """
    coin: str
    omega_low_base: float = 1.0
    edge_thr_base: float = 0.005
    omega_low_adj: float = 0.0  # 累计调整量
    edge_thr_adj: float = 0.0   # 累计调整量
    max_adj_pct: float = 0.20   # 最大调整幅度 ±20%
    trades: int = 0
    wins: int = 0
    total_pnl_r: float = 0.0
    
    # 最近10笔的连续结果, 用于检测连续亏损
    recent_results: list[bool] = field(default_factory=list)
    
    @property
    def win_rate(self) -> float:
        return self.wins / self.trades if self.trades > 0 else 0.0
    
    @property
    def effective_omega_low(self) -> float:
        return self.omega_low_base * (1.0 + self.omega_low_adj)
    
    @property
    def effective_edge_thr(self) -> float:
        return self.edge_thr_base * (1.0 + self.edge_thr_adj)
    
    @property
    def consec_losses(self) -> int:
        count = 0
        for r in reversed(self.recent_results):
            if not r:
                count += 1
            else:
                break
        return count
    
    def record_trade(self, pnl_r: float) -> None:
        is_win = pnl_r > 0
        self.trades += 1
        if is_win:
            self.wins += 1
        self.total_pnl_r += pnl_r
        self.recent_results.append(is_win)
        if len(self.recent_results) > 10:
            self.recent_results = self.recent_results[-10:]
        
        # 自适应调整逻辑
        if self.trades >= 5:
            # 连续亏损 >= 3 → 提高 omega_low 过滤噪声
            if self.consec_losses >= 3:
                self.omega_low_adj = max(-self.max_adj_pct, 
                    min(self.max_adj_pct, self.omega_low_adj + 0.03))
            
            # 胜率 > 80% 且交易足够 → 可以降低 omega_low 获取更多信号
            if self.trades >= 10 and self.win_rate > 0.80:
                self.omega_low_adj = max(-self.max_adj_pct,
                    min(self.max_adj_pct, self.omega_low_adj - 0.02))
            
            # 平均盈亏 < -0.5R → edge 可能太宽, 收紧
            recent_pnl = mean(self.recent_results) * 2 - 1  # rough estimate
            if self.total_pnl_r / self.trades < -0.3 and self.trades >= 8:
                self.edge_thr_adj = max(-self.max_adj_pct,
                    min(self.max_adj_pct, self.edge_thr_adj + 0.02))
    
    def to_dict(self) -> dict:
        return {
            "coin": self.coin,
            "trades": self.trades,
            "win_rate": round(self.win_rate, 3),
            "total_pnl_r": round(self.total_pnl_r, 4),
            "omega_low": round(self.effective_omega_low, 4),
            "edge_thr": round(self.effective_edge_thr, 4),
            "omega_adj": round(self.omega_low_adj, 4),
            "edge_adj": round(self.edge_thr_adj, 4),
            "consec_losses": self.consec_losses,
        }


class LearningLoop:
    """
    学习循环 - 单例模式
    
    追踪每个币种的交易表现, 自动微调参数。
    每笔交易结果触发一次状态更新。
    """

    _instance: Optional["LearningLoop"] = None

    def __init__(self, state_dir: Optional[str] = None):
        self.coins: dict[str, CoinConfigState] = {}
        self.global_stats = BucketStats(key="global")
        
        # 按退出原因统计
        self.by_reason: dict[str, BucketStats] = {}
        
        # 按Omega区间统计
        self.by_omega_range: dict[str, BucketStats] = {}
        
        # 状态文件路径
        if state_dir:
            self.state_path = Path(state_dir) / "learning_loop_state_live.json"
        else:
            try:
                from engine.v5_state_dir import resolve_v5_state_dir
                st_dir = resolve_v5_state_dir()
                self.state_path = st_dir / "learning_loop_state_live.json"
            except Exception:
                self.state_path = Path("./shared/vault/stargold/learning_loop_state_live.json")
        
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self._load_state()

    @classmethod
    def get_instance(cls) -> "LearningLoop":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def on_trade_result(
        self,
        coin: str,
        pnl_r: float,
        exit_reason: str,
        omega_low: float = 0.0,
        omega_high: float = 0.0,
        edge_thr: float = 0.0,
        omega: float = 0.0,
        source: str = "replay",
    ) -> None:
        """
        记录一笔交易结果并触发自适应。
        只吃 source=live，避免回测/影子重放污染调参。
        """
        src = str(source or "replay").strip().lower()
        if src != "live":
            return
        is_win = pnl_r > 0
        
        # 全局统计
        self.global_stats.update(pnl_r, is_win)
        
        # 币种统计
        coin_u = coin.upper()
        if coin_u not in self.coins:
            self.coins[coin_u] = CoinConfigState(
                coin=coin_u,
                omega_low_base=omega_low or 1.0,
                edge_thr_base=edge_thr or 0.005,
            )
        self.coins[coin_u].record_trade(pnl_r)
        
        # 按退出原因统计
        reason = str(exit_reason or "UNKNOWN")
        if reason not in self.by_reason:
            self.by_reason[reason] = BucketStats(key=reason)
        self.by_reason[reason].update(pnl_r, is_win)
        
        # 按Omega区间统计
        if omega > 0 and not math.isnan(omega):
            if omega < 0.8:
                bucket = "omega<0.8"
            elif omega < 1.5:
                bucket = "omega_0.8-1.5"
            elif omega < 3.0:
                bucket = "omega_1.5-3.0"
            else:
                bucket = "omega>3.0"
            if bucket not in self.by_omega_range:
                self.by_omega_range[bucket] = BucketStats(key=bucket)
            self.by_omega_range[bucket].update(pnl_r, is_win)
        
        # 每10笔交易保存一次状态
        if self.global_stats.count % 10 == 0:
            self._save_state()

    def get_adjustments(self, coin: str) -> dict:
        """
        获取币种的自适应参数调整建议
        
        返回:
        {
            "omega_low_mult": 1.05,  # omega_low 乘数
            "edge_thr_mult": 0.98,   # edge_thr 乘数
            "consec_losses": 2,
            "effective_omega_low": 0.84,
        }
        """
        coin_u = coin.upper()
        if coin_u not in self.coins:
            return {
                "omega_low_mult": 1.0,
                "edge_thr_mult": 1.0,
                "consec_losses": 0,
            }
        
        state = self.coins[coin_u]
        return {
            "omega_low_mult": 1.0 + state.omega_low_adj,
            "edge_thr_mult": 1.0 + state.edge_thr_adj,
            "consec_losses": state.consec_losses,
            "effective_omega_low": state.effective_omega_low,
            "effective_edge_thr": state.effective_edge_thr,
            "win_rate": state.win_rate,
            "total_trades": state.trades,
        }

    def get_summary(self) -> dict:
        """获取学习循环的完整状态摘要"""
        # 找出最佳/最差的退出原因
        sorted_reasons = sorted(
            self.by_reason.items(),
            key=lambda x: x[1].win_rate,
        )
        best_reason = sorted_reasons[-1] if sorted_reasons else None
        worst_reason = sorted_reasons[0] if sorted_reasons else None
        
        # 找出最佳Omega区间
        sorted_omega = sorted(
            self.by_omega_range.items(),
            key=lambda x: x[1].win_rate,
            reverse=True,
        )
        
        return {
            "global": self.global_stats.to_dict(),
            "coins": {
                k: v.to_dict() for k, v in sorted(
                    self.coins.items(),
                    key=lambda x: x[1].trades,
                    reverse=True
                )[:20]
            },
            "best_exit_reason": {
                "reason": best_reason[0],
                "stats": best_reason[1].to_dict(),
            } if best_reason and best_reason[1].count >= 3 else None,
            "worst_exit_reason": {
                "reason": worst_reason[0],
                "stats": worst_reason[1].to_dict(),
            } if worst_reason and worst_reason[1].count >= 3 else None,
            "best_omega_range": {
                "range": sorted_omega[0][0],
                "stats": sorted_omega[0][1].to_dict(),
            } if sorted_omega and sorted_omega[0][1].count >= 3 else None,
        }

    def get_learning_feedback(self) -> list[str]:
        """生成可读的学习反馈建议"""
        suggestions = []
        
        # 检查各币种连续亏损
        for coin, state in self.coins.items():
            if state.consec_losses >= 3:
                suggestions.append(
                    f"[LEARN] {coin} 连续亏损 {state.consec_losses} 笔, "
                    f"omega_low 已上调 {(state.omega_low_adj):+.2%}"
                )
        
        # 检查最佳/最差退出原因
        if self.by_reason:
            sorted_reasons = sorted(
                self.by_reason.items(),
                key=lambda x: x[1].win_rate,
            )
            if sorted_reasons and sorted_reasons[0][1].count >= 5:
                worst = sorted_reasons[0]
                if worst[1].win_rate < 0.3:
                    suggestions.append(
                        f"[LEARN] 退出原因 '{worst[0]}' 胜率 {worst[1].win_rate:.0%} "
                        f"(count={worst[1].count}), 建议检查对应逻辑"
                    )
        
        # 整体建议
        if self.global_stats.count >= 20:
            if self.global_stats.win_rate < 0.70:
                suggestions.append(
                    f"[LEARN] 全局胜率 {self.global_stats.win_rate:.0%} "
                    f"(<70%), 建议收紧入场条件"
                )
        
        return suggestions

    def _load_state(self) -> None:
        """从文件恢复学习状态"""
        try:
            if self.state_path.exists():
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                for coin, raw in data.get("coins", {}).items():
                    state = CoinConfigState(
                        coin=coin,
                        omega_low_base=raw.get("omega_low_base", 1.0),
                        edge_thr_base=raw.get("edge_thr_base", 0.005),
                        omega_low_adj=raw.get("omega_low_adj", 0.0),
                        edge_thr_adj=raw.get("edge_thr_adj", 0.0),
                        trades=raw.get("trades", 0),
                        wins=raw.get("wins", 0),
                        total_pnl_r=raw.get("total_pnl_r", 0.0),
                        recent_results=raw.get("recent_results", []),
                    )
                    self.coins[coin] = state
        except Exception:
            pass

    def _save_state(self) -> None:
        """持久化学习状态"""
        try:
            payload = {
                "saved_at": time.time(),
                "coins": {
                    k: v.to_dict() for k, v in self.coins.items()
                },
            }
            self.state_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass


# 全局单例
learning_loop = LearningLoop.get_instance()
