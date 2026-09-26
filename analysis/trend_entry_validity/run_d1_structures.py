"""D1 read-only replay: three trend entry structure families vs native 4H pullback.

OFFLINE ONLY. Does not grant permission or change production.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

PREREG = json.loads((ROOT / "tests/fixtures/trend_entry_validity/tev1_preregistration.json").read_text(encoding="utf-8"))
for k, v in PREREG.get("frozen_env", {}).items():
    if k != "note":
        os.environ[k] = str(v)
os.environ["V5_STRATEGY_PARITY_MODE"] = "1"

from analysis.trend_entry_validity.run_tev1_reachability import (  # noqa: E402
    COST_PCT,
    UNIVERSE,
    WARMUP,
    as_of_extension,
    as_of_target,
    build_btc_bias,
    load_parquet_bars,
    post_hoc,
)

HORIZON = int(PREREG["post_hoc_section"]["horizon_bars_3m"])
EXTENDED_ATR4H = 3.0
RR_MIN = 1.0
SETUP_EXPIRY_BARS = 40
BAR_MS = 180_000


def _vwap(bars: list[dict], end: int, win: int = 48) -> float:
    seg = bars[max(0, end - win + 1): end + 1]
    vol = sum(b["volume"] for b in seg)
    if vol <= 0:
        return float(bars[end]["close"])
    return sum(b["close"] * b["volume"] for b in seg) / vol


def _atr3m(bars: list[dict], end: int, win: int = 14) -> float:
    seg = bars[max(1, end - win): end + 1]
    if len(seg) < 2:
        return 0.0
    trs = []
    for i in range(1, len(seg)):
        h, l, pc = seg[i]["high"], seg[i]["low"], seg[i - 1]["close"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / len(trs) if trs else 0.0


@dataclass
class Setup:
    family: str
    side: str
    setup_idx: int
    setup_ts_ms: int
    entry_ref: float
    invalidation: float
    extension_at_entry: float | None
    extension_atr4h: float | None
    target_pct: float | None
    target_source: str
    rr_after_cost: float | None
    expiry_bar: int

    def to_dict(self, post: dict) -> dict[str, Any]:
        return {
            "family": self.family,
            "side": self.side,
            "setup_time": time.strftime("%Y-%m-%d %H:%M", time.localtime(self.setup_ts_ms / 1000)),
            "setup_ts_ms": self.setup_ts_ms,
            "entry_reference": self.entry_ref,
            "invalidation_level": self.invalidation,
            "extension_at_entry": self.extension_at_entry,
            "extension_atr4h": self.extension_atr4h,
            "target_space_pct": self.target_pct,
            "target_source": self.target_source,
            "cost_adjusted_RR": self.rr_after_cost,
            "expiry_bars": SETUP_EXPIRY_BARS,
            "post_hoc": post,
        }


def scan_symbol(coin: str, bars: list[dict], window_start_ms: int, htf: dict[int, tuple[float, float]]) -> list[dict]:
    """htf: bar_ts -> (ema20_4h, atr_4h) from trader replay."""
    out: list[dict] = []
    last_bo_idx = -999
    for i in range(WARMUP, len(bars) - 2):
        ts = int(bars[i]["timestamp"])
        if ts < window_start_ms:
            continue
        c, h, l = bars[i]["close"], bars[i]["high"], bars[i]["low"]
        e20, atr4 = htf.get(ts, (0.0, 0.0))
        if e20 <= 0 or atr4 <= 0:
            continue
        ext4 = (c - e20) / atr4
        if ext4 >= EXTENDED_ATR4H:
            continue  # no chase setups in extended zone
        ref = float(bars[i + 1]["open"])
        past = bars[: i + 1]
        ext_pct = as_of_extension(past, "LONG", ref)

        # --- fresh_breakout ---
        look = 80
        seg = bars[i - look:i]
        rh = max(b["high"] for b in seg)
        if c > rh * 1.001 and bars[i]["volume"] >= sum(b["volume"] for b in seg[-20:]) / 20.0:
            inval = min(rh, l) - 0.35 * atr4
            tgt, tsrc = as_of_target(past, "LONG", ref)
            idist = (ref - inval) / ref if inval > 0 else None
            rr = ((tgt - COST_PCT) / idist) if (isinstance(tgt, float) and idist and idist > 0) else None
            if rr is not None and rr >= RR_MIN:
                s = Setup("fresh_breakout", "LONG", i, ts, ref, inval, ext_pct, ext4, tgt, tsrc, rr, i + SETUP_EXPIRY_BARS)
                out.append(s.to_dict(post_hoc(bars[i + 1: i + 1 + HORIZON], "LONG", ref, inval, tgt)))
                last_bo_idx = i

        # --- shallow_pullback (needs recent breakout, no 4h deep touch) ---
        if last_bo_idx >= i - 120 and l > e20 and i > last_bo_idx + 3:
            vwap = _vwap(bars, i)
            atr3 = _atr3m(bars, i)
            if l <= vwap and c >= vwap + 0.15 * max(atr3, atr4 * 0.05):
                inval = min(l, vwap) - 0.35 * atr4
                tgt, tsrc = as_of_target(past, "LONG", ref)
                idist = (ref - inval) / ref if inval > 0 else None
                rr = ((tgt - COST_PCT) / idist) if (isinstance(tgt, float) and idist and idist > 0) else None
                if rr is not None and rr >= RR_MIN:
                    s = Setup("shallow_pullback", "LONG", i, ts, ref, inval, ext_pct, ext4, tgt, tsrc, rr, i + SETUP_EXPIRY_BARS)
                    out.append(s.to_dict(post_hoc(bars[i + 1: i + 1 + HORIZON], "LONG", ref, inval, tgt)))

        # --- compression_rebreak ---
        comp = bars[i - 30:i]
        if len(comp) >= 30:
            ch, cl = max(b["high"] for b in comp), min(b["low"] for b in comp)
            if (ch - cl) <= 0.6 * atr4 and c > ch:
                base = min(b["low"] for b in bars[i - 200:i])
                if base > 0 and (c - base) / base >= 0.02:
                    inval = cl - 0.35 * atr4
                    tgt, tsrc = as_of_target(past, "LONG", ref)
                    idist = (ref - inval) / ref if inval > 0 else None
                    rr = ((tgt - COST_PCT) / idist) if (isinstance(tgt, float) and idist and idist > 0) else None
                    if rr is not None and rr >= RR_MIN:
                        s = Setup("compression_rebreak", "LONG", i, ts, ref, inval, ext_pct, ext4, tgt, tsrc, rr, i + SETUP_EXPIRY_BARS)
                        out.append(s.to_dict(post_hoc(bars[i + 1: i + 1 + HORIZON], "LONG", ref, inval, tgt)))
    return out


def htf_map(coin: str, bars: list[dict]) -> dict[int, tuple[float, float]]:
    from engine.regime_router import decision_from_trader
    from engine.trader import Bar, V4LiveTrader

    cfg = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    if not cfg.exists():
        return {}
    t = V4LiveTrader.from_config(str(cfg), coin=coin)
    m: dict[int, tuple[float, float]] = {}
    for b in bars:
        t.on_bar(Bar(timestamp=str(b["timestamp"]), open=b["open"], high=b["high"],
                     low=b["low"], close=b["close"], volume=b["volume"]))
        try:
            snap = t._htf.snapshot()
            e20 = float(getattr(snap, "ema20_4h", 0.0) or 0.0)
            a4 = float(getattr(snap, "atr_4h", 0.0) or 0.0)
        except Exception:
            e20, a4 = 0.0, 0.0
        m[int(b["timestamp"])] = (e20, a4)
    return m


def summarize(rows: list[dict]) -> dict[str, Any]:
    by_f: dict[str, list[dict]] = {}
    for r in rows:
        by_f.setdefault(r["family"], []).append(r)

    def fam_stats(xs: list[dict]) -> dict[str, Any]:
        if not xs:
            return {"n": 0}
        rr = [float(x["cost_adjusted_RR"]) for x in xs if isinstance(x.get("cost_adjusted_RR"), (int, float))]
        rr_ge1 = [r for r in rr if r >= RR_MIN]
        pre_ext = [
            x for x in xs
            if isinstance(x.get("extension_atr4h"), (int, float)) and float(x["extension_atr4h"]) < EXTENDED_ATR4H
        ]
        inv_first = sum(1 for x in xs if (x.get("post_hoc") or {}).get("first_touch") == "INVALIDATION")
        tgt_first = sum(1 for x in xs if (x.get("post_hoc") or {}).get("first_touch") == "TARGET")
        intrabar = sum(1 for x in xs if (x.get("post_hoc") or {}).get("first_touch") == "INTRABAR_UNKNOWN")
        neither = sum(1 for x in xs if (x.get("post_hoc") or {}).get("first_touch") == "NEITHER")
        fake = sum(1 for x in xs if (x.get("post_hoc") or {}).get("mae_pct", 0) > 0.03 and (x.get("post_hoc") or {}).get("mfe_pct", 0) < 0.01)
        mae = [(x.get("post_hoc") or {}).get("mae_pct") for x in xs if (x.get("post_hoc") or {}).get("mae_pct") is not None]
        mfe = [(x.get("post_hoc") or {}).get("mfe_pct") for x in xs if (x.get("post_hoc") or {}).get("mfe_pct") is not None]
        return {
            "n": len(xs),
            "process_note": "candidates_in_one_window_are_one_market_process_not_independent_draws",
            "rr_computable_n": len(rr),
            "rr_ge_1_n": len(rr_ge1),
            "rr_ge_1_rate": round(len(rr_ge1) / len(rr), 3) if rr else None,
            "rr_median": sorted(rr)[len(rr) // 2] if rr else None,
            "pre_extension_n": len(pre_ext),
            "pre_extension_rate": round(len(pre_ext) / len(xs), 3) if xs else None,
            "invalidation_first_n": inv_first,
            "target_first_n": tgt_first,
            "intrabar_unknown_n": intrabar,
            "neither_n": neither,
            "invalidation_first_rate": round(inv_first / len(xs), 3),
            "target_first_rate": round(tgt_first / len(xs), 3),
            "intrabar_unknown_rate": round(intrabar / len(xs), 3),
            "fake_breakout_proxy_rate": round(fake / len(xs), 3),
            "mae_median": sorted(mae)[len(mae) // 2] if mae else None,
            "mfe_median": sorted(mfe)[len(mfe) // 2] if mfe else None,
        }

    return {f: fam_stats(v) for f, v in by_f.items()}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--label", required=True)
    ap.add_argument("--coins", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    def _ms(s: str) -> int:
        return int(time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M")) * 1000)

    start_ms, end_ms = _ms(args.start), _ms(args.end)
    coins = [c.strip().upper() for c in args.coins.split(",") if c.strip()] or list(UNIVERSE)
    all_rows: list[dict] = []
    for coin in coins:
        bars = load_parquet_bars(coin, start_ms, end_ms)
        if len(bars) < WARMUP + 50:
            continue
        hm = htf_map(coin, bars)
        for r in scan_symbol(coin, bars, start_ms, hm):
            r["symbol"] = f"{coin}USDT"
            all_rows.append(r)

    result = {
        "program": "D1_STRUCTURE_REPLAY",
        "label": args.label,
        "window": {"start": args.start, "end": args.end},
        "rr_min": RR_MIN,
        "extended_skip_atr4h": EXTENDED_ATR4H,
        "summary_by_family": summarize(all_rows),
        "rows": all_rows,
    }
    out = Path(args.out) if args.out else ROOT / "analysis/trend_entry_validity_tev1_20260918" / f"d1_{args.label}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"wrote {out} setups={len(all_rows)}")
    print(json.dumps(result["summary_by_family"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
