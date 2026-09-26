"""Per-bar as-of trace for one symbol: why a candidate did or did not exist.

Read-only. Prints the exact state the live classifier and the native trend FSM
would have seen on each closed bar, with no forward information.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from analysis.trend_entry_validity.run_tev1_reachability import (  # noqa: E402
    build_btc_bias,
    load_parquet_bars,
    load_rest_bars,
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--from-time", default="", help="only print bars at/after this time")
    ap.add_argument("--to-time", default="")
    ap.add_argument("--source", choices=["parquet", "rest"], default="rest")
    ap.add_argument("--every", type=int, default=5, help="print every Nth bar unless state changes")
    args = ap.parse_args()

    def _ms(s: str) -> int:
        return int(time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M")) * 1000)

    start_ms, end_ms = _ms(args.start), _ms(args.end)
    lo = _ms(args.from_time) if args.from_time else start_ms
    hi = _ms(args.to_time) if args.to_time else end_ms

    loader = load_parquet_bars if args.source == "parquet" else (
        lambda c, s, e: load_rest_bars(f"{c}USDT", s, e)
    )
    btc_bars = loader("BTC", start_ms, end_ms)
    btc_bias_at = build_btc_bias(btc_bars)
    bars = loader(args.coin, start_ms, end_ms)
    print(f"[trace] {args.coin} bars={len(bars)} btc_bars={len(btc_bars)}")

    from engine.regime_router import decision_from_trader
    from engine.trader import Bar, V4LiveTrader
    from engine.trend_continuation_engine import TrendContinuationEngine

    coin = args.coin.upper()
    trader = V4LiveTrader.from_config(str(ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"), coin=coin)
    fsm = TrendContinuationEngine()
    symbol = f"{coin}USDT"

    last_key = ""
    n = 0
    for b in bars:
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
            regime=str(dec.regime), bar_idx=int(getattr(trader, "_bar_idx", 0) or 0),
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
        if not (lo <= ts <= hi):
            continue
        key = f"{dec.regime}|{dec.trend_allowed}|{st.stage}|{st.last_reason}|{bias}"
        n += 1
        if key != last_key or n % max(1, args.every) == 0:
            e20 = float(getattr(snap, "ema20_4h", 0.0) or 0.0) if snap is not None else 0.0
            atr4 = float(getattr(snap, "atr_4h", 0.0) or 0.0) if snap is not None else 0.0
            print(
                f"{time.strftime('%m-%d %H:%M', time.localtime(ts/1000))} "
                f"px={b['close']:.6g} reg={dec.regime:<12} allow={int(dec.trend_allowed)} "
                f"score={dec.score:+.3f} ts={dec.trend_strength:.2f} btc={bias:<8} "
                f"stage={st.stage:<9} reason={str(st.last_reason)[:34]:<34} "
                f"e20_4h={e20:.6g} atr4h={atr4:.6g}"
                + (f"  >>> SIGNAL {sig.side} entry={sig.entry_price:.6g} stop={sig.stop_loss:.6g}" if sig else "")
            )
            last_key = key


if __name__ == "__main__":
    main()
