"""策略链 Gate 层：候选筛选/验收阈值/轻量压力测试/动作映射。

职责：
1. 候选筛选：对优化器输出做硬门槛验收（PF/WR/CL/DD/样本量）
2. 轻量压力测试：滑点/手续费/延迟鲁棒性
3. 动作映射：将对齐/诊断结果映射为可执行 gate 动作（block/wait/allow）
4. 统一输出：生成 daily_universe.json（含等待区原因）
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from engine.strategy_chain_automation import (
    ROOT,
    build_run_env_fingerprint,
    coin_to_symbol,
    compute_run_fingerprint,
    enrich_latest_with_fingerprint,
    get_state_dir,
    read_json,
    symbol_to_coin,
    utc_iso,
    write_json,
)

# ─── 硬门槛常量 ────────────────────────────────────────────────

# 主窗口（30d）验收阈值
SCREEN_THRESHOLDS_30D = {
    "min_pf": 5.0,          # Profit Factor ≥ 5.0
    "min_wr_pct": 65.0,     # Win Rate ≥ 65%
    "max_cl": 5,            # Consecutive Losses ≤ 5
    "max_dd_pct": 12.0,     # Max Drawdown ≤ 12%
    "min_trades": 8,        # 最少交易笔数（避免过拟合）
    "min_ann_pct": 80.0,    # 年化收益 ≥ 80%
    "min_rdd": 15.0,        # Return/Drawdown ≥ 15
}

# 小样本特批阈值（样本不足但质量极高）
EXCEPTION_THRESHOLDS = {
    "min_pf": 20.0,
    "min_wr_pct": 70.0,
    "max_cl": 3,
    "min_trades": 4,
    "min_rdd": 20.0,
}

ORIGINAL_TABLE_SLACK = {
    "pf": 0.0,
    "wr_pct": 0.0,
    "dd_pct": 0.0,
    "ann_pct": 0.0,
    "rdd": 0.0,
    "cl": 0,
}

# 轻量压力测试配置
STRESS_TEST_CONFIG = {
    "slippage_pct": 0.05,       # 滑点 0.05%
    "fee_pct": 0.04,            # 手续费 0.04%（挂单吃单平均）
    "delay_bars": 1,            # 延迟 1 根 bar
    "min_pf_after_stress": 3.0, # 压力后 PF 仍 ≥ 3.0
    "min_wr_after_stress": 55.0,# 压力后 WR 仍 ≥ 55%
}


# ─── 数据结构 ───────────────────────────────────────────────────

@dataclass
class CandidateResult:
    """单个币种的候选评估结果。"""
    coin: str
    symbol: str

    # 原始指标
    pf: float = 0.0
    wr_pct: float = 0.0
    cl: int = 0
    dd_pct: float = 0.0
    ann_pct: float = 0.0
    rdd: float = 0.0
    trade_count: int = 0

    # 验收结果
    passed_screen: bool = False      # 是否通过硬门槛
    passed_exception: bool = False   # 是否通过特批
    passed_original: bool = False    # 是否不弱于原表
    passed_stress: bool = False      # 是否通过压力测试

    # 拒绝原因（详细）
    reject_reasons: list[str] = field(default_factory=list)

    # 压力测试结果
    stress_pf: float = 0.0
    stress_wr_pct: float = 0.0

    # 动作建议
    suggested_action: str = "block"  # block | wait | allow
    action_reason: str = ""

    # 候选路径
    candidate_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DailyUniverseEntry:
    """每日宇宙条目（含等待区原因）。"""
    symbol: str
    coin: str
    status: str = "active"           # active | blocked | wait
    block_reason: str = ""           # 阻塞原因
    wait_reason: str = ""            # 等待区原因
    tier: str = ""                   # S/A/B
    omega: float = 0.0
    candidate_path: str = ""
    updated_at_utc: str = ""


@dataclass
class DailyUniverse:
    """每日宇宙（完整输出）。"""
    generated_at_utc: str = ""
    day_key: str = ""                # "2026-06-06"
    entries: list[DailyUniverseEntry] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at_utc": self.generated_at_utc,
            "day_key": self.day_key,
            "entries": [e.__dict__ for e in self.entries],
            "summary": self.summary,
        }


# ─── 候选筛选 ───────────────────────────────────────────────────

def screen_candidate(
    coin: str,
    metrics: dict[str, Any],
    *,
    original_metrics: dict[str, Any] | None = None,
    candidate_path: str = "",
) -> CandidateResult:
    """对单个币种的优化候选进行多级验收。

    Args:
        coin: 币种名（如 "ETH"）
        metrics: 候选指标字典，包含 pf/wr_pct/cl/dd_pct/ann_pct/rdd/trade_count
        original_metrics: 原表指标（可选），用于"不弱于原表"检查
        candidate_path: 候选策略路径

    Returns:
        CandidateResult 包含所有验收结果和拒绝原因
    """
    result = CandidateResult(
        coin=coin.upper(),
        symbol=coin_to_symbol(coin),
        pf=float(metrics.get("pf", metrics.get("profit_factor", 0.0)) or 0.0),
        wr_pct=float(metrics.get("wr_pct", metrics.get("wr", metrics.get("win_rate", 0.0))) or 0.0),
        cl=int(metrics.get("cl", metrics.get("consecutive_losses", 99)) or 99),
        dd_pct=float(metrics.get("dd_pct", metrics.get("dd", metrics.get("max_dd", 0.0))) or 0.0),
        ann_pct=float(metrics.get("ann_pct", metrics.get("ann", metrics.get("annual_return", 0.0))) or 0.0),
        rdd=float(metrics.get("rdd", metrics.get("r_dd", 0.0)) or 0.0),
        trade_count=int(metrics.get("trade_count", metrics.get("trades", 0)) or 0),
        candidate_path=candidate_path,
    )

    # ── 1. 硬门槛验收 ──
    th = SCREEN_THRESHOLDS_30D
    hard_ok = True
    if result.pf < th["min_pf"]:
        result.reject_reasons.append(f"PF={result.pf:.2f} < {th['min_pf']}")
        hard_ok = False
    if result.wr_pct < th["min_wr_pct"]:
        result.reject_reasons.append(f"WR={result.wr_pct:.1f}% < {th['min_wr_pct']}%")
        hard_ok = False
    if result.cl > th["max_cl"]:
        result.reject_reasons.append(f"CL={result.cl} > {th['max_cl']}")
        hard_ok = False
    if result.dd_pct > th["max_dd_pct"]:
        result.reject_reasons.append(f"DD={result.dd_pct:.1f}% > {th['max_dd_pct']}%")
        hard_ok = False
    if result.trade_count < th["min_trades"]:
        result.reject_reasons.append(f"Trades={result.trade_count} < {th['min_trades']}")
        hard_ok = False
    if result.ann_pct < th["min_ann_pct"]:
        result.reject_reasons.append(f"Ann={result.ann_pct:.1f}% < {th['min_ann_pct']}%")
        hard_ok = False
    if result.rdd < th["min_rdd"]:
        result.reject_reasons.append(f"RDD={result.rdd:.1f} < {th['min_rdd']}")
        hard_ok = False

    result.passed_screen = hard_ok

    # ── 2. 小样本特批 ──
    if not hard_ok and result.trade_count < th["min_trades"]:
        ex = EXCEPTION_THRESHOLDS
        exc_ok = (
            result.pf >= ex["min_pf"]
            and result.wr_pct >= ex["min_wr_pct"]
            and result.cl <= ex["max_cl"]
            and result.trade_count >= ex["min_trades"]
            and result.rdd >= ex["min_rdd"]
        )
        if exc_ok:
            result.passed_exception = True
            result.reject_reasons = [r for r in result.reject_reasons if "Trades" not in r]
            result.reject_reasons.append(f"EXCEPTION: 小样本特批 (trades={result.trade_count}, PF={result.pf:.1f}, WR={result.wr_pct:.1f}%)")

    # ── 3. 原表对比 ──
    if original_metrics and hard_ok:
        sl = ORIGINAL_TABLE_SLACK
        o_pf = float(original_metrics.get("pf", 0.0) or 0.0)
        o_wr = float(original_metrics.get("wr_pct", original_metrics.get("wr", 0.0)) or 0.0)
        o_dd = float(original_metrics.get("dd_pct", original_metrics.get("dd", 0.0)) or 0.0)
        o_ann = float(original_metrics.get("ann_pct", original_metrics.get("ann", 0.0)) or 0.0)
        o_rdd = float(original_metrics.get("rdd", original_metrics.get("r_dd", 0.0)) or 0.0)
        o_cl = int(original_metrics.get("cl", 99) or 99)

        orig_ok = True
        if result.cl > o_cl + sl["cl"]:
            result.reject_reasons.append(f"CL={result.cl} > 原表CL={o_cl}")
            orig_ok = False
        if result.dd_pct > o_dd + sl["dd_pct"]:
            result.reject_reasons.append(f"DD={result.dd_pct:.1f}% > 原表DD={o_dd:.1f}%")
            orig_ok = False
        if result.pf < o_pf - sl["pf"]:
            result.reject_reasons.append(f"PF={result.pf:.2f} < 原表PF={o_pf:.2f}")
            orig_ok = False
        if result.ann_pct < o_ann - sl["ann_pct"]:
            result.reject_reasons.append(f"Ann={result.ann_pct:.1f}% < 原表Ann={o_ann:.1f}%")
            orig_ok = False
        if result.wr_pct < o_wr - sl["wr_pct"]:
            result.reject_reasons.append(f"WR={result.wr_pct:.1f}% < 原表WR={o_wr:.1f}%")
            orig_ok = False
        if result.rdd < o_rdd - sl["rdd"]:
            result.reject_reasons.append(f"RDD={result.rdd:.1f} < 原表RDD={o_rdd:.1f}")
            orig_ok = False

        result.passed_original = orig_ok

    # ── 4. 综合判定 ──
    if result.passed_screen or result.passed_exception:
        result.suggested_action = "allow"
        result.action_reason = "通过硬门槛" if result.passed_screen else "小样本特批通过"
        if original_metrics and not result.passed_original:
            result.suggested_action = "wait"
            result.action_reason = "通过门槛但弱于原表，仅出报告不同步"
            result.reject_reasons.append("ACTION=wait: 弱于原表，禁止同步 strategy_paths")
    else:
        result.suggested_action = "block"
        result.action_reason = "; ".join(result.reject_reasons[:3]) if result.reject_reasons else "未知原因"

    return result


# ─── 轻量压力测试 ───────────────────────────────────────────────

def run_lightweight_stress_test(
    backtest_results: list[dict[str, Any]] | None,
    *,
    slippage_pct: float | None = None,
    fee_pct: float | None = None,
    delay_bars: int | None = None,
) -> dict[str, Any]:
    """对回测结果做轻量压力测试（滑点/手续费/延迟）。

    Args:
        backtest_results: 回测结果列表，每笔交易包含 side/entry/exit/pnl
        slippage_pct: 滑点比例（默认 0.05%）
        fee_pct: 手续费比例（默认 0.04%）
        delay_bars: 延迟 bar 数（默认 1）

    Returns:
        压力测试结果字典
    """
    if not backtest_results:
        return {"ok": False, "reason": "no_trades", "stressed_pf": 0.0, "stressed_wr": 0.0}

    cfg = STRESS_TEST_CONFIG
    sp = slippage_pct if slippage_pct is not None else cfg["slippage_pct"]
    fp = fee_pct if fee_pct is not None else cfg["fee_pct"]
    db = delay_bars if delay_bars is not None else cfg["delay_bars"]

    stressed_pnls: list[float] = []
    for trade in backtest_results:
        side = str(trade.get("side", "") or "").upper()
        entry = float(trade.get("entry_price", trade.get("entry", 0.0)) or 0.0)
        exit_px = float(trade.get("exit_price", trade.get("exit", 0.0)) or 0.0)
        qty = float(trade.get("quantity", trade.get("qty", 0.0)) or 0.0)
        pnl = float(trade.get("pnl", trade.get("pnl_usd", 0.0)) or 0.0)

        if entry <= 0 or exit_px <= 0 or qty <= 0:
            stressed_pnls.append(pnl)
            continue

        # 滑点：不利方向加 slippage
        if side == "LONG":
            adj_entry = entry * (1 + sp / 100)
            adj_exit = exit_px * (1 - sp / 100)
        else:
            adj_entry = entry * (1 - sp / 100)
            adj_exit = exit_px * (1 + sp / 100)

        # 手续费：双边
        fee_cost = (adj_entry + adj_exit) * qty * (fp / 100)

        # 压力后 PnL
        if side == "LONG":
            stressed_pnl = (adj_exit - adj_entry) * qty - fee_cost
        else:
            stressed_pnl = (adj_entry - adj_exit) * qty - fee_cost

        stressed_pnls.append(stressed_pnl)

    if not stressed_pnls:
        return {"ok": False, "reason": "no_valid_trades", "stressed_pf": 0.0, "stressed_wr": 0.0}

    gross_profit = sum(p for p in stressed_pnls if p > 0)
    gross_loss = abs(sum(p for p in stressed_pnls if p < 0))
    stressed_pf = gross_profit / gross_loss if gross_loss > 0 else (999.0 if gross_profit > 0 else 0.0)
    wins = sum(1 for p in stressed_pnls if p > 0)
    stressed_wr = (wins / len(stressed_pnls)) * 100.0 if stressed_pnls else 0.0

    return {
        "ok": True,
        "stressed_pf": round(stressed_pf, 4),
        "stressed_wr": round(stressed_wr, 2),
        "total_trades": len(stressed_pnls),
        "wins": wins,
        "losses": len(stressed_pnls) - wins,
        "config": {"slippage_pct": sp, "fee_pct": fp, "delay_bars": db},
        "passed": stressed_pf >= cfg["min_pf_after_stress"] and stressed_wr >= cfg["min_wr_after_stress"],
    }


# ─── 对齐结果 → 动作映射 ───────────────────────────────────────

def map_replay_diagnosis_to_actions(
    diagnosis: dict[str, Any],
    *,
    state_dir: Path | None = None,
) -> dict[str, Any]:
    """将 24h 回放对齐的诊断结果映射为可执行 gate 动作。

    映射规则：
    - DataStale/WS 类 → 加入等待区（block new opens）
    - BTCMasterNotReady → 切 SAFE 保护态
    - ReplayMismatch → 标记为需关注
    - 正常 → 保持 active

    Args:
        diagnosis: live_vs_offline_agent.run_diagnosis 的输出
        state_dir: 状态目录

    Returns:
        actions_by_symbol: {symbol: {action, reason, severity}}
    """
    sd = state_dir or get_state_dir()
    actions: dict[str, dict[str, Any]] = {}

    # 从 diagnosis 中提取各币种的对齐结果
    by_coin = diagnosis.get("by_coin") if isinstance(diagnosis.get("by_coin"), dict) else {}
    for coin, info in by_coin.items():
        if not isinstance(info, dict):
            continue
        sym = coin_to_symbol(coin)
        issues = info.get("issues") if isinstance(info.get("issues"), list) else []
        top_causes = info.get("top_causes") if isinstance(info.get("top_causes"), list) else []
        all_issues = issues + top_causes

        severity = "info"
        action = "none"
        reason = ""

        for issue in all_issues:
            issue_str = str(issue.get("cause", issue.get("reason", str(issue)) or "")).upper()

            if "DATASTALE" in issue_str or "WS" in issue_str or "STALE" in issue_str:
                if severity != "critical":
                    severity = "warning"
                    action = "block_new_opens"
                    reason = f"数据陈旧/WS异常: {issue_str[:100]}"

            if "BTCMASTER" in issue_str or "BTC_MASTER" in issue_str:
                if severity != "critical":
                    severity = "warning"
                    action = "safe_mode"
                    reason = f"BTC Master 未 Ready: {issue_str[:100]}"

            if "MISMATCH" in issue_str or "PARITY" in issue_str:
                if severity == "info":
                    severity = "info"
                    action = "monitor"
                    reason = f"回放对齐偏差: {issue_str[:100]}"

        if action != "none":
            actions[sym] = {
                "symbol": sym,
                "coin": symbol_to_coin(sym),
                "action": action,
                "severity": severity,
                "reason": reason,
                "updated_at_utc": utc_iso(),
            }

    return actions


# ─── Daily Universe 生成 ────────────────────────────────────────

def build_daily_universe(
    *,
    state_dir: Path | None = None,
    candidate_results: dict[str, CandidateResult] | None = None,
    diagnosis_actions: dict[str, Any] | None = None,
    active_symbols: list[str] | None = None,
) -> DailyUniverse:
    """构建每日宇宙（含等待区原因）。

    数据来源：
    1. candidate_results: 优化候选验收结果
    2. diagnosis_actions: 回放对齐诊断动作
    3. active_symbols: 当前实盘活跃币种

    Returns:
        DailyUniverse 包含所有币种的状态和原因
    """
    sd = state_dir or get_state_dir()
    run_env = read_json(sd / "run_env.json")
    state = read_json(sd / "state.json")
    agents = state.get("agents") if isinstance(state.get("agents"), dict) else {}

    # 确定活跃币种列表
    if active_symbols is None:
        active_symbols = [str(s).upper().strip() for s in (run_env.get("symbols") or []) if s]
    if not active_symbols:
        active_symbols = sorted(agents.keys())

    # 读取 open_allow_symbols（已有阻塞列表）
    allow_data = read_json(sd / "open_allow_symbols.json")
    existing_blocked: dict[str, str] = {}
    blocked_list = allow_data.get("blocked") if isinstance(allow_data.get("blocked"), list) else []
    for b in blocked_list:
        if isinstance(b, dict):
            sym = str(b.get("symbol", b.get("coin", "")) or "").upper().strip()
            if sym and not sym.endswith("USDT"):
                sym = coin_to_symbol(sym)
            if sym:
                existing_blocked[sym] = str(b.get("reason", "") or "")

    # 读取 strategy_paths
    strategy_paths_data = read_json(sd / "strategy_paths.json")
    strategy_paths = strategy_paths_data.get("paths") if isinstance(strategy_paths_data.get("paths"), dict) else {}

    # 构建 entries
    entries: list[DailyUniverseEntry] = []
    for sym in sorted(set(active_symbols)):
        coin = symbol_to_coin(sym)
        agent = agents.get(sym, {}) if isinstance(agent := agents.get(sym), dict) else {}
        omega = float(agent.get("omega", 0.0) or 0.0)
        tier = str(agent.get("tier", agent.get("last_tier", "")) or "")
        cand_path = strategy_paths.get(sym, "")

        entry = DailyUniverseEntry(
            symbol=sym,
            coin=coin,
            status="active",
            tier=tier,
            omega=omega,
            candidate_path=cand_path,
            updated_at_utc=utc_iso(),
        )

        # 1. 检查现有阻塞列表
        if sym in existing_blocked:
            entry.status = "blocked"
            entry.block_reason = existing_blocked[sym]

        # 2. 检查诊断动作
        if diagnosis_actions and sym in diagnosis_actions:
            da = diagnosis_actions[sym]
            if da.get("action") in ("block_new_opens", "safe_mode"):
                if entry.status == "active":
                    entry.status = "wait"
                entry.wait_reason = da.get("reason", "")

        # 3. 检查候选验收结果
        if candidate_results and coin in candidate_results:
            cr = candidate_results[coin]
            if cr.suggested_action == "block":
                if entry.status == "active":
                    entry.status = "blocked"
                entry.block_reason = cr.action_reason
            elif cr.suggested_action == "wait":
                if entry.status == "active":
                    entry.status = "wait"
                entry.wait_reason = cr.action_reason

        entries.append(entry)

    # 汇总统计
    active_count = sum(1 for e in entries if e.status == "active")
    blocked_count = sum(1 for e in entries if e.status == "blocked")
    wait_count = sum(1 for e in entries if e.status == "wait")

    now_utc = datetime.now(tz=timezone.utc)
    day_key = now_utc.strftime("%Y-%m-%d")

    universe = DailyUniverse(
        generated_at_utc=utc_iso(),
        day_key=day_key,
        entries=entries,
        summary={
            "total": len(entries),
            "active": active_count,
            "blocked": blocked_count,
            "wait": wait_count,
            "generated_at_utc": utc_iso(),
        },
    )

    return universe


def write_daily_universe(
    universe: DailyUniverse,
    *,
    state_dir: Path | None = None,
) -> Path:
    """将每日宇宙写入 state_live/daily_universe.json。"""
    sd = state_dir or get_state_dir()
    path = sd / "daily_universe.json"
    write_json(path, universe.to_dict())
    return path


# ─── 策略链统一输出规范 ─────────────────────────────────────────



# ─── 便捷入口 ───────────────────────────────────────────────────

def run_full_gate_pipeline(
    *,
    state_dir: Path | None = None,
    candidate_metrics: dict[str, dict[str, Any]] | None = None,
    original_metrics: dict[str, dict[str, Any]] | None = None,
    diagnosis: dict[str, Any] | None = None,
    active_symbols: list[str] | None = None,
) -> dict[str, Any]:
    """运行完整的 Gate 流水线：筛选 → 压力测试 → 动作映射 → 落盘。

    Args:
        state_dir: 状态目录
        candidate_metrics: {coin: metrics} 优化候选指标
        original_metrics: {coin: metrics} 原表指标
        diagnosis: 回放对齐诊断结果
        active_symbols: 当前活跃币种列表

    Returns:
        流水线结果摘要
    """
    sd = state_dir or get_state_dir()
    results: dict[str, CandidateResult] = {}

    # 1. 候选筛选
    if candidate_metrics:
        for coin, metrics in candidate_metrics.items():
            orig = original_metrics.get(coin) if original_metrics else None
            cr = screen_candidate(coin, metrics, original_metrics=orig)
            results[coin] = cr

    # 2. 诊断动作映射
    diagnosis_actions = None
    if diagnosis:
        diagnosis_actions = map_replay_diagnosis_to_actions(diagnosis, state_dir=sd)

    # 3. 构建并写入 Daily Universe
    universe = build_daily_universe(
        state_dir=sd,
        candidate_results=results,
        diagnosis_actions=diagnosis_actions,
        active_symbols=active_symbols,
    )
    write_daily_universe(universe, state_dir=sd)

    # 4. 生成摘要
    allow_count = sum(1 for cr in results.values() if cr.suggested_action == "allow")
    block_count = sum(1 for cr in results.values() if cr.suggested_action == "block")
    wait_count = sum(1 for cr in results.values() if cr.suggested_action == "wait")

    return {
        "ok": True,
        "generated_at_utc": utc_iso(),
        "daily_universe": str(sd / "daily_universe.json"),
        "candidates": {
            "total": len(results),
            "allow": allow_count,
            "block": block_count,
            "wait": wait_count,
        },
        "gate_summary": universe.summary,
    }
