#!/usr/bin/env python3
"""24-coin COMBINED portfolio backtest on the HTF triple-engine path.

Walks time across symbols. Each symbol uses RegimeRouter + V4LiveTrader MR +
TrendContinuationEngine (same bar logic as engine.backtest.bt_triple_engine).
PortfolioOpenGate applies live 7/4 concurrency across the book.

This is NOT strategy_chain. Do not overwrite docs/baselines/combined_portfolio/latest.json.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import traceback
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


CLOSE_TYPES = None  # filled after imports


def _pin_live_like_env(*, allow_tiers: str, max_total: int, max_same: int) -> None:
    os.environ["V5_BT_TRIPLE_ENGINE"] = "1"
    os.environ["OPEN_ALLOW_TIERS"] = str(allow_tiers)
    os.environ["V5_MAX_CONCURRENT_POSITIONS"] = str(int(max_total))
    os.environ["V5_MAX_SAME_DIRECTION"] = str(int(max_same))
    os.environ.setdefault("V5_BACKTEST_FUNDING_ENABLE", "1")
    os.environ.setdefault("V5_BACKTEST_FUNDING_RATE_8H", "0.0001")
    os.environ.setdefault("V5_HTF_WARMUP_BARS", "1600")
    os.environ["BACKTEST_START_DATE"] = "2026-07-23T00:00:00+00:00"
    os.environ["BACKTEST_END_DATE"] = "2026-08-22T00:00:00+00:00"


def _parse_iso_ms(s: str) -> int:
    raw = str(s).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _iso_ms(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).isoformat()


def _apply_funding(pnl_r: float, *, hold_bars: int, entry_price: float, risk_sd: float, side: str) -> float:
    try:
        from engine.funding_fee import funding_enabled, funding_r_penalty
    except Exception:
        return float(pnl_r)
    if not funding_enabled():
        return float(pnl_r)
    pen = float(
        funding_r_penalty(
            hold_bars=int(hold_bars),
            entry_price=float(entry_price),
            risk_sd=float(risk_sd),
            side_long=str(side).upper() == "LONG",
        )
        or 0.0
    )
    return float(pnl_r) - float(pen)


def main() -> None:
    ap = argparse.ArgumentParser(description="Portfolio-constrained HTF triple-engine replay")
    ap.add_argument("--allow-tiers", default="SAB")
    ap.add_argument("--max-total", type=int, default=7)
    ap.add_argument("--max-same", type=int, default=4)
    ap.add_argument("--start", default="2026-07-23T00:00:00+00:00")
    ap.add_argument("--end", default="2026-08-22T00:00:00+00:00", help="Exclusive UTC end")
    ap.add_argument("--symbols", default="", help="Comma USDT symbols; default coin_registry 24")
    ap.add_argument("--out", default="")
    ap.add_argument("--progress-every", type=int, default=2000)
    args = ap.parse_args()

    _pin_live_like_env(allow_tiers=args.allow_tiers, max_total=args.max_total, max_same=args.max_same)
    os.environ["BACKTEST_START_DATE"] = str(args.start)
    os.environ["BACKTEST_END_DATE"] = str(args.end)

    from engine.direction_fuse import DirectionFuse
    from engine.coin_registry import default_symbols_usdt, symbol_to_coin, strategy_path
    from engine.funding_fee import funding_enabled, funding_rate_8h
    from engine.live.open_quality import coerce_omega, trend_min_omega
    from engine.portfolio_gates import PortfolioOpenGate
    from engine.regime_router import RegimeRouter, decision_from_trader
    from engine.trader import BTCDirectionManager, Bar, EventType, Side, V4LiveTrader
    from engine.trend_continuation_engine import TrendContinuationEngine
    from run_v5 import load_data

    global CLOSE_TYPES
    CLOSE_TYPES = {
        EventType.CLOSE_STOP,
        EventType.CLOSE_TRAIL,
        EventType.CLOSE_MAX_RR,
        EventType.CLOSE_TIMEOUT,
        EventType.CLOSE_DRAWDOWN_TP,
        EventType.CLOSE_BTC_REVERSAL,
        EventType.CLOSE_LOGIC_KILL,
        EventType.CLOSE_TIME_DECAY,
        EventType.CLOSE_TREND_INVALIDATE,
        EventType.CLOSE_GHOST_GUARD,
        EventType.REDUCE_PRINCIPAL_OUT,
        EventType.REDUCE_BTC_REVERSAL,
    }

    start_ms = _parse_iso_ms(args.start)
    end_ms = _parse_iso_ms(args.end)
    if end_ms <= start_ms:
        raise SystemExit("end must be after start")

    if str(args.symbols or "").strip():
        symbols = [s.strip().upper() for s in str(args.symbols).split(",") if s.strip()]
    else:
        symbols = default_symbols_usdt(only_with_config=True)

    t_run0 = time.time()
    failures: list[dict] = []

    DirectionFuse.reset()
    BTCDirectionManager.reset()
    try:
        from engine.live.btc_observer import feed_ohlcv, reset as reset_obs, current_bias

        reset_obs()
    except Exception as exc:
        feed_ohlcv = None  # type: ignore
        current_bias = None  # type: ignore
        failures.append({"where": "btc_observer_import", "error": repr(exc)})

    btc_rows: list[dict] = []
    try:
        btc_df = load_data("BTC")
        btc_rows = list(btc_df.iter_rows(named=True))
    except Exception as exc:
        failures.append({"where": "load_btc", "error": repr(exc)})
        btc_rows = []
    btc_i = 0

    gate = PortfolioOpenGate(
        max_total=int(args.max_total),
        max_same_direction=int(args.max_same),
        allow_tiers=str(args.allow_tiers),
    )

    books: dict[str, dict] = {}
    costs: dict[str, float] = {}

    for sym in symbols:
        coin = symbol_to_coin(sym)
        try:
            df = load_data(coin)
            rows = list(df.iter_rows(named=True))
            cfg_path = str(strategy_path(coin))
            trader = V4LiveTrader.from_config(cfg_path, coin=coin)
            trader._router_enforce_override = True
            router = RegimeRouter()
            costs[sym] = float(getattr(trader, "cost_per_side", 0.0) or 0.0)

            def _make_hook(tr=trader, c=coin, rt=router):
                def _hook():
                    bias = "FLAT"
                    if current_bias is not None:
                        try:
                            bias = str(current_bias() or "FLAT")
                        except Exception:
                            bias = "FLAT"
                    return decision_from_trader(
                        tr,
                        symbol=str(c or ""),
                        price=float(getattr(tr, "_cur_price", 0.0) or 0.0),
                        btc_bias=bias,
                        router=rt,
                    )

                return _hook

            trader._router_classify_hook = _make_hook()
            books[sym] = {
                "coin": coin,
                "trader": trader,
                "trend": TrendContinuationEngine(),
                "rows": rows,
                "i": 0,
                "open_state": None,
                "n_rows": len(rows),
            }
            print(f"[load] {sym} rows={len(rows)} cost_per_side={costs[sym]}", flush=True)
        except Exception as exc:
            failures.append({"where": f"load:{sym}", "error": repr(exc), "tb": traceback.format_exc()[-800:]})
            print(f"[load-FAIL] {sym} {exc}", flush=True)

    if not books:
        raise SystemExit("no symbols loaded")

    ts_set: set[int] = set()
    for b in books.values():
        for r in b["rows"]:
            ts_set.add(int(r["timestamp"]))
    timeline = sorted(ts_set)
    print(f"[timeline] symbols={len(books)}/{len(symbols)} bars={len(timeline)}", flush=True)

    executed_opens = 0
    close_events = 0
    rejected_opens = 0
    max_positions_open = 0
    reason_counter: Counter[str] = Counter()
    opens: list[dict] = []
    closes: list[dict] = []
    rejects: list[dict] = []
    first_win_ts = None
    last_win_ts = None

    def _bias() -> str:
        if current_bias is None:
            return "FLAT"
        try:
            return str(current_bias() or "FLAT")
        except Exception:
            return "FLAT"

    def _feed_btc(ts: int) -> None:
        nonlocal btc_i
        if feed_ohlcv is None:
            return
        while btc_i < len(btc_rows) and int(btc_rows[btc_i]["timestamp"]) <= ts:
            br = btc_rows[btc_i]
            try:
                feed_ohlcv(
                    timestamp=int(br["timestamp"]),
                    open_=float(br["open"]),
                    high=float(br["high"]),
                    low=float(br["low"]),
                    close=float(br["close"]),
                    volume=float(br.get("volume") or 0.0),
                )
            except Exception:
                pass
            btc_i += 1

    def _record_reject(ts: int, sym: str, side: str, reason: str, source: str, in_window: bool) -> None:
        nonlocal rejected_opens
        if not in_window:
            return
        rejected_opens += 1
        reason_counter[reason] += 1
        if reason in {"MaxTotalPositions", "MaxSameDirection", "DuplicateSymbol", "TierGate", "InvalidOpen"}:
            gate._bump(reason)
        rejects.append(
            {
                "ts": int(ts),
                "symbol": sym,
                "side": side,
                "reason": reason,
                "engine_source": source,
            }
        )

    def _try_gate_open(ts: int, sym: str, side: str, tier: str, source: str, in_window: bool) -> bool:
        if not in_window:
            return False
        ok, reason = gate.can_open(sym, side, tier)
        if not ok:
            _record_reject(ts, sym, side, reason, source, True)
            return False
        return True

    def _consume(sym: str, trader, events, row, in_window: bool, open_state_box: dict) -> None:
        nonlocal executed_opens, close_events, max_positions_open
        confirmed = False
        for evt in events:
            if evt.event in {EventType.OPEN_LONG, EventType.OPEN_SHORT}:
                side = "LONG" if evt.event == EventType.OPEN_LONG else "SHORT"
                tier = str(getattr(trader, "signal_tier", "") or getattr(evt, "signal_tier", "") or "B")
                src = str(getattr(evt, "engine_source", "") or "MR")
                if (not in_window) or (not _try_gate_open(int(row["timestamp"]), sym, side, tier, src, in_window)):
                    try:
                        trader.abort_open()
                    except Exception:
                        pass
                    open_state_box["open_state"] = None
                    continue
                if not confirmed and not bool(getattr(trader._position, "confirmed", False)):
                    trader.confirm_open_filled(entry_time=float(int(row["timestamp"])) / 1000.0, quantity=1.0)
                    confirmed = True
                gate.register_open(sym, side)
                max_positions_open = max(max_positions_open, gate.open_count())
                executed_opens += 1
                st = {
                    "side": side,
                    "signal_ts": int(row["timestamp"]),
                    "entry_ts": int(row["timestamp"]),
                    "entry_price": float(getattr(evt, "entry_price", 0.0) or 0.0),
                    "stop_loss": float(getattr(evt, "stop_loss", 0.0) or 0.0),
                    "risk_distance": float(getattr(evt, "risk_distance", 0.0) or 0.0),
                    "engine_source": src,
                    "regime": str(getattr(evt, "regime", "") or ""),
                    "tier": tier,
                }
                open_state_box["open_state"] = st
                opens.append({"symbol": sym, **st})
            elif evt.event in CLOSE_TYPES:
                if in_window:
                    close_events += 1
                pnl_r = float(getattr(evt, "pnl_r", 0.0) or 0.0)
                st = open_state_box.get("open_state") or {}
                ep = float(st.get("entry_price") or getattr(evt, "entry_price", 0.0) or 0.0)
                rd = float(st.get("risk_distance") or 0.0)
                side = str(st.get("side") or "")
                et = int(st.get("entry_ts") or row["timestamp"])
                xt = int(row["timestamp"])
                hold_bars = int(max(0, (xt - et) // 180000)) if et and xt >= et else 0
                if in_window:
                    pnl_r = _apply_funding(pnl_r, hold_bars=hold_bars, entry_price=ep, risk_sd=rd, side=side)
                    rec = {
                        "symbol": sym,
                        "coin": symbol_to_coin(sym),
                        "side": side,
                        "engine_source": str(getattr(evt, "engine_source", "") or st.get("engine_source") or ""),
                        "regime": str(getattr(evt, "regime", "") or st.get("regime") or ""),
                        "signal_ts": int(st.get("signal_ts") or row["timestamp"]),
                        "entry_ts": et,
                        "exit_ts": xt,
                        "entry_price": ep,
                        "exit_price": float(getattr(evt, "close_price", 0.0) or 0.0),
                        "event": str(getattr(evt.event, "value", evt.event) or ""),
                        "pnl_r": float(pnl_r),
                        "hold_bars": hold_bars,
                    }
                    closes.append(rec)
                if float(getattr(evt, "close_ratio", 1.0) or 1.0) >= 0.999:
                    open_state_box["open_state"] = None
                    gate.release(sym)

    n_ts = len(timeline)
    for k, ts in enumerate(timeline, start=1):
        in_window = start_ms <= ts < end_ms
        if in_window:
            if first_win_ts is None:
                first_win_ts = ts
            last_win_ts = ts
        _feed_btc(ts)
        for sym in symbols:
            book = books.get(sym)
            if book is None:
                continue
            i = book["i"]
            rows = book["rows"]
            if i >= book["n_rows"]:
                continue
            row = rows[i]
            if int(row["timestamp"]) != ts:
                continue
            book["i"] = i + 1
            trader = book["trader"]
            trend = book["trend"]
            try:
                bar = Bar(
                    timestamp=int(row["timestamp"]),
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row["volume"]),
                )
                events = trader.on_bar(bar)
                _consume(sym, trader, events, row, in_window, book)
            except Exception as exc:
                failures.append({"where": f"on_bar:{sym}", "ts": int(ts), "error": repr(exc)})
                continue

            d = getattr(trader, "_router_decision", None)
            reserved = bool(getattr(trader, "mr_entry_reserved", lambda: trader.has_position)())
            if (not trader.has_position) and (not reserved) and d is not None and bool(getattr(d, "trend_allowed", False)):
                atr = float(getattr(trader, "_cur_atr", 0.0) or 0.0)
                if atr == atr and atr > 0:
                    snap = None
                    try:
                        snap = trader._htf.snapshot()
                    except Exception:
                        snap = None
                    try:
                        _st, sig = trend.on_bar(
                            regime=str(getattr(d, "regime", "") or ""),
                            bar_idx=int(getattr(trader, "_bar_idx", 0) or 0),
                            open_=float(bar.open),
                            high=float(bar.high),
                            low=float(bar.low),
                            close=float(bar.close),
                            ema50=float(getattr(trader, "_ema_50", 0.0) or 0.0),
                            ema200=float(getattr(trader, "_ema_200", 0.0) or 0.0),
                            atr=atr,
                            vol_ratio=float(getattr(trader, "_cur_vol_ratio", 1.0) or 1.0),
                            htf_ema20=float(getattr(snap, "ema20_4h", 0.0) or 0.0) if snap else 0.0,
                            htf_ema50=float(getattr(snap, "ema50_4h", 0.0) or 0.0) if snap else 0.0,
                            htf_atr=float(getattr(snap, "atr_4h", 0.0) or 0.0) if snap else 0.0,
                            btc_bias=_bias(),
                            symbol=book["coin"],
                        )
                    except Exception as exc:
                        failures.append({"where": f"trend:{sym}", "ts": int(ts), "error": repr(exc)})
                        sig = None
                    if sig is not None:
                        om = coerce_omega(getattr(trader, "_cur_omega", None))
                        try:
                            min_om = float(trend_min_omega())
                        except Exception:
                            min_om = 0.0
                        omega_ok = math.isfinite(om) and om > 0 and (min_om <= 0 or om >= min_om)
                        if not omega_ok:
                            try:
                                trend.release_unfilled(reason="omega_reject")
                            except Exception:
                                pass
                            _record_reject(ts, sym, str(sig.side), "TrendOmegaReject", "TREND", in_window)
                        else:
                            side = str(sig.side)
                            tier = str(getattr(trader, "signal_tier", "") or "B")
                            if (not in_window) or (not _try_gate_open(ts, sym, side, tier, "TREND", in_window)):
                                try:
                                    trend.release_unfilled(reason="portfolio_gate" if in_window else "warmup")
                                except Exception:
                                    pass
                            else:
                                sd = Side.LONG if side == "LONG" else Side.SHORT
                                cps = float(getattr(trader, "cost_per_side", 0.0) or 0.0)
                                ep_raw = float(sig.entry_price)
                                ep = ep_raw * (1.0 + cps) if sd == Side.LONG else ep_raw * (1.0 - cps)
                                sl = float(sig.stop_loss)
                                rd = abs(ep - sl) if sl else atr
                                trader.seed_trend_position(
                                    side=sd,
                                    entry_price=ep,
                                    stop_loss=sl,
                                    risk_distance=rd,
                                    entry_price_raw=ep_raw,
                                    breakout_price=float(getattr(sig, "breakout_price", 0.0) or 0.0),
                                    regime=str(getattr(d, "regime", "") or ""),
                                    confirmed=True,
                                    entry_time=float(int(row["timestamp"]) ) / 1000.0,
                                )
                                gate.register_open(sym, side)
                                max_positions_open = max(max_positions_open, gate.open_count())
                                executed_opens += 1
                                st = {
                                    "side": side,
                                    "signal_ts": int(row["timestamp"]),
                                    "entry_ts": int(row["timestamp"]),
                                    "entry_price": ep,
                                    "stop_loss": sl,
                                    "risk_distance": rd,
                                    "engine_source": "TREND",
                                    "regime": str(getattr(d, "regime", "") or ""),
                                    "tier": tier,
                                }
                                book["open_state"] = st
                                opens.append({"symbol": sym, **st})
            elif d is None or not bool(getattr(d, "trend_allowed", False)):
                if not trader.has_position:
                    try:
                        trend.reset(reason="regime_exit")
                    except Exception:
                        pass

        if args.progress_every > 0 and (k % int(args.progress_every) == 0 or k == n_ts):
            print(
                "[progress] %d/%d ts=%s open_book=%d exec=%d rej=%d closes=%d max_open=%d elapsed=%.1fs"
                % (
                    k,
                    n_ts,
                    _iso_ms(ts),
                    gate.open_count(),
                    executed_opens,
                    rejected_opens,
                    close_events,
                    max_positions_open,
                    time.time() - t_run0,
                ),
                flush=True,
            )

    for sym, book in books.items():
        st = book.get("open_state")
        if not st:
            continue
        rows = book["rows"]
        last = None
        for r in reversed(rows):
            if start_ms <= int(r["timestamp"]) < end_ms:
                last = r
                break
        if last is None:
            failures.append({"where": f"eod:{sym}", "error": "no window bar for open position"})
            continue
        ep = float(st.get("entry_price") or 0.0)
        rd = float(st.get("risk_distance") or 0.0)
        px = float(last.get("close") or 0.0)
        side = str(st.get("side") or "")
        if ep > 0 and rd > 0 and px > 0:
            pnl = (px - ep) / rd if side == "LONG" else (ep - px) / rd
        else:
            pnl = None
        if pnl is None:
            failures.append({"where": f"eod:{sym}", "error": "cannot mark EOD without price/risk"})
            continue
        et = int(st.get("entry_ts") or last["timestamp"])
        xt = int(last["timestamp"])
        hold_bars = int(max(0, (xt - et) // 180000)) if et and xt >= et else 0
        pnl = _apply_funding(float(pnl), hold_bars=hold_bars, entry_price=ep, risk_sd=rd, side=side)
        close_events += 1
        closes.append(
            {
                "symbol": sym,
                "coin": book["coin"],
                "side": side,
                "engine_source": str(st.get("engine_source") or ""),
                "regime": str(st.get("regime") or ""),
                "signal_ts": int(st.get("signal_ts") or last["timestamp"]),
                "entry_ts": et,
                "exit_ts": xt,
                "entry_price": ep,
                "exit_price": px,
                "event": "EOD_MARK",
                "pnl_r": round(float(pnl), 4),
                "hold_bars": hold_bars,
            }
        )
        gate.release(sym)

    def _split(src: str) -> dict:
        xs = [c for c in closes if str(c.get("engine_source") or "").upper() == src]
        rs = [float(c["pnl_r"]) for c in xs if c.get("pnl_r") is not None]
        n_open = sum(1 for o in opens if str(o.get("engine_source") or "").upper() == src)
        out: dict = {
            "executed_opens": n_open,
            "close_events": len(xs),
            "trades_with_pnl_r": len(rs),
        }
        if rs:
            out["total_R"] = float(sum(rs))
            out["avg_R"] = float(sum(rs) / len(rs))
            out["wins"] = int(sum(1 for r in rs if r > 0))
            out["win_rate"] = float(out["wins"] / len(rs))
        else:
            out["total_R"] = 0.0 if len(xs) == 0 else None
            out["avg_R"] = None
            out["wins"] = 0
            out["win_rate"] = None
        return out

    all_r = [float(c["pnl_r"]) for c in closes if c.get("pnl_r") is not None]
    by_coin: dict[str, dict] = {}
    for c in closes:
        coin = str(c.get("coin") or "")
        by_coin.setdefault(coin, {"n": 0, "total_R": 0.0, "MR_R": 0.0, "TREND_R": 0.0, "MR_n": 0, "TREND_n": 0})
        by_coin[coin]["n"] += 1
        if c.get("pnl_r") is not None:
            by_coin[coin]["total_R"] += float(c["pnl_r"])
            src = str(c.get("engine_source") or "").upper()
            if src == "MR":
                by_coin[coin]["MR_R"] += float(c["pnl_r"])
                by_coin[coin]["MR_n"] += 1
            elif src == "TREND":
                by_coin[coin]["TREND_R"] += float(c["pnl_r"])
                by_coin[coin]["TREND_n"] += 1

    hours_requested = (end_ms - start_ms) / 3600000.0
    hours_data = None
    if first_win_ts is not None and last_win_ts is not None:
        hours_data = (int(last_win_ts) - int(first_win_ts)) / 3600000.0

    portfolio_gate_rejects = {
        k: int(v)
        for k, v in gate.reject_counts.items()
        if k in {"MaxTotalPositions", "MaxSameDirection", "DuplicateSymbol", "TierGate"}
    }

    runtime_s = time.time() - t_run0
    missing = [s for s in symbols if s not in books]

    realized = {"value": float(sum(all_r)), "units": "R"} if all_r else ({"value": 0.0, "units": "R"} if not closes else {"value": None, "units": "R"})

    report = {
        "engine": "bt_triple_engine_portfolio_wrapper",
        "engine_path": "RegimeRouter + V4LiveTrader MR + TrendContinuationEngine (HTF rules, HYPE ADX-hold in trader._maybe_trend_native_exit)",
        "not_strategy_chain": True,
        "window": {
            "start": str(args.start),
            "end_exclusive": str(args.end),
            "hours_requested": hours_requested,
            "first_data_ts": _iso_ms(first_win_ts) if first_win_ts else None,
            "last_data_ts": _iso_ms(last_win_ts) if last_win_ts else None,
            "hours_data_span": hours_data,
            "timeline_bars": len(timeline),
        },
        "symbols": symbols,
        "symbols_loaded": [s for s in symbols if s in books],
        "symbols_failed_to_load": missing,
        "constraints": {
            "max_total": int(args.max_total),
            "max_same_direction": int(args.max_same),
            "allow_tiers": str(args.allow_tiers),
            "funding_enabled": "1" if funding_enabled() else "0",
            "funding_rate_8h": float(funding_rate_8h()) if funding_enabled() else 0.0,
            "funding_applied_on_close": bool(funding_enabled()),
            "slippage_model": "per_coin_golden_cost_model",
            "cost_per_side_by_symbol": costs,
            "warmup": "indicator-only: opens aborted before window; book starts flat",
            "htf_warmup_bars_env": os.environ.get("V5_HTF_WARMUP_BARS"),
        },
        "summary": {
            "executed_opens": int(executed_opens),
            "rejected_opens": int(rejected_opens),
            "close_events": int(close_events),
            "max_positions_open": int(max_positions_open),
            "realized_pnl": realized,
            "realized_pnl_usd": None,
            "realized_pnl_usd_note": "triple-engine book is R-native (qty=1); USD omitted rather than faked",
            "portfolio_gate_rejects": portfolio_gate_rejects,
            "top_reject_reasons": reason_counter.most_common(30),
            "mr_vs_trend": {
                "MR": _split("MR"),
                "TREND": _split("TREND"),
            },
            "by_coin": by_coin,
        },
        "runtime_sec": runtime_s,
        "failures": failures[:200],
        "failure_count": len(failures),
    }

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        outp = Path(args.out)
        if not outp.is_absolute():
            outp = ROOT / outp
        outp.parent.mkdir(parents=True, exist_ok=True)
        outp.write_text(text, encoding="utf-8")
        print(f"[wrote] {outp}", flush=True)
    print(text)
    print(
        "[done] runtime=%.1fs exec=%d close=%d rej=%d max_open=%d"
        % (runtime_s, executed_opens, close_events, rejected_opens, max_positions_open),
        flush=True,
    )


if __name__ == "__main__":
    main()
