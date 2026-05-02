"""Live-vs-Offline Diagnosis Agent.

Given a set of symbols and a time window:
  1. Collect live trades / signals / streak / event-state from state_live/.
  2. Run the offline backtest (run_v5.py) over the same window via subprocess,
     capturing its JSON output.
  3. Compute structured diff between live and offline.
  4. Run a rule-based root-cause analyzer and output actionable remediations.

Exposes `run_diagnosis(symbols, days, ...)` returning a `DiagnosisReport`
that the dashboard renders.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
STREAK_STATE = ROOT / "data" / "streak_state.json"
DEFAULT_LOG_DIR = ROOT / "logs"
DEFAULT_LOG_DIR.mkdir(parents=True, exist_ok=True)

# Coin -> symbol (what live uses) mapping, based on run_v5.COIN_MAP convention.
# We lazily import COIN_MAP from run_v5 at runtime so we don't depend on import order.


def _load_coin_map() -> dict[str, str]:
    """Return {COIN: SYMBOL} where SYMBOL is the *USDT pair used in live."""
    try:
        import ast

        path = ROOT / "run_v5.py"
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(path))
        for node in tree.body:
            if not isinstance(node, ast.Assign):
                continue
            for t in node.targets:
                if isinstance(t, ast.Name) and t.id == "COIN_MAP":
                    raw = ast.literal_eval(node.value)
                    if isinstance(raw, dict):
                        return {str(coin).upper(): f"{str(coin).upper()}USDT" for coin in raw.keys()}
        return {}
    except Exception as e:  # pragma: no cover - defensive
        log.warning("Failed to load COIN_MAP from run_v5: %s", e)
        return {}


def _get_state_dir() -> Path:
    raw = str(os.environ.get("V5_STATE_DIR") or os.environ.get("STATE_DIR") or "").strip()
    if raw:
        return Path(raw)
    return ROOT / "state_live"


def _state_paths() -> tuple[Path, Path]:
    d = _get_state_dir()
    return (d / "state.json"), (d / "event_state.json")


# --------------------------------------------------------------------------
# Dataclasses
# --------------------------------------------------------------------------


@dataclass
class LiveStats:
    symbol: str
    trades_count: int = 0
    pure_v5_trades: int = 0
    pure_v5_wins: int = 0
    pure_v5_losses: int = 0
    long_trades: int = 0
    short_trades: int = 0
    pnl_usd_total: float = 0.0
    executed_signals: int = 0
    rejected_signals: int = 0
    filtered_signals: int = 0
    pending_signals: int = 0
    executed_long: int = 0
    executed_short: int = 0
    pending_long: int = 0
    pending_short: int = 0
    top_reject_reasons: list[tuple[str, int]] = field(default_factory=list)
    top_filter_reasons: list[tuple[str, int]] = field(default_factory=list)
    consecutive_sl: int = 0
    streak_side: str = ""
    btc_master_context: dict[str, int] = field(default_factory=dict)


@dataclass
class OfflineStats:
    symbol: str
    coin: str
    trades_count: int = 0
    win_rate: float = 0.0
    profit_factor: float = 0.0
    ann_pct: float = 0.0
    dd_pct: float = 0.0
    max_cl: int = 0
    years: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class SymbolDiagnosis:
    symbol: str
    live: LiveStats
    offline: OfflineStats | None
    diff: dict[str, Any] = field(default_factory=dict)
    findings: list[str] = field(default_factory=list)
    human_findings: list[str] = field(default_factory=list)
    severity: str = "ok"  # ok | warn | critical


@dataclass
class DiagnosisReport:
    generated_at: float
    window_start: float
    window_end: float
    symbols: list[str]
    per_symbol: list[SymbolDiagnosis]
    global_findings: list[str]
    human_summary: list[str]
    top_causes: list[str]
    recommendations: list[str]
    offline_raw: dict[str, Any] = field(default_factory=dict)
    offline_log_path: str = ""
    offline_exit_code: int = 0
    event_state: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "symbols": list(self.symbols),
            "per_symbol": [
                {
                    "symbol": p.symbol,
                    "live": asdict(p.live),
                    "offline": asdict(p.offline) if p.offline else None,
                    "diff": p.diff,
                    "findings": list(p.findings),
                    "severity": p.severity,
                }
                for p in self.per_symbol
            ],
            "global_findings": list(self.global_findings),
            "human_summary": list(self.human_summary),
            "top_causes": list(self.top_causes),
            "recommendations": list(self.recommendations),
            "offline_log_path": self.offline_log_path,
            "offline_exit_code": self.offline_exit_code,
            "event_state": self.event_state,
        }


# --------------------------------------------------------------------------
# Helpers: loading live state
# --------------------------------------------------------------------------


def _safe_load_json(path: Path) -> dict[str, Any]:
    try:
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("Failed to load %s: %s", path, e)
        return {}


def todays_live_symbols(state: dict[str, Any] | None = None, *, hours: float = 24.0) -> list[str]:
    state_path, _event_path = _state_paths()
    state = state or _safe_load_json(state_path)
    if not state:
        return []
    now = time.time()
    cutoff = now - hours * 3600
    symbols: set[str] = set()
    raw_trades = state.get("trades", []) if isinstance(state, dict) else getattr(state, "trades", []) or []
    for t in raw_trades:
        try:
            closed_at = float(t.get("closed_at") if isinstance(t, dict) else getattr(t, "closed_at", 0) or 0)
            sym = str(t.get("symbol") if isinstance(t, dict) else getattr(t, "symbol", "") or "").upper()
            if closed_at >= cutoff and sym:
                symbols.add(sym)
        except Exception:
            pass
    raw_agents = state.get("agents", {}) if isinstance(state, dict) else getattr(state, "agents", {}) or {}
    for sym, snap in raw_agents.items():
        try:
            if getattr(snap, "position_open", False) if not isinstance(snap, dict) else snap.get("position_open"):
                symbols.add(str(sym).upper())
        except Exception:
            pass
    return sorted(symbols)


def _safe_get(obj: Any, key: str, default: Any = None) -> Any:
    """Get value from dict or dataclass/object."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _collect_live_stats(
    symbol: str,
    state: dict[str, Any],
    streak: dict[str, Any],
    *,
    window_start: float,
    window_end: float,
) -> LiveStats:
    stats = LiveStats(symbol=symbol)

    raw_trades = state.get("trades") if isinstance(state, dict) else getattr(state, "trades", []) or []
    trades = []
    for t in raw_trades:
        try:
            tsym = str(_safe_get(t, "symbol") or "").upper()
            tclosed = float(_safe_get(t, "closed_at") or 0)
            if tsym == symbol and window_start <= tclosed < window_end:
                trades.append(t)
        except Exception:
            pass
    stats.trades_count = len(trades)
    stats.pnl_usd_total = sum(float(_safe_get(t, "pnl_usd") or 0.0) for t in trades)
    for t in trades:
        side = str(_safe_get(t, "side") or "").upper()
        if side in {"LONG", "BUY"}:
            stats.long_trades += 1
        elif side in {"SHORT", "SELL"}:
            stats.short_trades += 1
        if str(_safe_get(t, "signal_type") or "").upper() == "V5":
            stats.pure_v5_trades += 1
            outcome = str(_safe_get(t, "outcome") or "").lower()
            if outcome == "tp":
                stats.pure_v5_wins += 1
            elif outcome == "sl":
                stats.pure_v5_losses += 1

    raw_signals = state.get("signals") if isinstance(state, dict) else getattr(state, "signals", []) or []
    signals = []
    for s in raw_signals:
        try:
            ssym = str(_safe_get(s, "symbol") or "").upper()
            sts = float(_safe_get(s, "timestamp") or 0)
            if ssym == symbol and window_start <= sts < window_end:
                signals.append(s)
        except Exception:
            pass
    rej = Counter()
    filt = Counter()
    btc_ctx = Counter()
    for s in signals:
        action = str(_safe_get(s, "action") or "")
        side = str(_safe_get(s, "side") or "").upper()
        reason = str(_safe_get(s, "reject_reason") or "").strip()
        if action == "executed":
            stats.executed_signals += 1
            if side == "LONG":
                stats.executed_long += 1
            elif side == "SHORT":
                stats.executed_short += 1
            m = re.search(r"btc_master=([A-Z_]+)", reason)
            if m:
                btc_ctx[m.group(1)] += 1
        elif action == "rejected":
            stats.rejected_signals += 1
            rej[(reason.split("|")[0].strip()[:80] or "(empty)")] += 1
        elif action == "filtered":
            stats.filtered_signals += 1
            filt[(reason.split("|")[0].strip()[:80] or "(empty)")] += 1
        elif action == "pending":
            stats.pending_signals += 1
            if side == "LONG":
                stats.pending_long += 1
            elif side == "SHORT":
                stats.pending_short += 1

    stats.top_reject_reasons = rej.most_common(10)
    stats.top_filter_reasons = filt.most_common(10)
    stats.btc_master_context = dict(btc_ctx)

    sym_streak = (streak.get("symbols") or {}).get(symbol) or {}
    stats.consecutive_sl = int(sym_streak.get("consecutive_sl") or 0)
    stats.streak_side = str(sym_streak.get("last_trade_side") or "")

    return stats


def _humanize_symbol(p: SymbolDiagnosis) -> list[str]:
    live = p.live
    off = p.offline
    lines: list[str] = []

    if live.pure_v5_trades >= 1:
        wr = (live.pure_v5_wins / max(live.pure_v5_trades, 1)) * 100.0
        lines.append(f"实盘：最近窗口内做了 {live.pure_v5_trades} 笔（胜率≈{wr:.0f}%）。")
    else:
        lines.append("实盘：最近窗口内几乎没真正成交（可能是没信号/被拦截/没满足确认条件）。")

    if off:
        lines.append(f"离线：同配置复跑胜率≈{off.win_rate*100:.0f}%（用来做对照基准）。")
    else:
        lines.append("离线：没有跑出来（该币没有离线配置/数据，或离线进程失败）。")

    if live.consecutive_sl >= 5:
        lines.append(f"风险提示：出现连续亏损 {live.consecutive_sl} 次，方向={live.streak_side}。")

    if p.severity == "critical":
        lines.append("结论：离线明显好、实盘明显差 → 更像执行链/数据链偏差，不建议盲目改策略参数。")
    elif p.severity == "warn":
        lines.append("结论：有差异 → 先查数据/执行链，再决定要不要调参。")
    else:
        lines.append("结论：离线与实盘基本一致。")

    return lines


# --------------------------------------------------------------------------
# Offline replay via subprocess
# --------------------------------------------------------------------------


def _estimate_progress(line: str, n_coins: int, state: dict[str, int]) -> float:
    """Heuristic progress 0..1 based on stdout markers from run_v5.py."""
    l = line or ""
    if "JIT 预热" in l or "JIT warmup" in l.lower():
        state["jit"] = 1
    if "[DATA] Checking freshness" in l:
        state["data_check"] = 1
    if "Sync done" in l or "Skip sync" in l:
        state["synced"] = state.get("synced", 0) + 1
    if re.search(r"币种回测|Running backtest|开始回测|backtest start", l, re.IGNORECASE):
        state["bt_start"] = 1
    # JSON start => near end
    if l.strip().startswith("{") and '"n_trades"' not in l:
        state["json"] = 1

    # Milestones -> progress
    p = 0.02
    if state.get("jit"):
        p = max(p, 0.08)
    if state.get("data_check"):
        p = max(p, 0.12)
    if n_coins > 0:
        p = max(p, 0.12 + 0.48 * min(state.get("synced", 0), n_coins) / n_coins)
    if state.get("bt_start"):
        p = max(p, 0.65)
    if state.get("json"):
        p = max(p, 0.92)
    return min(p, 0.98)


def _run_offline_replay(
    coins: list[str],
    *,
    start_date: str,
    end_date: str,
    skip_sync: bool,
    log_path: Path,
    replay_feed: str = "",
    progress_cb: Callable[[float, str], None] | None = None,
) -> tuple[dict[str, Any], int]:
    """Invoke run_v5.py --coin ... --json and capture JSON with streaming progress.

    Returns (json_dict, exit_code). Empty dict on failure.
    `progress_cb(frac, line)` is invoked on every stdout line if provided.
    """
    env = os.environ.copy()
    env["BACKTEST_START_DATE"] = start_date
    env["BACKTEST_END_DATE"] = end_date
    env.setdefault("DISABLE_DU_SCAN", "1")
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")

    args = [sys.executable, "-u", "run_v5.py", "--json", "--coin", *coins]
    if skip_sync:
        args.append("--skip-sync")
    replay_feed = str(replay_feed or "").strip()
    if replay_feed:
        args.extend(["--replay-feed", replay_feed])

    log.info("Offline replay launching: %s  start=%s end=%s", args, start_date, end_date)
    if progress_cb:
        progress_cb(0.02, f"launching subprocess: {' '.join(args)}")

    proc = subprocess.Popen(
        args,
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="ignore",
        bufsize=1,
    )
    stdout_chunks: list[str] = []
    state: dict[str, int] = {}
    n_coins = len(coins)
    t_start = time.time()
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            stdout_chunks.append(raw)
            line = raw.rstrip("\n")
            if progress_cb:
                try:
                    frac = _estimate_progress(line, n_coins, state)
                    progress_cb(frac, line)
                except Exception:
                    pass
            if time.time() - t_start > 1800:
                proc.kill()
                raise subprocess.TimeoutExpired(cmd=args, timeout=1800)
    finally:
        rc = proc.wait()

    stdout = "".join(stdout_chunks)

    try:
        log_path.write_text(stdout, encoding="utf-8")
    except Exception:
        pass

    # Find the LAST top-level json in stdout
    data: dict[str, Any] = {}
    start_idx = stdout.rfind("\n{")
    if start_idx == -1:
        start_idx = stdout.find("{")
    if start_idx != -1:
        try:
            data = json.loads(stdout[start_idx:].strip())
        except Exception:
            # Fall back to incremental brace parsing for the final object.
            depth = 0
            obj_start = -1
            best = ""
            in_str = False
            esc = False
            for i, ch in enumerate(stdout):
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                    continue
                if ch == "{":
                    if depth == 0:
                        obj_start = i
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0 and obj_start >= 0:
                        best = stdout[obj_start : i + 1]
            if best:
                try:
                    data = json.loads(best)
                except Exception:
                    data = {}
    return data, rc


def _parse_offline_result(data: dict[str, Any], coin: str, symbol: str) -> OfflineStats:
    res = data.get(coin) or data.get(coin.upper()) or {}
    return OfflineStats(
        symbol=symbol,
        coin=coin,
        trades_count=int(res.get("n_trades") or 0),
        win_rate=float(res.get("wr") or 0.0),
        profit_factor=float(res.get("pf") or 0.0),
        ann_pct=float(res.get("ann_pct") or 0.0),
        dd_pct=float(res.get("dd_pct") or 0.0),
        max_cl=int(res.get("max_cl") or 0),
        years=float(res.get("years") or 0.0),
        raw={k: v for k, v in res.items() if k not in {"vpe_diag", "universe_diag"}},
    )


# --------------------------------------------------------------------------
# Rule-based root-cause analyzer
# --------------------------------------------------------------------------


def _analyze_symbol(
    live: LiveStats,
    offline: OfflineStats | None,
    event_state: dict[str, Any],
) -> SymbolDiagnosis:
    diff: dict[str, Any] = {}
    findings: list[str] = []
    severity = "ok"

    # Direction skew
    total_exec = live.executed_long + live.executed_short
    if total_exec > 0:
        short_ratio = live.executed_short / total_exec if total_exec else 0.0
        diff["short_ratio_live"] = round(short_ratio, 3)
        if short_ratio >= 0.75 and total_exec >= 3:
            findings.append(
                f"实盘严重偏空：{live.executed_short}/{total_exec} SHORT "
                f"(pending SHORT/LONG = {live.pending_short}/{live.pending_long})"
            )
            severity = "critical"

    # Pure V5 win rate
    if live.pure_v5_trades >= 3:
        live_wr = live.pure_v5_wins / live.pure_v5_trades
        diff["live_pure_v5_wr"] = round(live_wr, 3)
        if live_wr <= 0.2:
            findings.append(
                f"实盘纯 V5 胜率极低：{live.pure_v5_wins}/{live.pure_v5_trades} "
                f"({live_wr*100:.1f}%)"
            )
            severity = "critical"

    # Compare to offline if available
    if offline and offline.trades_count > 0:
        diff["offline_wr"] = round(offline.win_rate, 3)
        diff["offline_pf"] = round(offline.profit_factor, 3)
        diff["offline_trades"] = offline.trades_count
        if live.pure_v5_trades >= 3:
            live_wr = live.pure_v5_wins / live.pure_v5_trades
            wr_gap = offline.win_rate - live_wr
            diff["wr_gap_vs_offline"] = round(wr_gap, 3)
            if wr_gap >= 0.4:
                findings.append(
                    f"离线 vs 实盘胜率差 {wr_gap*100:.1f}pp "
                    f"(离线 {offline.win_rate*100:.1f}% vs 实盘 {live_wr*100:.1f}%)"
                )
                severity = "critical"

    # Streak-based warning
    if live.consecutive_sl >= 6:
        findings.append(
            f"连续 {live.consecutive_sl} 笔同方向止损 (side={live.streak_side}) — "
            f"统计上高度可疑，疑似信号流与市场实际相反"
        )
        if severity != "critical":
            severity = "warn"

    # BTC master / event-mode context
    mode = str(event_state.get("mode") or "").upper()
    if mode in {"FORCE_LONG", "FORCE_SHORT"}:
        findings.append(f"当前 event_state.mode={mode} 会强制压单边方向")

    # Dominant reject reasons that we care about
    top_rej = dict(live.top_reject_reasons)
    for bad_key in ("BTC_MASTER_NOT_READY", "BlockedByConfig:BTC_MASTER_ONLY"):
        if bad_key in top_rej and top_rej[bad_key] >= 3:
            findings.append(f"拒单原因出现高频：{bad_key} x{top_rej[bad_key]}")

    sd = SymbolDiagnosis(
        symbol=live.symbol,
        live=live,
        offline=offline,
        diff=diff,
        findings=findings,
        severity=severity,
    )
    sd.human_findings = _humanize_symbol(sd)
    return sd


def _global_synthesis(per_symbol: list[SymbolDiagnosis]) -> tuple[list[str], list[str], list[str]]:
    """Return (global_findings, top_causes, recommendations)."""
    global_findings: list[str] = []
    top_causes: list[str] = []
    recs: list[str] = []

    critical = [p for p in per_symbol if p.severity == "critical"]
    warn = [p for p in per_symbol if p.severity == "warn"]

    # Direction skew overall
    total_exec_long = sum(p.live.executed_long for p in per_symbol)
    total_exec_short = sum(p.live.executed_short for p in per_symbol)
    total_exec = total_exec_long + total_exec_short
    if total_exec >= 5:
        sr = total_exec_short / total_exec
        if sr >= 0.7:
            global_findings.append(
                f"全局执行信号严重偏空：LONG {total_exec_long} / SHORT {total_exec_short} "
                f"(SHORT ratio {sr*100:.1f}%)"
            )
            top_causes.append("实盘信号流方向分布与离线显著不一致 → 数据/状态漂移嫌疑最大")

    # Offline healthy but live broken
    offline_healthy = [p for p in per_symbol if p.offline and p.offline.win_rate >= 0.55]
    live_broken = [p for p in per_symbol if p.live.pure_v5_trades >= 3 and p.live.pure_v5_wins / max(p.live.pure_v5_trades, 1) <= 0.2]
    if offline_healthy and live_broken:
        global_findings.append(
            f"离线在同窗口同配置下健康（{len(offline_healthy)} 币胜率 ≥ 55%），"
            f"但实盘 {len(live_broken)} 币胜率 ≤ 20% — 策略本体未坏，执行链存在偏差"
        )
        top_causes.append("执行层偏差（非策略本体失效）")
        recs.extend([
            "对比实盘 WebSocket bar 和 REST parquet bar（同一根 OHLCV 差值 / 完整性）",
            "重启实盘主进程前冷启动冲掉 in-memory 指标 buffer，再跑一轮对照",
            "核对当前进程实际加载的 config/strategies/*.json 是否与磁盘一致（热更新残留）",
            "抓取实盘最近 reconnect / ws gap / bar_late 事件到专用诊断日志",
        ])

    # Streak scores
    streaks = [(p.symbol, p.live.consecutive_sl, p.live.streak_side) for p in per_symbol if p.live.consecutive_sl >= 5]
    if streaks:
        detail = ", ".join(f"{s}×{n}({side})" for s, n, side in sorted(streaks, key=lambda x: -x[1])[:5])
        global_findings.append(f"出现单向连败: {detail}")

    # BTC master gate
    gate_blocks = sum(1 for p in per_symbol for r, n in p.live.top_reject_reasons if "BTC_MASTER" in r)
    if gate_blocks >= 3:
        top_causes.append("BTC master gate 拒单偏高 — 可能阻断了正确方向")
        recs.append("核对 BTCDirectionManager 的 ready 状态与 master 方向切换日志，必要时加大 ready 所需 bar 数")

    if not top_causes:
        top_causes.append("未识别到明确结构性差异，建议扩大窗口继续对照。")

    if not recs:
        recs.append("继续跑 2-3 天对照数据后再决定是否重启实盘。")

    # Dedupe
    top_causes = list(dict.fromkeys(top_causes))
    recs = list(dict.fromkeys(recs))
    return global_findings, top_causes, recs


def _humanize_report(per_symbol: list[SymbolDiagnosis], event_state: dict[str, Any], *, lookback_hours: float) -> list[str]:
    total = len(per_symbol)
    n_crit = sum(1 for p in per_symbol if p.severity == "critical")
    n_warn = sum(1 for p in per_symbol if p.severity == "warn")
    n_ok = max(0, total - n_crit - n_warn)

    lines: list[str] = []
    lines.append(f"这份报告看的是最近 {int(lookback_hours)} 小时：实盘到底赚不赚钱，和离线复跑（同策略同窗口）是否一致。")
    lines.append(f"总共 {total} 个币：正常 {n_ok} 个，需关注 {n_warn} 个，严重异常 {n_crit} 个。")

    mode = str((event_state or {}).get("mode") or "UNKNOWN").upper()
    if mode and mode not in {"NORMAL", "UNKNOWN"}:
        lines.append(f"当前系统处于 {mode} 模式：可能会限制开仓或强制减仓，导致“离线能开仓但实盘开不了/开得更少”。")

    def _live_wr(p: SymbolDiagnosis) -> float:
        t = float(p.live.pure_v5_trades or 0)
        if t <= 0:
            return 0.0
        return float(p.live.pure_v5_wins or 0) / t

    worst = sorted(
        [p for p in per_symbol if p.live.pure_v5_trades >= 3],
        key=lambda p: (_live_wr(p), -int(p.live.pure_v5_trades or 0)),
    )[:5]
    if worst:
        txt = ", ".join(
            f"{p.symbol} 实盘胜率≈{_live_wr(p)*100:.0f}%（{p.live.pure_v5_wins}/{p.live.pure_v5_trades}）"
            for p in worst
        )
        lines.append(f"最差的币种主要是：{txt}。")

    streaks = [(p.symbol, int(p.live.consecutive_sl or 0), str(p.live.streak_side or "")) for p in per_symbol if int(p.live.consecutive_sl or 0) >= 5]
    if streaks:
        detail = ", ".join(f"{s} 连续亏损 {n} 次（{side}）" for s, n, side in sorted(streaks, key=lambda x: -x[1])[:5])
        lines.append(f"出现“同方向连续亏损”：{detail}。这通常不是策略突然集体变笨，而更像数据/执行链在某些情况下偏了一边。")

    lines.append("怎么快速判断是不是执行链问题：如果“离线胜率明显更高，但实盘同币很低”，优先查 WS 数据缺口/乱序、重连后状态回填、以及进程是否加载了旧配置。")
    return lines


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def run_diagnosis(
    symbols: list[str] | None = None,
    *,
    days: int = 3,
    lookback_hours: float = 24.0,
    skip_sync: bool = False,
    replay_feed: str = "",
    log_path: Path | None = None,
    progress_cb: Callable[[float, str], None] | None = None,
) -> DiagnosisReport:
    """Run full diagnosis.

    symbols:    Subset of exchange symbols (e.g. ["SUIUSDT", "XMRUSDT"]). If None,
                auto-pick symbols that traded in the last `lookback_hours`.
    days:       Width of the offline replay window (ending tomorrow 00:00 local).
    skip_sync:  Pass --skip-sync to run_v5 to avoid rewriting parquet data.
    """
    state_path, event_path = _state_paths()
    state = _safe_load_json(state_path)
    streak = _safe_load_json(STREAK_STATE)
    event_state = _safe_load_json(event_path)

    if symbols is None:
        symbols = todays_live_symbols(state, hours=lookback_hours)

    if not symbols:
        raise ValueError("No symbols to diagnose (no live trades in window).")

    symbols = sorted({s.upper().strip() for s in symbols if s})

    # Time window for live-side filtering = last `lookback_hours`
    now = time.time()
    window_end = now
    window_start = now - lookback_hours * 3600

    # Offline replay window needs warmup; default = last `days` days
    # We need at least 2+ days of data for the backtest to run properly.
    # Use start_date = today - days (days ago) which is the earliest usable date.
    # Use end_date = today (this naturally includes all available data up to now).
    today = datetime.now(timezone.utc).astimezone()
    end_date = today.strftime("%Y-%m-%d")
    start_date = (today - timedelta(days=max(2, days))).strftime("%Y-%m-%d")

    # Map symbol -> coin (coin is the run_v5 key). We derive COIN from stripping 'USDT'.
    coin_map = _load_coin_map()
    # Invert: symbol -> coin
    reverse_map = {sym: coin for coin, sym in coin_map.items()}

    coins_for_offline: list[str] = []
    symbol_to_coin: dict[str, str] = {}
    for sym in symbols:
        coin = reverse_map.get(sym)
        if coin:
            coins_for_offline.append(coin)
            symbol_to_coin[sym] = coin

    log_path = log_path or (DEFAULT_LOG_DIR / f"live_vs_offline_{int(now)}.log")
    offline_raw: dict[str, Any] = {}
    offline_rc = 0
    if coins_for_offline:
        try:
            offline_raw, offline_rc = _run_offline_replay(
                coins_for_offline,
                start_date=start_date,
                end_date=end_date,
                skip_sync=skip_sync,
                log_path=log_path,
                replay_feed=str(replay_feed or "").strip(),
                progress_cb=progress_cb,
            )
        except subprocess.TimeoutExpired:
            offline_raw, offline_rc = {}, -1
            log.error("Offline replay timed out.")

    per_symbol: list[SymbolDiagnosis] = []
    for sym in symbols:
        live_stats = _collect_live_stats(
            sym, state, streak,
            window_start=window_start,
            window_end=window_end,
        )
        offline_stats: OfflineStats | None = None
        coin = symbol_to_coin.get(sym)
        if coin:
            offline_stats = _parse_offline_result(offline_raw, coin, sym)
        per_symbol.append(_analyze_symbol(live_stats, offline_stats, event_state))

    global_findings, top_causes, recs = _global_synthesis(per_symbol)
    human_summary = _humanize_report(per_symbol, event_state, lookback_hours=lookback_hours)

    return DiagnosisReport(
        generated_at=now,
        window_start=window_start,
        window_end=window_end,
        symbols=symbols,
        per_symbol=per_symbol,
        global_findings=global_findings,
        human_summary=human_summary,
        top_causes=top_causes,
        recommendations=recs,
        offline_raw=offline_raw,
        offline_log_path=str(log_path),
        offline_exit_code=offline_rc,
        event_state=event_state,
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    report = run_diagnosis(days=3, skip_sync=True)
    print(json.dumps(report.to_dict(), indent=2, ensure_ascii=False))
