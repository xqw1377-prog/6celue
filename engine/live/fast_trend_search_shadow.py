"""FAST_TREND search shadow: run native FSM, persist diagnostics, never submit."""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

from engine.orthogonal.fast_trend_search import FastTrendSearchPermit, fast_trend_entry_enabled

# Fixed diagnostic cost (matches TEV1 prereg); not a tunable signal threshold.
_ROUND_TRIP_COST_PCT = 0.0012
_SETUP_EXPIRY_BARS = 40

SHADOW_ROW_AUTH = {
    "generation_mode": "LIVE_SEARCH_SHADOW",
    "grants_entry_permission": False,
    "execution_order_id": "",
    "live_shadow": False,
    "fast_trend_search_only": True,
}

# Test hooks (incremented when shadow FSM runs).
_shadow_fsm_run_count = 0
_shadow_row_write_count = 0


def reset_shadow_test_counters() -> None:
    global _shadow_fsm_run_count, _shadow_row_write_count
    _shadow_fsm_run_count = 0
    _shadow_row_write_count = 0


def shadow_fsm_run_count() -> int:
    return int(_shadow_fsm_run_count)


def shadow_row_write_count() -> int:
    return int(_shadow_row_write_count)


def _ext_atr4h(snap: Any, side: str, px: float) -> float | None:
    try:
        e20 = float(getattr(snap, "ema20_4h", 0.0) or 0.0)
        a4 = float(getattr(snap, "atr_4h", 0.0) or 0.0)
    except Exception:
        return None
    if e20 <= 0 or a4 <= 0 or px <= 0:
        return None
    d = (px - e20) / a4
    return round(d if side == "LONG" else -d, 4)


def _cost_rr(entry: float, inval: float, target_pct: float | None) -> float | None:
    if entry <= 0 or inval is None or inval <= 0:
        return None
    dist = abs(entry - inval) / entry
    if dist <= 0 or not isinstance(target_pct, (int, float)):
        return None
    return round((float(target_pct) - _ROUND_TRIP_COST_PCT) / dist, 4)


def append_shadow_row(state_dir: Path | str, row: dict[str, Any]) -> None:
    global _shadow_row_write_count
    d = Path(state_dir)
    path = d / "fast_trend_search_shadow.jsonl"
    d.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    _shadow_row_write_count += 1


def run_fast_trend_search_shadow_tick(
    agent: Any,
    *,
    permit: FastTrendSearchPermit,
    decision: Any,
    bar: Any,
    state_dir: Path | str,
    trend_engine: Any,
    last_stage_key: dict[str, str],
) -> None:
    """Advance shadow FSM only; never return TradeEvent."""
    global _shadow_fsm_run_count
    from engine.trend_continuation_engine import resolve_effective_trend_context

    symbol = str(getattr(agent, "symbol", "") or "")
    if not symbol or not permit.grants_trend_search:
        return

    _shadow_fsm_run_count += 1
    side_ev = permit.market_evidence_side
    router_regime = str(getattr(decision, "regime", "") or "")
    if side_ev == "UP":
        shadow_regime = "STRONG_UP"
    elif side_ev == "DOWN":
        shadow_regime = "STRONG_DOWN"
    else:
        shadow_regime = router_regime

    trader = agent.trader
    atr = float(getattr(trader, "_cur_atr", 0.0) or 0.0)
    if atr != atr or atr <= 0:
        return
    ema50 = float(getattr(trader, "_ema_50", 0.0) or 0.0)
    ema200 = float(getattr(trader, "_ema_200", 0.0) or 0.0)
    vol_ratio = float(getattr(trader, "_cur_vol_ratio", 1.0) or 1.0)
    bar_idx = int(getattr(trader, "_bar_idx", 0) or 0)
    htf = None
    try:
        htf = getattr(trader, "_htf", None)
        htf = htf.snapshot() if htf is not None else None
    except Exception:
        htf = None
    try:
        from engine.live.btc_observer import current_bias
        from engine.trader import BTCDirectionManager

        bb = str(current_bias() or BTCDirectionManager.get_trend_bias() or "FLAT")
    except Exception:
        bb = "FLAT"

    portfolio_decision = None
    try:
        from engine.orthogonal.runtime import last_portfolio_decision

        portfolio_decision = last_portfolio_decision()
    except Exception:
        portfolio_decision = None

    effective_regime, bb = resolve_effective_trend_context(
        router_regime=shadow_regime,
        btc_bias=bb,
        portfolio_engine=str(getattr(portfolio_decision, "portfolio_engine", "") or ""),
        portfolio_direction=str(getattr(portfolio_decision, "portfolio_direction", "") or ""),
        permission_engine="",
        permission_direction=side_ev if side_ev in {"UP", "DOWN"} else "",
        permission_gate="FAST_TREND_SEARCH_SHADOW",
    )

    st, sig = trend_engine.on_bar(
        regime=effective_regime,
        bar_idx=bar_idx,
        open_=float(bar.open),
        high=float(bar.high),
        low=float(bar.low),
        close=float(bar.close),
        ema50=ema50,
        ema200=ema200,
        atr=atr,
        vol_ratio=vol_ratio if vol_ratio == vol_ratio else 1.0,
        htf_ema20=float(getattr(htf, "ema20_4h", 0.0) or 0.0) if htf is not None else 0.0,
        htf_ema50=float(getattr(htf, "ema50_4h", 0.0) or 0.0) if htf is not None else 0.0,
        htf_atr=float(getattr(htf, "atr_4h", 0.0) or 0.0) if htf is not None else 0.0,
        btc_bias=bb,
        symbol=symbol,
    )

    ts_ms = int(getattr(agent, "_last_closed_kline_start_ms", 0) or 0)
    setup_time = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts_ms / 1000)) if ts_ms else ""
    entry_ref = float(bar.close)
    side = st.side or ("LONG" if side_ev == "UP" else "SHORT" if side_ev == "DOWN" else "")
    ext = _ext_atr4h(htf, side, entry_ref)
    inval = float(sig.stop_loss) if sig is not None and sig.stop_loss else None
    target_pct = None  # as-of target not wired in live path; remain UNKNOWN in shadow
    rr = _cost_rr(entry_ref, inval, target_pct) if inval else None

    stage_key = f"{st.stage}|{st.side}|{st.last_reason}|{sig is not None}"
    prev = last_stage_key.get(symbol, "")
    if sig is not None or stage_key != prev:
        last_stage_key[symbol] = stage_key
        if sig is not None:
            outcome = "SETUP_FOUND_BUT_BLOCKED"
            block = "grants_trend_entry_false"
            if not fast_trend_entry_enabled():
                block = "FAST_TREND_ENTRY_ENABLE=0"
            setup_type = str(sig.reason or "CONTINUATION")[:80]
        else:
            outcome = "NO_SETUP"
            block = str(st.last_reason or st.stage or "")[:120]
            setup_type = f"FSM_{st.stage}"

        row = {
            **SHADOW_ROW_AUTH,
            **permit.to_dict(),
            "symbol": symbol,
            "side": side,
            "outcome_class": outcome,
            "setup_type": setup_type,
            "setup_time": setup_time,
            "setup_ts_ms": ts_ms,
            "entry_reference": entry_ref,
            "invalidation": inval,
            "extension_atr4h": ext,
            "extension_from_extreme_pct": None,
            "target_space_pct": None,
            "cost_adjusted_rr": rr,
            "expiry_bars": _SETUP_EXPIRY_BARS,
            "block_reason": block,
            "fsm_stage": st.stage,
            "fsm_reason": st.last_reason,
            "router_regime": router_regime,
            "effective_regime": effective_regime,
        }
        append_shadow_row(state_dir, row)
