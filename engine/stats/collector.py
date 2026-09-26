"""Online Stats Collector - Daily trade statistics per coin.

Records trade-level data for daily adjustment decisions.
Read-only from execution layer: never modifies trade behavior.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DAILY_DIR = ROOT / "outputs" / "daily_stats"


def _today_str() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d")


def _daily_path(date_str: str) -> Path:
    return DAILY_DIR / f"stats_{date_str}.json"


def record_trade(trade: dict[str, Any], date_str: str | None = None) -> None:
    """Append a trade record to daily stats.

    Args:
        trade: must contain symbol, pnl_r, exit_reason, dese_triggered, trailing_triggered
        date_str: YYYY-MM-DD (default: today UTC+8)
    """
    d = date_str or _today_str()
    p = _daily_path(d)
    DAILY_DIR.mkdir(parents=True, exist_ok=True)

    existing = {}
    if p.exists():
        try:
            existing = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            existing = {}

    trades = existing.get("trades", [])
    trades.append({
        "symbol": str(trade.get("symbol", "")).upper(),
        "pnl_r": float(trade.get("pnl_r", 0) or 0),
        "exit_reason": str(trade.get("exit_reason", "")),
        "dese_triggered": bool(trade.get("dese_triggered", False)),
        "trailing_triggered": bool(trade.get("trailing_triggered", False)),
        "mfe_r": float(trade.get("mfe_r", 0) or 0),
        "mae_r": float(trade.get("mae_r", 0) or 0),
        "hold_bars": int(trade.get("hold_bars", 0) or 0),
        "state_at_exit": str(trade.get("state_at_exit", "")),
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    })
    existing["trades"] = trades

    p.write_text(json.dumps(existing, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def compute_daily_summary(date_str: str | None = None) -> dict[str, Any]:
    """Compute aggregated daily stats per symbol.

    Returns:
        {symbols: {symbol: {trades, wins, pnl, dese_exits, false_kills, ...}}}
    """
    d = date_str or _today_str()
    p = _daily_path(d)
    if not p.exists():
        return {"date": d, "symbols": {}}

    data = json.loads(p.read_text(encoding="utf-8"))
    trades = data.get("trades", [])

    by_sym: dict[str, list[dict]] = {}
    for t in trades:
        sym = str(t.get("symbol", "")).upper()
        if not sym:
            continue
        by_sym.setdefault(sym, []).append(t)

    symbols = {}
    for sym, sym_trades in by_sym.items():
        n = len(sym_trades)
        wins = sum(1 for t in sym_trades if float(t.get("pnl_r", 0)) > 0)
        losses = sum(1 for t in sym_trades if float(t.get("pnl_r", 0)) < 0)
        pnl = sum(float(t.get("pnl_r", 0)) for t in sym_trades)
        dese_exits = sum(1 for t in sym_trades if t.get("dese_triggered"))
        trailing_exits = sum(1 for t in sym_trades if t.get("trailing_triggered"))

        # False kill: DESE triggered but trade was actually a winner
        false_kills = sum(
            1 for t in sym_trades
            if t.get("dese_triggered") and float(t.get("pnl_r", 0)) > 0
        )

        avg_mfe = sum(float(t.get("mfe_r", 0)) for t in sym_trades) / n if n > 0 else 0
        avg_mae = sum(float(t.get("mae_r", 0)) for t in sym_trades) / n if n > 0 else 0

        symbols[sym] = {
            "trades": n,
            "wins": wins,
            "losses": losses,
            "win_rate": round(wins / n, 4) if n > 0 else 0,
            "pnl_r": round(pnl, 4),
            "dese_exits": dese_exits,
            "dese_trigger_rate": round(dese_exits / n, 4) if n > 0 else 0,
            "trailing_exits": trailing_exits,
            "false_kills": false_kills,
            "false_kill_rate": round(false_kills / dese_exits, 4) if dese_exits > 0 else 0,
            "avg_mfe_r": round(avg_mfe, 4),
            "avg_mae_r": round(avg_mae, 4),
        }

    return {"date": d, "symbols": symbols}


def get_recent_stats(days: int = 7) -> dict[str, dict[str, Any]]:
    """Get aggregated stats for the last N days.

    Returns:
        {symbol: aggregated_stats}
    """
    from datetime import timedelta
    today = datetime.now(CST).date()
    all_symbols: dict[str, list[dict]] = {}

    for i in range(days):
        d = (today - timedelta(days=i)).isoformat()
        summary = compute_daily_summary(d)
        for sym, stats in summary.get("symbols", {}).items():
            all_symbols.setdefault(sym, []).append(stats)

    result = {}
    for sym, daily_list in all_symbols.items():
        n_days = len(daily_list)
        total_trades = sum(d["trades"] for d in daily_list)
        total_wins = sum(d["wins"] for d in daily_list)
        total_pnl = sum(d["pnl_r"] for d in daily_list)
        total_dese = sum(d["dese_exits"] for d in daily_list)
        total_false = sum(d["false_kills"] for d in daily_list)

        result[sym] = {
            "days": n_days,
            "total_trades": total_trades,
            "total_pnl_r": round(total_pnl, 2),
            "win_rate": round(total_wins / total_trades, 4) if total_trades > 0 else 0,
            "dese_trigger_rate": round(total_dese / total_trades, 4) if total_trades > 0 else 0,
            "false_kill_rate": round(total_false / total_dese, 4) if total_dese > 0 else 0,
            "avg_daily_pnl": round(total_pnl / n_days, 2) if n_days > 0 else 0,
        }

    return result
