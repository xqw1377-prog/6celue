from __future__ import annotations

import json
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

from engine.backtest import calc_metrics
from engine.strategy_chain_lab import collect_open_factors, coerce_float
from engine.trader import Bar, EventType, V4LiveTrader
from run_v5 import load_data


@dataclass
class StrategyChainEvent:
    ts_ms: int
    symbol: str
    event: str
    action: str
    side: str = ""
    tier: str = ""
    omega: float = 0.0
    entry_price: float = 0.0
    entry_price_requested: float = 0.0
    signal_ts_ms: int = 0
    fill_ts_ms: int = 0
    trend_alignment: str = ""
    bias_at_open: str = ""
    signal_bias: str = ""
    trend_bias_lab: str = ""
    trend_alignment_lab: str = ""
    open_v_ratio: float = 0.0
    open_k_ratio: float = 0.0
    open_e_ratio: float = 0.0
    open_vol_ratio: float = 0.0
    open_kappa_mom5: float = 0.0
    open_atr: float = 0.0
    open_adx: float = 0.0
    open_pdi: float = 0.0
    open_mdi: float = 0.0
    open_ema50: float = 0.0
    open_ema200: float = 0.0
    open_ema200_slope_pct: float = 0.0
    open_h_max_4h: float = 0.0
    open_l_min_4h: float = 0.0
    open_is_event: bool = False
    open_vpe_decision: str = ""
    close_price: float = 0.0
    realized_pnl_usd: float = 0.0
    reason: str = ""
    notional: float = 0.0
    leverage: int = 0
    quantity: float = 0.0
    close_ratio: float = 0.0


def _coin_from_symbol(sym: str) -> str:
    s = str(sym or "").upper()
    return s[:-4] if s.endswith("USDT") else s


def _fmt_utc_ms(ts_ms: int) -> str:
    return datetime.fromtimestamp(int(ts_ms) / 1000.0, tz=timezone.utc).isoformat()


def _parse_utc_ms(s: str) -> int:
    txt = str(s or "").strip()
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    dt = datetime.fromisoformat(txt)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _bar_from_row(row: dict[str, Any]) -> Bar:
    return Bar(
        timestamp=int(float(row.get("timestamp", 0) or 0)),
        open=float(row.get("open", 0.0) or 0.0),
        high=float(row.get("high", 0.0) or 0.0),
        low=float(row.get("low", 0.0) or 0.0),
        close=float(row.get("close", 0.0) or 0.0),
        volume=float(row.get("volume", 0.0) or 0.0),
    )


def _rows_from_df(df: Any) -> list[dict[str, Any]]:
    try:
        return df.sort("timestamp").to_dicts()
    except Exception:
        return []


def _empty_symbol_summary() -> dict[str, Any]:
    return {
        "executed_opens": 0,
        "trend_follow_opens": 0,
        "countertrend_opens": 0,
        "rejected_opens": 0,
        "close_events": 0,
        "full_close_events": 0,
        "partial_close_events": 0,
        "realized_pnl_usd": 0.0,
    }


def _normalize_open_block_bucket(reason: str) -> str:
    """将 V4LiveTrader._last_open_block_reason 归一到可聚合的桶（忽略无边缘触发的噪声）。"""
    r = str(reason or "").strip()
    if not r or r == "No_Edge_Trigger":
        return ""
    if r.startswith("TrendGate"):
        return "TrendGate"
    if r.startswith("BTCMasterGate"):
        return "BTCMasterGate"
    if "BTC_MASTER_NOT_READY" in r or r.startswith("BTC_MASTER_NOT_READY"):
        return "BTC_MASTER_NOT_READY"
    if r.startswith("BTC_MASTER_ONLY"):
        return "BTC_MASTER_ONLY"
    if r.startswith("FUSE_PROTECT"):
        return "DirectionFuse"
    if r.startswith("VPE_") or "VPE_" in r[:32]:
        return "VPE"
    if r.startswith("Cooldown"):
        return "Cooldown"
    if r.startswith("Omega_"):
        return "OmegaBand"
    if r.startswith("Volume_Ratio"):
        return "VolRatio"
    if r.startswith("4H_"):
        return "FourH_Setup"
    if r.startswith("Kappa_Filter"):
        return "KappaFilter"
    if r == "RVR_Event_Detected":
        return "RVR"
    if "Alpha_Override" in r or "ENTRY_BLOCKED" in r:
        return "AlphaOverride"
    if r.startswith("AlreadyHasPosition"):
        return "AlreadyHasPosition"
    if r.startswith("ForceFlatten") or r.startswith("FlattenCooldown"):
        return "FlattenGuard"
    if r.startswith("NoSide"):
        return "NoSide"
    if r.startswith("ATR_NotReady"):
        return "ATR_NotReady"
    if r.startswith("EntryPriceInvalid") or r.startswith("StopDistanceTooSmall"):
        return "EntryInvalid"
    return "Other"


def _to_gate_metrics(prs: list[float], years_total: float, risk_pct: float) -> dict[str, Any]:
    arr = np.asarray([float(x) for x in prs], dtype=np.float64)
    m = calc_metrics(arr, years_total if years_total > 0 else 1.0, float(risk_pct or 0.05))
    if not m:
        return {"trades": 0}
    nt = int(m.get("n_trades", 0) or 0)
    wins = int(np.sum(arr > 0.0)) if nt > 0 else 0
    losses = int(nt - wins)
    return {
        "trades": nt,
        "wins": wins,
        "losses": losses,
        "wr_pct": round(float(m.get("wr", 0.0) or 0.0) * 100.0, 2),
        "pf": float(m.get("pf", 0.0) or 0.0),
        "max_consec_losses": int(m.get("max_cl", 99) or 99),
        "ann_return_pct": float(m.get("ann_pct", 0.0) or 0.0),
        "max_dd_pct": float(m.get("dd_pct", 0.0) or 0.0),
        "r_over_dd": float(m.get("r_dd", 0.0) or 0.0),
        "total_R": float(m.get("total_R", 0.0) or 0.0),
        "avg_R": float(m.get("avg_R", 0.0) or 0.0),
        "trades_per_year": float(m.get("n_yr", 0.0) or 0.0),
        "years": float(years_total),
    }


def run_strategy_chain(
    *,
    replay_feed_dir: str = "",
    window_start_utc: str,
    window_end_utc: str,
    strategy_dir: str = "config/strategies",
    strategy_paths: dict[str, str] | None = None,
    warmup_bars: int = 480,
    allow_tiers: str = "SAB",
    daily_top_n: int = 0,
    enable_btc_master_gate: bool = True,
    enable_grm: bool = True,
    wallet_balance_usd: float = 2000.0,
    wallet_rolling: bool = True,
    default_leverage: int = 60,
    max_notional_usd_per_trade: float = 0.0,
    signal_tier_s_omega: float = 2.0,
    signal_tier_a_omega: float = 1.0,
    emit_events: bool = False,
    strict_live_parity: bool = True,
    enable_order_matching: bool = False,
    order_ttl_bars: int = 3,
    symbols: list[str] | None = None,
    progress_cb: Callable[[str, int, int], None] | None = None,
) -> dict[str, Any]:
    start_ms = _parse_utc_ms(window_start_utc)
    end_ms = _parse_utc_ms(window_end_utc)
    symbols = [str(s).upper() for s in (symbols or []) if str(s).strip()]
    if not symbols:
        symbols = ["BTCUSDT"]

    traders: dict[str, V4LiveTrader] = {}
    series_by_symbol: dict[str, list[dict[str, Any]]] = {}
    by_symbol: dict[str, dict[str, Any]] = {}
    prs_by_symbol: dict[str, list[float]] = {}
    prs_portfolio: list[float] = []
    events: list[StrategyChainEvent] = []
    reason_counter: dict[str, int] = {}
    tier_counter: dict[str, int] = {"S": 0, "A": 0, "B": 0, "": 0}
    positions: dict[str, dict[str, Any]] = {}
    executed = 0
    rejected = 0
    closes = 0
    realized_total = 0.0
    order_submitted = 0
    order_filled = 0
    order_canceled = 0
    trend_follow_opens_total = 0
    countertrend_opens_total = 0
    data_load_skips: list[str] = []
    config_load_errors: list[str] = []

    total_syms = len(symbols)
    root = Path(__file__).resolve().parents[1]
    strategy_base = Path(str(strategy_dir or "")).expanduser()
    if not strategy_base.is_absolute():
        strategy_base = (root / strategy_base).resolve()
    for idx, sym in enumerate(symbols, start=1):
        if progress_cb is not None:
            progress_cb("load", idx, total_syms)
        by_symbol.setdefault(sym, _empty_symbol_summary())
        coin = _coin_from_symbol(sym)
        override_path = (strategy_paths or {}).get(str(sym).upper())
        cfg_path = Path(str(override_path)).expanduser() if override_path else (strategy_base / f"{coin.lower()}02_golden.json")
        if not cfg_path.is_absolute():
            cfg_path = (root / cfg_path).resolve()
        try:
            traders[sym] = V4LiveTrader.from_config(str(cfg_path), coin=coin)
        except Exception as exc:
            config_load_errors.append(f"{sym}:{type(exc).__name__}:{exc}")
            continue
        try:
            df = load_data(coin)
            rows = _rows_from_df(df)
            series_by_symbol[sym] = rows
        except Exception as exc:
            data_load_skips.append(f"{sym}:{type(exc).__name__}:{exc}")

    timeline = sorted(
        {
            int(float(r.get("timestamp", 0) or 0))
            for rows in series_by_symbol.values()
            for r in rows
            if start_ms - int(warmup_bars) * 180000 <= int(float(r.get("timestamp", 0) or 0)) < end_ms
        }
    )
    total_ts = len(timeline)
    row_index: dict[str, dict[int, dict[str, Any]]] = {
        sym: {int(float(r.get("timestamp", 0) or 0)): r for r in rows}
        for sym, rows in series_by_symbol.items()
    }

    reject_bucket_by_symbol: dict[str, Counter] = {s: Counter() for s in symbols}
    reject_raw_by_symbol: dict[str, Counter] = {s: Counter() for s in symbols}
    pending_orders: dict[str, dict[str, Any]] = {}

    for i, ts_ms in enumerate(timeline, start=1):
        if progress_cb is not None:
            progress_cb("simulate", i, total_ts)
        for sym in symbols:
            trader = traders.get(sym)
            row = (row_index.get(sym) or {}).get(ts_ms)
            if trader is None or row is None:
                continue
            bar = _bar_from_row(row)
            if enable_order_matching:
                po = pending_orders.get(sym)
                if po is not None:
                    price_req = float(po.get("entry_price", 0.0) or 0.0)
                    min_fill_ts = int(po.get("min_fill_ts_ms", 0) or 0)
                    expire_ts = int(po.get("expire_ts_ms", 0) or 0)
                    if int(ts_ms) >= int(min_fill_ts) and float(bar.low) <= price_req <= float(bar.high) and price_req > 0:
                        qty = float(po.get("quantity", 0.0) or 0.0)
                        lev = int(po.get("leverage", 0) or 0)
                        notional = float(po.get("notional", 0.0) or 0.0)
                        side_s = str(po.get("side", "") or "").upper()
                        tier = str(po.get("tier", "") or "").upper()
                        omega = float(po.get("omega", 0.0) or 0.0)
                        ssum = by_symbol.setdefault(sym, _empty_symbol_summary())
                        trader.set_actual_leverage(float(lev))
                        trader.confirm_open_filled(entry_time=float(ts_ms / 1000.0), quantity=float(qty))
                        positions[sym] = {
                            "entry_price": float(price_req),
                            "qty": float(qty),
                            "side": str(side_s),
                            "entry_tier": str(tier),
                            "notional": float(notional),
                            "leverage": int(lev),
                            "signal_ts_ms": int(po.get("signal_ts_ms", 0) or 0),
                            "fill_ts_ms": int(ts_ms),
                            "trend_alignment": str(po.get("trend_alignment", "") or ""),
                            "bias_at_open": str(po.get("bias_at_open", "") or ""),
                            "open_factors": dict(po.get("open_factors") or {}),
                        }
                        executed += 1
                        ssum["executed_opens"] = int(ssum.get("executed_opens", 0)) + 1
                        align = str(po.get("trend_alignment", "") or "")
                        if align == "trend_follow":
                            trend_follow_opens_total += 1
                            ssum["trend_follow_opens"] = int(ssum.get("trend_follow_opens", 0)) + 1
                        elif align == "countertrend":
                            countertrend_opens_total += 1
                            ssum["countertrend_opens"] = int(ssum.get("countertrend_opens", 0)) + 1
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=int(ts_ms),
                                    symbol=sym,
                                    event=str(po.get("event", "") or ""),
                                    action="filled",
                                    side=side_s,
                                    tier=tier,
                                    omega=omega,
                                    entry_price=float(price_req),
                                    entry_price_requested=float(price_req),
                                    signal_ts_ms=int(po.get("signal_ts_ms", 0) or 0),
                                    fill_ts_ms=int(ts_ms),
                                    trend_alignment=str(po.get("trend_alignment", "") or ""),
                                    bias_at_open=str(po.get("bias_at_open", "") or ""),
                                    signal_bias=str((po.get("open_factors") or {}).get("signal_bias", "") or ""),
                                    trend_bias_lab=str((po.get("open_factors") or {}).get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str((po.get("open_factors") or {}).get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float((po.get("open_factors") or {}).get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float((po.get("open_factors") or {}).get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float((po.get("open_factors") or {}).get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float((po.get("open_factors") or {}).get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float((po.get("open_factors") or {}).get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float((po.get("open_factors") or {}).get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float((po.get("open_factors") or {}).get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float((po.get("open_factors") or {}).get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float((po.get("open_factors") or {}).get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float((po.get("open_factors") or {}).get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float((po.get("open_factors") or {}).get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float((po.get("open_factors") or {}).get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float((po.get("open_factors") or {}).get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float((po.get("open_factors") or {}).get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool((po.get("open_factors") or {}).get("open_is_event", False)),
                                    open_vpe_decision=str((po.get("open_factors") or {}).get("open_vpe_decision", "") or ""),
                                    notional=float(notional),
                                    leverage=int(lev),
                                    quantity=float(qty),
                                )
                            )
                        pending_orders.pop(sym, None)
                        order_filled += 1
                    elif expire_ts > 0 and int(ts_ms) >= int(expire_ts):
                        ssum = by_symbol.setdefault(sym, _empty_symbol_summary())
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["OrderNotFilled"] = int(reason_counter.get("OrderNotFilled", 0)) + 1
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=int(ts_ms),
                                    symbol=sym,
                                    event=str(po.get("event", "") or ""),
                                    action="canceled",
                                    side=str(po.get("side", "") or ""),
                                    tier=str(po.get("tier", "") or ""),
                                    omega=float(po.get("omega", 0.0) or 0.0),
                                    entry_price=float(po.get("entry_price", 0.0) or 0.0),
                                    entry_price_requested=float(po.get("entry_price", 0.0) or 0.0),
                                    signal_ts_ms=int(po.get("signal_ts_ms", 0) or 0),
                                    fill_ts_ms=0,
                                    trend_alignment=str(po.get("trend_alignment", "") or ""),
                                    bias_at_open=str(po.get("bias_at_open", "") or ""),
                                    trend_bias_lab=str((po.get("open_factors") or {}).get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str((po.get("open_factors") or {}).get("trend_alignment_lab", "") or ""),
                                    reason="OrderNotFilled",
                                    notional=float(po.get("notional", 0.0) or 0.0),
                                    leverage=int(po.get("leverage", 0) or 0),
                                    quantity=float(po.get("quantity", 0.0) or 0.0),
                                )
                            )
                        trader.abort_open()
                        pending_orders.pop(sym, None)
                        order_canceled += 1
            try:
                evts = trader.on_bar(bar) or []
            except Exception as exc:
                reason = f"TraderError:{type(exc).__name__}"
                reason_counter[reason] = int(reason_counter.get(reason, 0)) + 1
                continue

            if ts_ms < start_ms:
                for e in evts:
                    ev_name = str(getattr(getattr(e, "event", ""), "value", getattr(e, "event", "")) or "")
                    if ev_name in {EventType.OPEN_LONG.value, EventType.OPEN_SHORT.value}:
                        trader.abort_open()
                continue

            for e in evts:
                ev_name = str(getattr(getattr(e, "event", ""), "value", getattr(e, "event", "")) or "")
                side_obj = getattr(e, "side", None)
                side_s = str(getattr(side_obj, "value", side_obj) or "").upper()
                tier = str(getattr(trader, "signal_tier", "") or "").upper()
                omega = float(getattr(trader, "_cur_omega", 0.0) or 0.0)
                ssum = by_symbol.setdefault(sym, _empty_symbol_summary())

                if ev_name in {EventType.OPEN_LONG.value, EventType.OPEN_SHORT.value}:
                    if sym == "BTCUSDT":
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["BTC_MASTER_ONLY"] = int(reason_counter.get("BTC_MASTER_ONLY", 0)) + 1
                        trader.abort_open()
                        continue
                    tier_counter[tier if tier in tier_counter else ""] = int(tier_counter.get(tier if tier in tier_counter else "", 0)) + 1
                    entry_px = float(getattr(e, "entry_price", 0.0) or 0.0)
                    notional = float(max_notional_usd_per_trade or 0.0)
                    qty = float(notional / entry_px) if notional > 0.0 and entry_px > 0.0 else 0.0
                    open_factors = collect_open_factors(trader, side_s, tier, omega, entry_px, ts_ms)
                    symbol_bias = str(open_factors.get("signal_bias", "") or "")
                    trend_alignment = str(open_factors.get("trend_alignment", "") or "")
                    if str(tier) and str(tier).upper() not in set(str(allow_tiers or "SAB").upper()):
                        rejected += 1
                        ssum["rejected_opens"] = int(ssum.get("rejected_opens", 0)) + 1
                        reason_counter["TierGate"] = int(reason_counter.get("TierGate", 0)) + 1
                        trader.abort_open()
                        continue
                    if enable_order_matching:
                        ttl = max(1, int(order_ttl_bars or 0))
                        pending_orders[sym] = {
                            "event": ev_name,
                            "side": side_s,
                            "tier": tier,
                            "omega": float(omega),
                            "entry_price": float(entry_px),
                            "notional": float(notional),
                            "leverage": int(default_leverage),
                            "quantity": float(qty),
                            "signal_ts_ms": int(ts_ms),
                            "trend_alignment": str(trend_alignment),
                            "bias_at_open": str(symbol_bias),
                            "open_factors": dict(open_factors),
                            "min_fill_ts_ms": int(ts_ms + 180000),
                            "expire_ts_ms": int(ts_ms + ttl * 180000),
                        }
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=int(ts_ms),
                                    symbol=sym,
                                    event=ev_name,
                                    action="submitted",
                                    side=side_s,
                                    tier=tier,
                                    omega=omega,
                                    entry_price=float(entry_px),
                                    entry_price_requested=float(entry_px),
                                    signal_ts_ms=int(ts_ms),
                                    fill_ts_ms=0,
                                    trend_alignment=str(trend_alignment),
                                    bias_at_open=str(symbol_bias),
                                    signal_bias=str(open_factors.get("signal_bias", "") or ""),
                                    trend_bias_lab=str(open_factors.get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str(open_factors.get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float(open_factors.get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float(open_factors.get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float(open_factors.get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float(open_factors.get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float(open_factors.get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float(open_factors.get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float(open_factors.get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float(open_factors.get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float(open_factors.get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float(open_factors.get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float(open_factors.get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float(open_factors.get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float(open_factors.get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float(open_factors.get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool(open_factors.get("open_is_event", False)),
                                    open_vpe_decision=str(open_factors.get("open_vpe_decision", "") or ""),
                                    notional=float(notional),
                                    leverage=int(default_leverage),
                                    quantity=float(qty),
                                )
                            )
                        order_submitted += 1
                    else:
                        trader.set_actual_leverage(float(default_leverage))
                        trader.confirm_open_filled(entry_time=float(ts_ms / 1000.0), quantity=float(qty))
                        positions[sym] = {
                            "entry_price": float(entry_px),
                            "qty": float(qty),
                            "side": str(side_s),
                            "entry_tier": str(tier),
                            "notional": float(notional),
                            "leverage": int(default_leverage),
                            "signal_ts_ms": int(ts_ms),
                            "fill_ts_ms": int(ts_ms),
                            "trend_alignment": str(trend_alignment),
                            "bias_at_open": str(symbol_bias),
                            "open_factors": dict(open_factors),
                        }
                        executed += 1
                        ssum["executed_opens"] = int(ssum.get("executed_opens", 0)) + 1
                        if trend_alignment == "trend_follow":
                            trend_follow_opens_total += 1
                            ssum["trend_follow_opens"] = int(ssum.get("trend_follow_opens", 0)) + 1
                        elif trend_alignment == "countertrend":
                            countertrend_opens_total += 1
                            ssum["countertrend_opens"] = int(ssum.get("countertrend_opens", 0)) + 1
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=int(ts_ms),
                                    symbol=sym,
                                    event=ev_name,
                                    action="executed",
                                    side=side_s,
                                    tier=tier,
                                    omega=omega,
                                    entry_price=float(entry_px),
                                    entry_price_requested=float(entry_px),
                                    signal_ts_ms=int(ts_ms),
                                    fill_ts_ms=int(ts_ms),
                                    trend_alignment=str(trend_alignment),
                                    bias_at_open=str(symbol_bias),
                                    signal_bias=str(open_factors.get("signal_bias", "") or ""),
                                    trend_bias_lab=str(open_factors.get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str(open_factors.get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float(open_factors.get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float(open_factors.get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float(open_factors.get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float(open_factors.get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float(open_factors.get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float(open_factors.get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float(open_factors.get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float(open_factors.get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float(open_factors.get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float(open_factors.get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float(open_factors.get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float(open_factors.get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float(open_factors.get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float(open_factors.get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool(open_factors.get("open_is_event", False)),
                                    open_vpe_decision=str(open_factors.get("open_vpe_decision", "") or ""),
                                    notional=float(notional),
                                    leverage=int(default_leverage),
                                    quantity=float(qty),
                                )
                            )
                    continue

                if ev_name.startswith("CLOSE_") or ev_name.startswith("REDUCE_"):
                    closes += 1
                    close_px = float(getattr(e, "close_price", 0.0) or getattr(e, "exit_price", 0.0) or row.get("close", 0.0) or 0.0)
                    ratio = float(getattr(e, "close_ratio", 1.0) or 1.0)
                    ratio_eff = max(0.0, min(1.0, ratio if ratio > 0 else 1.0))
                    pos = positions.get(sym) or {}
                    ep = float(pos.get("entry_price", 0.0) or 0.0)
                    qty0 = float(pos.get("qty", 0.0) or 0.0)
                    pside = str(pos.get("side", side_s) or "").upper()
                    dpx = (close_px - ep) if pside == "LONG" else (ep - close_px)
                    realized = float(dpx * qty0 * ratio_eff)
                    realized_total += realized
                    ssum["close_events"] = int(ssum.get("close_events", 0)) + 1
                    ssum["realized_pnl_usd"] = float(ssum.get("realized_pnl_usd", 0.0) or 0.0) + float(realized)
                    is_full_metrics_close = bool(ev_name.startswith("CLOSE_") and ratio_eff >= 0.999)
                    if is_full_metrics_close:
                        ssum["full_close_events"] = int(ssum.get("full_close_events", 0)) + 1
                    elif ev_name.startswith("CLOSE_"):
                        ssum["partial_close_events"] = int(ssum.get("partial_close_events", 0)) + 1
                    if is_full_metrics_close:
                        try:
                            pr = float(getattr(e, "pnl_r", 0.0) or 0.0)
                        except Exception:
                            pr = 0.0
                        prs_portfolio.append(pr)
                        prs_by_symbol.setdefault(sym, []).append(pr)
                        emit_pos = dict(pos)
                        positions.pop(sym, None)
                        try:
                            trader.force_flatten()
                            trader.confirm_flatten_complete()
                        except Exception:
                            pass
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=ts_ms,
                                    symbol=sym,
                                    event=ev_name,
                                    action="executed",
                                    side=pside,
                                    tier=str(emit_pos.get("entry_tier", tier) or tier),
                                    omega=omega,
                                    close_price=float(close_px),
                                    realized_pnl_usd=float(realized),
                                    reason=str(getattr(e, "reason", "") or ""),
                                    trend_alignment=str(emit_pos.get("trend_alignment", "") or ""),
                                    bias_at_open=str(emit_pos.get("bias_at_open", "") or ""),
                                    signal_bias=str((emit_pos.get("open_factors") or {}).get("signal_bias", "") or ""),
                                    trend_bias_lab=str((emit_pos.get("open_factors") or {}).get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str((emit_pos.get("open_factors") or {}).get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float((emit_pos.get("open_factors") or {}).get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float((emit_pos.get("open_factors") or {}).get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float((emit_pos.get("open_factors") or {}).get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float((emit_pos.get("open_factors") or {}).get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float((emit_pos.get("open_factors") or {}).get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float((emit_pos.get("open_factors") or {}).get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float((emit_pos.get("open_factors") or {}).get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float((emit_pos.get("open_factors") or {}).get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float((emit_pos.get("open_factors") or {}).get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float((emit_pos.get("open_factors") or {}).get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float((emit_pos.get("open_factors") or {}).get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float((emit_pos.get("open_factors") or {}).get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float((emit_pos.get("open_factors") or {}).get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float((emit_pos.get("open_factors") or {}).get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool((emit_pos.get("open_factors") or {}).get("open_is_event", False)),
                                    open_vpe_decision=str((emit_pos.get("open_factors") or {}).get("open_vpe_decision", "") or ""),
                                    notional=float(emit_pos.get("notional", 0.0) or 0.0),
                                    leverage=int(emit_pos.get("leverage", 0) or 0),
                                    quantity=float(qty0),
                                    close_ratio=float(ratio_eff),
                                )
                            )
                    else:
                        pos["qty"] = float(qty0) * (1.0 - ratio_eff)
                        n0 = float(pos.get("notional", 0.0) or 0.0)
                        pos["notional"] = float(n0) * (1.0 - ratio_eff)
                        positions[sym] = pos
                        if emit_events:
                            events.append(
                                StrategyChainEvent(
                                    ts_ms=ts_ms,
                                    symbol=sym,
                                    event=ev_name,
                                    action="executed",
                                    side=pside,
                                    tier=str(pos.get("entry_tier", tier) or tier),
                                    omega=omega,
                                    close_price=float(close_px),
                                    realized_pnl_usd=float(realized),
                                    reason=str(getattr(e, "reason", "") or ""),
                                    trend_alignment=str(pos.get("trend_alignment", "") or ""),
                                    bias_at_open=str(pos.get("bias_at_open", "") or ""),
                                    signal_bias=str((pos.get("open_factors") or {}).get("signal_bias", "") or ""),
                                    trend_bias_lab=str((pos.get("open_factors") or {}).get("trend_bias_lab", "") or ""),
                                    trend_alignment_lab=str((pos.get("open_factors") or {}).get("trend_alignment_lab", "") or ""),
                                    open_v_ratio=coerce_float((pos.get("open_factors") or {}).get("open_v_ratio", 0.0), 0.0),
                                    open_k_ratio=coerce_float((pos.get("open_factors") or {}).get("open_k_ratio", 0.0), 0.0),
                                    open_e_ratio=coerce_float((pos.get("open_factors") or {}).get("open_e_ratio", 0.0), 0.0),
                                    open_vol_ratio=coerce_float((pos.get("open_factors") or {}).get("open_vol_ratio", 0.0), 0.0),
                                    open_kappa_mom5=coerce_float((pos.get("open_factors") or {}).get("open_kappa_mom5", 0.0), 0.0),
                                    open_atr=coerce_float((pos.get("open_factors") or {}).get("open_atr", 0.0), 0.0),
                                    open_adx=coerce_float((pos.get("open_factors") or {}).get("open_adx", 0.0), 0.0),
                                    open_pdi=coerce_float((pos.get("open_factors") or {}).get("open_pdi", 0.0), 0.0),
                                    open_mdi=coerce_float((pos.get("open_factors") or {}).get("open_mdi", 0.0), 0.0),
                                    open_ema50=coerce_float((pos.get("open_factors") or {}).get("open_ema50", 0.0), 0.0),
                                    open_ema200=coerce_float((pos.get("open_factors") or {}).get("open_ema200", 0.0), 0.0),
                                    open_ema200_slope_pct=coerce_float((pos.get("open_factors") or {}).get("open_ema200_slope_pct", 0.0), 0.0),
                                    open_h_max_4h=coerce_float((pos.get("open_factors") or {}).get("open_h_max_4h", 0.0), 0.0),
                                    open_l_min_4h=coerce_float((pos.get("open_factors") or {}).get("open_l_min_4h", 0.0), 0.0),
                                    open_is_event=bool((pos.get("open_factors") or {}).get("open_is_event", False)),
                                    open_vpe_decision=str((pos.get("open_factors") or {}).get("open_vpe_decision", "") or ""),
                                    notional=float(pos.get("notional", 0.0) or 0.0),
                                    leverage=int(pos.get("leverage", 0) or 0),
                                    quantity=float(qty0),
                                    close_ratio=float(ratio_eff),
                                )
                            )

            if ts_ms >= start_ms and trader is not None:
                rr = str(getattr(trader, "_last_open_block_reason", "") or "").strip()
                b = _normalize_open_block_bucket(rr)
                if b:
                    reject_bucket_by_symbol[sym][b] += 1
                    reject_raw_by_symbol[sym][rr] += 1
                    reason_counter[b] = int(reason_counter.get(b, 0)) + 1

    years_total = float(end_ms - start_ms) / 1000.0 / 86400.0 / 365.25 if end_ms > start_ms else 0.0

    portfolio_open_blocks = Counter()
    for _sym, ctr in reject_bucket_by_symbol.items():
        portfolio_open_blocks.update(ctr)

    gate_penetration: dict[str, Any] = {
        "method": "post_on_bar_last_open_block_reason",
        "window": "live_only_ts_ms>=window_start",
        "excluded_noise": ["No_Edge_Trigger", ""],
        "interpretation": (
            "每根 K 线在 V4LiveTrader.on_bar 之后采样 _last_open_block_reason；"
            "表示「本 bar 末信号层给出的未开仓原因桶」，非成交 counterfactual。"
        ),
        "counterfactual_usd": {
            "saved_loss_usd": None,
            "missed_profit_usd": None,
            "net_effect_usd": None,
            "status": "requires_shadow_replay_per_gate",
        },
        "portfolio_open_block_by_bucket": dict(portfolio_open_blocks.most_common(50)),
        "by_symbol": {
            sym: {
                "open_block_bar_hits_by_bucket": dict(reject_bucket_by_symbol.get(sym, Counter()).most_common(40)),
                "open_block_bar_hits_total": int(sum(reject_bucket_by_symbol.get(sym, Counter()).values())),
                "top_raw_block_reasons": [
                    {"reason": k, "count": int(v)} for k, v in reject_raw_by_symbol.get(sym, Counter()).most_common(12)
                ],
                "close_breakdown": {
                    "close_events": int((by_symbol.get(sym) or {}).get("close_events", 0) or 0),
                    "full_closes": int((by_symbol.get(sym) or {}).get("full_close_events", 0) or 0),
                    "partial_closes": int((by_symbol.get(sym) or {}).get("partial_close_events", 0) or 0),
                    "roundtrips_in_metrics": int(len(prs_by_symbol.get(sym, []))),
                },
            }
            for sym in sorted(symbols)
        },
    }
    report = {
        "meta": {
            "replay_feed_dir": str(replay_feed_dir or ""),
            "window_start_utc": _fmt_utc_ms(start_ms),
            "window_end_utc": _fmt_utc_ms(end_ms),
            "warmup_bars": int(warmup_bars),
            "allow_tiers": str(allow_tiers),
            "daily_top_n": int(daily_top_n or 0),
            "enable_btc_master_gate": bool(enable_btc_master_gate),
            "enable_grm": bool(enable_grm),
            "wallet_balance_usd": float(wallet_balance_usd or 0.0),
            "default_leverage": int(default_leverage or 0),
            "max_notional_usd_per_trade": float(max_notional_usd_per_trade or 0.0),
            "signal_tier_s_omega": float(signal_tier_s_omega or 0.0),
            "signal_tier_a_omega": float(signal_tier_a_omega or 0.0),
            "strict_live_parity": bool(strict_live_parity),
            "symbols_in_feed": sorted([s for s in symbols if s in series_by_symbol]),
            "symbols_configured": sorted(list(traders.keys())),
            "symbols_missing_config": sorted([s for s in symbols if s not in traders]),
            "data_load_skips": data_load_skips[:200],
            "data_select_skips": [],
            "config_load_errors": config_load_errors[:200],
        },
        "summary": {
            "executed_opens": int(executed),
            "trend_follow_opens": int(trend_follow_opens_total),
            "countertrend_opens": int(countertrend_opens_total),
            "rejected_opens": int(rejected),
            "close_events": int(closes),
            "realized_pnl_usd_total": float(realized_total),
            "tier_counts": dict(tier_counter),
            "top_reject_reasons": sorted(reason_counter.items(), key=lambda kv: kv[1], reverse=True)[:30],
            "open_block_bar_hits_portfolio_total": int(sum(portfolio_open_blocks.values())),
            "order_matching": {
                "enabled": bool(enable_order_matching),
                "order_submitted": int(order_submitted),
                "order_filled": int(order_filled),
                "order_canceled": int(order_canceled),
                "pending_left": int(len(pending_orders)),
                "ttl_bars": int(order_ttl_bars or 0),
            },
            "grm": {},
        },
        "gate_penetration": gate_penetration,
        "by_symbol": [
            {
                "symbol": sym,
                "executed_opens": int(v.get("executed_opens", 0) or 0),
                "trend_follow_opens": int(v.get("trend_follow_opens", 0) or 0),
                "countertrend_opens": int(v.get("countertrend_opens", 0) or 0),
                "rejected_opens": int(v.get("rejected_opens", 0) or 0),
                "close_events": int(v.get("close_events", 0) or 0),
                "full_close_events": int(v.get("full_close_events", 0) or 0),
                "partial_close_events": int(v.get("partial_close_events", 0) or 0),
                "realized_pnl_usd": float(v.get("realized_pnl_usd", 0.0) or 0.0),
                "open_block_bar_hits_total": int(
                    sum((reject_bucket_by_symbol.get(sym) or Counter()).values())
                ),
            }
            for sym, v in sorted(by_symbol.items(), key=lambda kv: kv[0])
        ],
        "metrics": {
            "portfolio": _to_gate_metrics(prs_portfolio, years_total, risk_pct=0.05),
            "by_symbol": {
                sym: _to_gate_metrics(
                    prs,
                    years_total,
                    risk_pct=float(getattr(traders.get(sym), "risk_pct", 0.05) or 0.05) if traders.get(sym) is not None else 0.05,
                )
                for sym, prs in sorted(prs_by_symbol.items(), key=lambda kv: kv[0])
            },
            "n_close_events": int(len(prs_portfolio)),
            "span_days": round((end_ms - start_ms) / 1000.0 / 86400.0, 1) if end_ms > start_ms else 0.0,
        },
        "events": [asdict(x) for x in events] if emit_events else [],
    }
    return report


def write_strategy_chain_report(report: dict[str, Any], out_path: str) -> str:
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(p.resolve())


__all__ = [
    "run_strategy_chain",
    "write_strategy_chain_report",
]
