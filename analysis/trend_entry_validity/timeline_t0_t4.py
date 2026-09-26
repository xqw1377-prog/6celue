"""Per-symbol T2 / T3 / T4 timeline for the trend-handover counterfactual.

T0 and T1 come from production log evidence (extract_live_timeline.py).
Here, strictly as-of each closed bar:
  T3  first bar the existing classifier would permit the trend world
  T2  first bar the existing native trend engine produced an executable setup
      (invalidation present, as-of target space present, R:R after cost >= 1)
  T4  first bar the symbol is already EXTENDED

Read-only. No lookahead: every field uses bars up to and including that bar,
and the reference price is the next bar's open.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from analysis.trend_entry_validity.run_tev1_reachability import (  # noqa: E402
    COST_PCT,
    UNIVERSE,
    WARMUP,
    _ext_atr,
    as_of_extension,
    as_of_target,
    build_btc_bias,
    load_parquet_bars,
    load_rest_bars,
    post_hoc,
)

# Declared measurement labels for this diagnostic; not production thresholds.
EXTENDED_ATR4H = 3.0
RR_EXECUTABLE_MIN = 1.0
HORIZON = 480


def run_symbol(coin: str, bars: list[dict], btc_bias_at: dict[int, str], window_start_ms: int) -> dict:
    from engine.regime_router import decision_from_trader
    from engine.trader import Bar, V4LiveTrader
    from engine.trend_continuation_engine import TrendContinuationEngine

    cfg = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    if not cfg.exists():
        return {"symbol": f"{coin}USDT", "status": "SKIPPED_NO_CONFIG"}
    trader = V4LiveTrader.from_config(str(cfg), coin=coin)
    fsm = TrendContinuationEngine()
    symbol = f"{coin}USDT"

    out: dict = {
        "symbol": symbol, "status": "OK",
        "T3_classifier_signal_counterfactual": None,
        "T3_production": {
            "T3_portfolio_permission": "NEVER",
            "T3_trend_fsm_started": "NEVER",
            "T3_executable_candidate": "NEVER",
        },
        "T2_native_signal_any": None,
        "T2_executable_setup": None,
        "T4_extended": None,
        "native_signals": [],
        "extension_at_window_start": None,
        "stages_seen": {},
    }
    stages: dict[str, int] = {}

    for i, b in enumerate(bars):
        trader.on_bar(Bar(timestamp=str(b["timestamp"]), open=b["open"], high=b["high"],
                          low=b["low"], close=b["close"], volume=b["volume"]))
        bias = btc_bias_at.get(int(b["timestamp"]), "FLAT")
        dec = decision_from_trader(trader, symbol=symbol, price=float(b["close"]), btc_bias=bias)
        if dec is None:
            continue
        try:
            snap = trader._htf.snapshot()
        except Exception:
            snap = None
        st, sig = fsm.on_bar(
            regime=str(dec.regime), bar_idx=int(getattr(trader, "_bar_idx", i) or i),
            open_=float(b["open"]), high=float(b["high"]), low=float(b["low"]), close=float(b["close"]),
            ema50=float(getattr(trader, "_ema_50", 0.0) or 0.0),
            ema200=float(getattr(trader, "_ema_200", 0.0) or 0.0),
            atr=float(getattr(trader, "_cur_atr", 0.0) or 0.0),
            vol_ratio=float(getattr(trader, "_cur_vol_ratio", 1.0) or 1.0),
            htf_ema20=float(getattr(snap, "ema20_4h", 0.0) or 0.0) if snap is not None else 0.0,
            htf_ema50=float(getattr(snap, "ema50_4h", 0.0) or 0.0) if snap is not None else 0.0,
            htf_atr=float(getattr(snap, "atr_4h", 0.0) or 0.0) if snap is not None else 0.0,
            btc_bias=bias, symbol=symbol,
        )
        ts = int(b["timestamp"])
        if ts < int(window_start_ms) or i + 1 >= len(bars):
            continue
        stages[str(st.stage)] = stages.get(str(st.stage), 0) + 1

        hhmm = time.strftime("%m-%d %H:%M", time.localtime(ts / 1000))
        ref = float(bars[i + 1]["open"])
        side_dir = "LONG" if dec.regime == "STRONG_UP" else ("SHORT" if dec.regime == "STRONG_DOWN" else "LONG")

        if out["extension_at_window_start"] is None:
            out["extension_at_window_start"] = {
                "time": hhmm,
                "from_extreme_pct": as_of_extension(bars[: i + 1], "LONG", ref),
                "atr4h": _ext_atr(snap, "LONG", ref),
            }

        ext4 = _ext_atr(snap, side_dir, ref)
        if out["T4_extended"] is None and isinstance(ext4, (int, float)) and ext4 >= EXTENDED_ATR4H:
            out["T4_extended"] = {
                "time": hhmm, "extension_atr4h": ext4,
                "from_extreme_pct": as_of_extension(bars[: i + 1], side_dir, ref),
            }

        if out["T3_classifier_signal_counterfactual"] is None and bool(dec.trend_allowed):
            out["T3_classifier_signal_counterfactual"] = {
                "time": hhmm, "regime": dec.regime, "score": dec.score,
                "trend_strength": dec.trend_strength, "btc_bias": bias,
                "extension_atr4h": ext4,
                "note": "counterfactual RegimeRouter only; production portfolio permit was NEVER",
            }

        if sig is None:
            continue

        inval = float(sig.stop_loss) if sig.stop_loss else None
        inval_dist = abs(ref - inval) / ref if (inval and ref > 0) else None
        tgt, tgt_src = as_of_target(bars[: i + 1], sig.side, ref)
        rr = (tgt - COST_PCT) / inval_dist if (isinstance(tgt, float) and inval_dist) else None
        row = {
            "time": hhmm, "side": sig.side, "exec_ref_price": ref,
            "invalidation_price": inval,
            "invalidation_dist_pct": round(inval_dist, 5) if inval_dist else None,
            "extension_atr4h": ext4,
            "target_space_pct": round(tgt, 5) if isinstance(tgt, float) else None,
            "target_source": tgt_src,
            "rr_after_cost": round(rr, 3) if rr is not None else None,
            "post_hoc": post_hoc(bars[i + 1: i + 1 + HORIZON], sig.side, ref, inval, tgt),
        }
        out["native_signals"].append(row)
        if out["T2_native_signal_any"] is None:
            out["T2_native_signal_any"] = row
        if out["T2_executable_setup"] is None and rr is not None and rr >= RR_EXECUTABLE_MIN:
            out["T2_executable_setup"] = row

    out["stages_seen"] = stages
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--coins", default="")
    ap.add_argument("--source", choices=["parquet", "rest"], default="rest")
    ap.add_argument("--label", default="dev_today")
    args = ap.parse_args()

    def _ms(s: str) -> int:
        return int(time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M")) * 1000)

    start_ms, end_ms = _ms(args.start), _ms(args.end)
    coins = [c.strip().upper() for c in args.coins.split(",") if c.strip()] or list(UNIVERSE)
    loader = load_parquet_bars if args.source == "parquet" else (
        lambda c, s, e: load_rest_bars(f"{c}USDT", s, e)
    )

    btc_bars = loader("BTC", start_ms, end_ms)
    btc_bias_at = build_btc_bias(btc_bars)
    print(f"[T0-T4] btc_bars={len(btc_bars)} coins={len(coins)}")

    results = []
    for coin in coins:
        bars = loader(coin, start_ms, end_ms)
        if len(bars) < WARMUP // 2:
            results.append({"symbol": f"{coin}USDT", "status": "SKIPPED_INSUFFICIENT_BARS", "bars": len(bars)})
            continue
        try:
            r = run_symbol(coin, bars, btc_bias_at, start_ms)
        except Exception as e:
            r = {"symbol": f"{coin}USDT", "status": f"ERROR {type(e).__name__}: {e}"[:140]}
        results.append(r)
        t2 = (r.get("T2_executable_setup") or {}).get("time")
        t2a = (r.get("T2_native_signal_any") or {}).get("time")
        t3c = (r.get("T3_classifier_signal_counterfactual") or {}).get("time")
        t4 = (r.get("T4_extended") or {}).get("time")
        print(f"  {coin:<8} T3cls={t3c or '-':<12} T2any={t2a or '-':<12} T2exec={t2 or '-':<12} T4={t4 or '-':<12} "
              f"sigs={len(r.get('native_signals', []))} stages={r.get('stages_seen')}")

    out = {
        "labels": {"EXTENDED_ATR4H": EXTENDED_ATR4H, "RR_EXECUTABLE_MIN": RR_EXECUTABLE_MIN,
                   "note": "measurement labels for this diagnostic; not applied to production"},
        "window": {"start": args.start, "end": args.end, "source": args.source},
        "results": results,
    }
    p = ROOT / "analysis" / "trend_entry_validity_tev1_20260918" / f"t0_t4_{args.label}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nwrote {p}")


if __name__ == "__main__":
    main()
