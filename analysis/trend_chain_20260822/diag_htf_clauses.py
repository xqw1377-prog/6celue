# -*- coding: utf-8 -*-
"""Clause-level HTF STRONG diagnostic for last-3d window. Write-only under analysis/."""
from __future__ import annotations

import json
import math
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(r"C:\Users\xqw13\6celue_v5")
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
OUT = ROOT / "analysis" / "trend_chain_20260822"

os.environ["V5_HTF_WARMUP_BARS"] = "1600"
os.environ["V5_BT_TRIPLE_ENGINE"] = "1"
os.environ.setdefault("BACKTEST_START_DATE", "2026-08-19")
os.environ.setdefault("BACKTEST_END_DATE", "2026-08-22")

from run_v5 import load_data
from engine.coin_registry import COIN_MAP
from engine.htf_structure import HtfStructureTracker, htf_ret_threshold, adx_strong_min, adx_range_max
from engine.regime_router import RegimeRouter
from engine.trend_continuation_engine import TrendContinuationEngine
from engine.trader import V4LiveTrader, Bar
from engine.live.btc_observer import feed_ohlcv, reset as reset_obs, current_bias
from engine.alpha_override import BTCDirectionManager
from engine.live.open_quality import coerce_omega, trend_min_omega

TZ = timezone(timedelta(hours=8))
COINS = ["BTC", "ETH", "SOL", "HYPE", "ENA"]
WIN_START = datetime(2026, 8, 19, tzinfo=timezone.utc)
WIN_END = datetime(2026, 8, 23, tzinfo=timezone.utc)  # exclusive, matches load_data +1d


def _safe(v, default=0.0):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(x) or math.isnan(x) if False else (math.isnan(x) or math.isinf(x)):
        return default
    return x


def day_cst(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000.0, TZ).strftime("%Y-%m-%d")


def walk_coin(coin: str) -> dict:
    df = load_data(coin)
    cfg_path = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    trader = V4LiveTrader.from_config(str(cfg_path), coin=coin)
    router = RegimeRouter()
    trend = TrendContinuationEngine()
    BTCDirectionManager.reset()
    reset_obs()

    btc_rows = None
    btc_i = 0
    if coin.upper() != "BTC":
        btc_df = load_data("BTC")
        btc_rows = list(btc_df.iter_rows(named=True))

    ret_thr = htf_ret_threshold()
    adx_min = adx_strong_min()
    start_ms = int(WIN_START.timestamp() * 1000)
    end_ms = int(WIN_END.timestamp() * 1000)

    daily = {}
    def D(day):
        if day not in daily:
            daily[day] = {
                "bars": 0,
                "strong_up": 0,
                "strong_down": 0,
                "transition": 0,
                "range": 0,
                "fail_not_ready": 0,
                "fail_struct": 0,
                "fail_ema_slope": 0,
                "fail_ret72": 0,
                "fail_adx": 0,
                "fail_btc_router": 0,
                "fail_score_demote": 0,
                "want_up_ok": 0,
                "router_strong": 0,
                "cont_wait_breakout": 0,
                "cont_wait_htf": 0,
                "cont_btc": 0,
                "cont_spent": 0,
                "cont_wait_cont": 0,
                "cont_breakout_hold": 0,
                "cont_fired": 0,
                "omega_fail": 0,
                "ret72_vals": [],
                "adx_vals": [],
                "struct": Counter(),
                "router_reason": Counter(),
                "cont_reason": Counter(),
                "btc_bias": Counter(),
                "px0": None,
                "px1": None,
            }
        return daily[day]

    first_strong = None
    last_strong = None
    samples = []
    n_win = 0

    for row in df.iter_rows(named=True):
        ts = int(row["timestamp"])
        bar = Bar(
            timestamp=ts,
            open=float(row["open"]),
            high=float(row["high"]),
            low=float(row["low"]),
            close=float(row["close"]),
            volume=float(row["volume"]),
        )
        if btc_rows is not None:
            while btc_i < len(btc_rows) and int(btc_rows[btc_i]["timestamp"]) <= ts:
                br = btc_rows[btc_i]
                feed_ohlcv(
                    timestamp=int(br["timestamp"]),
                    open_=float(br["open"]),
                    high=float(br["high"]),
                    low=float(br["low"]),
                    close=float(br["close"]),
                    volume=float(br.get("volume") or 0.0),
                )
                btc_i += 1
        trader.on_bar(bar)
        snap = trader._htf.snapshot()
        bb = current_bias() if coin.upper() != "BTC" else current_bias()
        if coin.upper() == "BTC":
            try:
                from engine.live.btc_observer import _bias_from_snap
                bb = _bias_from_snap(snap, float(bar.close))
            except Exception:
                bb = current_bias()
        d = router.classify(
            ema50=float(getattr(trader, "_ema_50", 0.0) or 0.0),
            ema200=float(getattr(trader, "_ema_200", 0.0) or 0.0),
            atr=float(getattr(trader, "_cur_atr", 0.0) or 0.0) if getattr(trader, "_cur_atr", 0) == getattr(trader, "_cur_atr", 0) else 0.0,
            adx=float(getattr(trader, "_cur_adx", 0.0) or 0.0),
            btc_bias=bb,
            symbol=coin,
            price=float(bar.close),
            ret_72h=float(snap.ret_72h or 0.0),
            htf_structure=str(snap.structure or ""),
            ema50_4h=float(snap.ema50_4h or 0.0),
            ema200_4h=float(snap.ema200_4h or 0.0),
            ema_slope_4h=float(snap.ema_slope_4h or 0.0),
            htf_ready=bool(snap.ready),
        )

        if ts < start_ms or ts >= end_ms:
            continue
        n_win += 1
        day = day_cst(ts)
        rec = D(day)
        rec["bars"] += 1
        if rec["px0"] is None:
            rec["px0"] = float(bar.close)
        rec["px1"] = float(bar.close)
        rec["router_reason"][d.reason.split(";")[0][:80]] += 1
        rec["btc_bias"][str(bb)] += 1
        rec["struct"][str(snap.structure or "-")] += 1
        rec["ret72_vals"].append(float(snap.ret_72h or 0.0))
        rec["adx_vals"].append(float(d.adx or 0.0))

        if d.regime == "STRONG_UP":
            rec["strong_up"] += 1
            rec["router_strong"] += 1
            if first_strong is None:
                first_strong = ts
            last_strong = ts
        elif d.regime == "STRONG_DOWN":
            rec["strong_down"] += 1
            rec["router_strong"] += 1
            if first_strong is None:
                first_strong = ts
            last_strong = ts
        elif d.regime == "TRANSITION":
            rec["transition"] += 1
        else:
            rec["range"] += 1

        struct = str(snap.structure or "").upper()
        e50 = float(snap.ema50_4h or 0.0)
        e200 = float(snap.ema200_4h or 0.0)
        slope = float(snap.ema_slope_4h or 0.0)
        htf_up = struct == "HHHL" or (e50 > 0 and e200 > 0 and e50 > e200 and slope >= 0)
        htf_dn = struct == "LHLL" or (e50 > 0 and e200 > 0 and e50 < e200 and slope <= 0)
        ret = float(snap.ret_72h or 0.0)
        ret_up = ret >= ret_thr
        ret_dn = ret <= -ret_thr
        adx_v = float(d.adx or 0.0)
        adx_blocks = adx_v < adx_min
        want_up = bool(snap.ready and htf_up and ret_up)
        want_dn = bool(snap.ready and htf_dn and ret_dn)

        if not snap.ready:
            rec["fail_not_ready"] += 1
        if not (htf_up or htf_dn):
            rec["fail_struct"] += 1
            if not (e50 > 0 and e200 > 0 and ((e50 > e200 and slope >= 0) or (e50 < e200 and slope <= 0))):
                rec["fail_ema_slope"] += 1
        if not (ret_up or ret_dn):
            rec["fail_ret72"] += 1
        if (want_up or want_dn) and adx_blocks:
            rec["fail_adx"] += 1
        if want_up and not adx_blocks:
            rec["want_up_ok"] += 1
        if "btc_conflict" in d.reason:
            rec["fail_btc_router"] += 1
        if "strong_base_weak_score" in d.reason:
            rec["fail_score_demote"] += 1

        _st, sig = trend.on_bar(
            regime=str(d.regime or ""),
            bar_idx=int(getattr(trader, "_bar_idx", 0) or 0),
            open_=float(bar.open),
            high=float(bar.high),
            low=float(bar.low),
            close=float(bar.close),
            ema50=float(getattr(trader, "_ema_50", 0.0) or 0.0),
            ema200=float(getattr(trader, "_ema_200", 0.0) or 0.0),
            atr=float(getattr(trader, "_cur_atr", 0.0) or 0.0) if True else 0.0,
            vol_ratio=float(getattr(trader, "_cur_vol_ratio", 1.0) or 1.0),
            htf_ema20=float(snap.ema20_4h or 0.0),
            htf_ema50=float(snap.ema50_4h or 0.0),
            htf_atr=float(snap.atr_4h or 0.0),
            btc_bias=bb,
            symbol=coin,
        )
        lr = str(_st.last_reason or "")
        rec["cont_reason"][lr[:60]] += 1
        if "wait_breakout" in lr:
            rec["cont_wait_breakout"] += 1
        if "wait_htf" in lr:
            rec["cont_wait_htf"] += 1
        if "btc_not_aligned" in lr:
            rec["cont_btc"] += 1
        if "spent" in lr:
            rec["cont_spent"] += 1
        if "wait_continuation" in lr:
            rec["cont_wait_cont"] += 1
        if "breakout_holding" in lr:
            rec["cont_breakout_hold"] += 1
        if sig is not None:
            rec["cont_fired"] += 1
            om = coerce_omega(getattr(trader, "_cur_omega", None))
            try:
                min_om = float(trend_min_omega())
            except Exception:
                min_om = 0.0
            if not (math.isfinite(om) and om > 0 and (min_om <= 0 or om >= min_om)):
                rec["omega_fail"] += 1

        # noon CST sample
        dt = datetime.fromtimestamp(ts / 1000.0, TZ)
        if dt.hour == 12 and dt.minute < 3:
            samples.append({
                "t": dt.isoformat(),
                "px": float(bar.close),
                "regime": d.regime,
                "reason": d.reason,
                "ret72": ret,
                "ret24": float(snap.ret_24h or 0.0),
                "struct": struct,
                "ema50_4h": e50,
                "ema200_4h": e200,
                "slope": slope,
                "htf_up": htf_up,
                "ready": bool(snap.ready),
                "n_4h": int(snap.n_4h),
                "adx": adx_v,
                "adx_blocks": adx_blocks,
                "score": d.score,
                "ts3m": d.trend_strength,
                "btc": bb,
                "cont": lr,
                "want_up": want_up,
            })

    def summarize(rec):
        r72 = rec["ret72_vals"]
        adx = rec["adx_vals"]
        out = {k: v for k, v in rec.items() if k not in {"ret72_vals", "adx_vals", "struct", "router_reason", "cont_reason", "btc_bias"}}
        out["day_ret"] = None
        if rec["px0"] and rec["px1"]:
            out["day_ret"] = round(rec["px1"] / rec["px0"] - 1.0, 4)
        out["ret72_min"] = round(min(r72), 4) if r72 else None
        out["ret72_max"] = round(max(r72), 4) if r72 else None
        out["ret72_med"] = round(sorted(r72)[len(r72)//2], 4) if r72 else None
        out["adx_min"] = round(min(adx), 2) if adx else None
        out["adx_max"] = round(max(adx), 2) if adx else None
        out["adx_med"] = round(sorted(adx)[len(adx)//2], 2) if adx else None
        out["struct"] = dict(rec["struct"])
        out["router_reason_top"] = rec["router_reason"].most_common(5)
        out["cont_reason_top"] = rec["cont_reason"].most_common(8)
        out["btc_bias"] = dict(rec["btc_bias"])
        n = rec["bars"] or 1
        out["pct_strong"] = round(100.0 * rec["router_strong"] / n, 1)
        out["pct_fail_ret72"] = round(100.0 * rec["fail_ret72"] / n, 1)
        out["pct_fail_struct"] = round(100.0 * rec["fail_struct"] / n, 1)
        out["pct_fail_adx"] = round(100.0 * rec["fail_adx"] / n, 1)
        out["pct_want_up"] = round(100.0 * rec["want_up_ok"] / n, 1)
        return out

    return {
        "coin": coin,
        "n_win_bars": n_win,
        "first_strong_cst": datetime.fromtimestamp(first_strong/1000, TZ).isoformat() if first_strong else None,
        "last_strong_cst": datetime.fromtimestamp(last_strong/1000, TZ).isoformat() if last_strong else None,
        "ret_thr": ret_thr,
        "adx_min": adx_min,
        "daily": {k: summarize(v) for k, v in sorted(daily.items())},
        "noon_samples": samples,
    }


def main():
    all_out = {}
    for coin in COINS:
        print("WALK", coin, flush=True)
        all_out[coin] = walk_coin(coin)
        print(json.dumps({
            "coin": coin,
            "first_strong": all_out[coin]["first_strong_cst"],
            "daily": {d: {
                "pct_strong": x["pct_strong"],
                "pct_fail_ret72": x["pct_fail_ret72"],
                "pct_fail_struct": x["pct_fail_struct"],
                "pct_fail_adx": x["pct_fail_adx"],
                "pct_want_up": x["pct_want_up"],
                "day_ret": x["day_ret"],
                "ret72": [x["ret72_min"], x["ret72_med"], x["ret72_max"]],
                "adx": [x["adx_min"], x["adx_med"], x["adx_max"]],
                "fail_not_ready": x["fail_not_ready"],
                "fail_score": x["fail_score_demote"],
                "fail_btc_router": x["fail_btc_router"],
                "cont_fired": x["cont_fired"],
                "omega_fail": x["omega_fail"],
                "cont_btc": x["cont_btc"],
                "cont_wait_breakout": x["cont_wait_breakout"],
                "struct": x["struct"],
                "btc": x["btc_bias"],
                "reasons": x["router_reason_top"][:3],
            } for d, x in all_out[coin]["daily"].items()},
            "noon": all_out[coin]["noon_samples"],
        }, ensure_ascii=False, indent=2), flush=True)
    (OUT / "clause_diag_last3d.json").write_text(json.dumps(all_out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", OUT / "clause_diag_last3d.json")


if __name__ == "__main__":
    main()
