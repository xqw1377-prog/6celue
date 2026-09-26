from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from engine.strategy_chain_automation import (
    get_state_dir,
    read_json,
    resolve_scope_coins,
    symbol_to_coin,
    utc_iso,
    write_json,
)


def _parse_utc_ts(raw: Any) -> float:
    text = str(raw or "").strip()
    if not text:
        return 0.0
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except Exception:
        return 0.0


def _trade_summary(trades: list[dict[str, Any]]) -> dict[str, Any]:
    gross_profit = 0.0
    gross_loss = 0.0
    total_pnl = 0.0
    win_count = 0
    loss_count = 0
    for trade in trades:
        pnl = float(trade.get("pnl_usd") or 0.0)
        total_pnl += pnl
        if pnl >= 0:
            gross_profit += pnl
            win_count += 1
        else:
            gross_loss += abs(pnl)
            loss_count += 1
    trade_count = len(trades)
    pf = gross_profit / gross_loss if gross_loss > 1e-12 else (999.0 if gross_profit > 0 else 0.0)
    wr_pct = (win_count * 100.0 / trade_count) if trade_count > 0 else 0.0
    return {
        "trade_count": trade_count,
        "win_count": win_count,
        "loss_count": loss_count,
        "total_pnl_usd": round(total_pnl, 6),
        "gross_profit_usd": round(gross_profit, 6),
        "gross_loss_usd": round(gross_loss, 6),
        "pf": round(float(pf), 4),
        "wr_pct": round(float(wr_pct), 2),
    }


def resolve_monthly_chain_coins(*, state_dir: Path | None = None) -> tuple[list[str], str]:
    sd = state_dir or get_state_dir()
    allow = read_json(sd / "open_allow_symbols.json")
    items = allow.get("symbols") if isinstance(allow.get("symbols"), list) else allow.get("items")
    if isinstance(items, list):
        coins = sorted(
            {
                symbol_to_coin(str(item).upper().strip())
                for item in items
                if str(item).strip() and str(item).upper().strip() != "BTCUSDT"
            }
        )
        coins = [coin for coin in coins if coin and coin != "BTC"]
        if coins:
            return coins, "open_allow_symbols"
    coins, source = resolve_scope_coins("chain", state_dir=sd)
    coins = sorted({str(coin).upper().strip() for coin in coins if str(coin).strip() and str(coin).upper().strip() != "BTC"})
    return coins, source


def select_losing_agents(
    *,
    state_dir: Path | None = None,
    min_trades_24h: int = 3,
    min_trades_3d: int = 4,
    loss_threshold_usd: float = 0.01,
    max_pf_3d: float = 1.0,
    max_wr_3d_pct: float = 40.0,
    consecutive_sl_threshold: int = 3,
    cooldown_hours: float = 24.0,
) -> dict[str, Any]:
    sd = state_dir or get_state_dir()
    now_ts = time.time()
    trades = read_json(sd / "state.json").get("trades")
    trades = trades if isinstance(trades, list) else []
    agents = read_json(sd / "state.json").get("agents")
    agents = agents if isinstance(agents, dict) else {}
    history = read_json(sd / "parameter_history.json").get("entries")
    history = history if isinstance(history, list) else []
    tradeable_coins, universe_source = resolve_monthly_chain_coins(state_dir=sd)
    tradeable_symbols = [f"{coin}USDT" for coin in tradeable_coins]

    trades_24h_by_symbol: dict[str, list[dict[str, Any]]] = {symbol: [] for symbol in tradeable_symbols}
    trades_3d_by_symbol: dict[str, list[dict[str, Any]]] = {symbol: [] for symbol in tradeable_symbols}
    cutoff_24h = now_ts - 86400.0
    cutoff_3d = now_ts - 3.0 * 86400.0
    for trade in trades:
        if not isinstance(trade, dict):
            continue
        closed_at = float(trade.get("closed_at") or 0.0)
        if closed_at <= 0:
            continue
        symbol = str(trade.get("symbol") or "").upper().strip()
        if symbol not in trades_3d_by_symbol:
            continue
        if closed_at >= cutoff_3d:
            trades_3d_by_symbol[symbol].append(trade)
        if closed_at >= cutoff_24h:
            trades_24h_by_symbol[symbol].append(trade)

    latest_history_ts_by_coin: dict[str, float] = {}
    for entry in history:
        if not isinstance(entry, dict):
            continue
        coin = str(entry.get("coin") or "").upper().strip()
        if not coin:
            continue
        ts = _parse_utc_ts(entry.get("generated_at_utc"))
        if ts > latest_history_ts_by_coin.get(coin, 0.0):
            latest_history_ts_by_coin[coin] = ts

    selected: list[dict[str, Any]] = []
    inspected: list[dict[str, Any]] = []
    for symbol in tradeable_symbols:
        coin = symbol_to_coin(symbol)
        stats_24h = _trade_summary(trades_24h_by_symbol.get(symbol, []))
        stats_3d = _trade_summary(trades_3d_by_symbol.get(symbol, []))
        agent = agents.get(symbol) if isinstance(agents.get(symbol), dict) else {}
        consecutive_sl = int(agent.get("consecutive_sl") or 0)
        last_opt_ts = float(latest_history_ts_by_coin.get(coin, 0.0) or 0.0)
        last_opt_hours_ago = ((now_ts - last_opt_ts) / 3600.0) if last_opt_ts > 0 else None
        cooldown_blocked = bool(last_opt_hours_ago is not None and last_opt_hours_ago < float(cooldown_hours))

        triggers: list[str] = []
        if (
            int(stats_24h["trade_count"]) >= int(min_trades_24h)
            and float(stats_24h["total_pnl_usd"]) < -abs(float(loss_threshold_usd))
        ):
            triggers.append("loss_24h")
        if (
            int(stats_3d["trade_count"]) >= int(min_trades_3d)
            and float(stats_3d["total_pnl_usd"]) < -abs(float(loss_threshold_usd))
            and float(stats_3d["pf"]) < float(max_pf_3d)
            and float(stats_3d["wr_pct"]) < float(max_wr_3d_pct)
        ):
            triggers.append("loss_3d_pf_wr")
        if consecutive_sl >= int(consecutive_sl_threshold):
            triggers.append("consecutive_sl")

        score = max(0.0, -float(stats_24h["total_pnl_usd"])) * 10.0
        score += max(0.0, -float(stats_3d["total_pnl_usd"])) * 3.0
        score += max(0, consecutive_sl - int(consecutive_sl_threshold) + 1) * 5.0
        if int(stats_3d["trade_count"]) > 0:
            if float(stats_3d["pf"]) < float(max_pf_3d):
                score += (float(max_pf_3d) - float(stats_3d["pf"])) * 10.0
            if float(stats_3d["wr_pct"]) < float(max_wr_3d_pct):
                score += (float(max_wr_3d_pct) - float(stats_3d["wr_pct"])) * 0.2
        score = round(float(score), 4)

        row = {
            "symbol": symbol,
            "coin": coin,
            "triggers": triggers,
            "selected": bool(triggers and not cooldown_blocked),
            "cooldown_blocked": cooldown_blocked,
            "cooldown_hours": float(cooldown_hours),
            "last_opt_hours_ago": None if last_opt_hours_ago is None else round(float(last_opt_hours_ago), 2),
            "consecutive_sl": consecutive_sl,
            "score": score,
            "stats_24h": stats_24h,
            "stats_3d": stats_3d,
        }
        inspected.append(row)
        if row["selected"]:
            selected.append(row)

    selected.sort(
        key=lambda row: (
            -float(row.get("score") or 0.0),
            float((row.get("stats_24h") or {}).get("total_pnl_usd") or 0.0),
            float((row.get("stats_3d") or {}).get("total_pnl_usd") or 0.0),
        )
    )
    inspected.sort(key=lambda row: str(row.get("symbol") or ""))

    return {
        "generated_at_utc": utc_iso(),
        "task": "select_losing_agents",
        "state_dir": str(sd),
        "universe_source": universe_source,
        "universe_symbols": tradeable_symbols,
        "criteria": {
            "min_trades_24h": int(min_trades_24h),
            "min_trades_3d": int(min_trades_3d),
            "loss_threshold_usd": float(loss_threshold_usd),
            "max_pf_3d": float(max_pf_3d),
            "max_wr_3d_pct": float(max_wr_3d_pct),
            "consecutive_sl_threshold": int(consecutive_sl_threshold),
            "cooldown_hours": float(cooldown_hours),
        },
        "selected_count": len(selected),
        "selected_symbols": [str(row["symbol"]) for row in selected],
        "selected_coins": [str(row["coin"]) for row in selected],
        "selected": selected,
        "inspected": inspected,
    }


def write_losing_agents_payload(
    payload: dict[str, Any],
    *,
    state_dir: Path | None = None,
    output_dir: Path | None = None,
) -> dict[str, str]:
    sd = state_dir or get_state_dir()
    out_dir = output_dir or (Path(__file__).resolve().parents[1] / "outputs" / "daily_loser_selection")
    out_dir.mkdir(parents=True, exist_ok=True)
    latest = out_dir / "latest.json"
    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    stamped = out_dir / f"run_{stamp}.json"
    state_path = sd / "losing_agents.json"
    write_json(latest, payload)
    write_json(stamped, payload)
    write_json(state_path, payload)
    return {
        "latest_path": str(latest),
        "stamped_path": str(stamped),
        "state_path": str(state_path),
    }
