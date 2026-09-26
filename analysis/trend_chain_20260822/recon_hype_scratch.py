# -*- coding: utf-8 -*-
"""Reconstruct the exact HYPE TREND scratch 2026-08-20 00:00-01:42 CST."""
import json, os, sys, math
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(r"C:\Users\xqw13\6celue_v5")
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
os.environ["V5_HTF_WARMUP_BARS"] = "1600"
os.environ["V5_BT_TRIPLE_ENGINE"] = "1"
os.environ["BACKTEST_START_DATE"] = "2026-08-19"
os.environ["BACKTEST_END_DATE"] = "2026-08-22"

from run_v5 import load_data
from engine.coin_registry import COIN_MAP
from engine.htf_structure import htf_ret_threshold, adx_strong_min, adx_range_max
from engine.regime_router import RegimeRouter, decision_from_trader
from engine.trend_continuation_engine import TrendContinuationEngine
from engine.trader import V4LiveTrader, Bar
from engine.live.btc_observer import feed_ohlcv, reset as reset_obs, current_bias
from engine.alpha_override import BTCDirectionManager
from engine.market_regime_engine import classify_market_regime

TZ = timezone(timedelta(hours=8))
ENTRY = 1787155200000
EXIT = 1787161320000

def iso(ts):
    return datetime.fromtimestamp(ts/1000, TZ).isoformat()

def walk():
    coin = "HYPE"
    df = load_data(coin)
    cfg_path = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    trader = V4LiveTrader.from_config(str(cfg_path), coin=coin)
    router = RegimeRouter()
    BTCDirectionManager.reset()
    reset_obs()
    btc_df = load_data("BTC")
    btc_rows = list(btc_df.iter_rows(named=True))
    btc_i = 0
    ret_thr = htf_ret_threshold()
    adx_min = adx_strong_min()
    adx_hi = adx_range_max()
    print("thresholds", ret_thr, adx_min, adx_hi)

    samples = []
    for row in df.iter_rows(named=True):
        ts = int(row["timestamp"])
        bar = Bar(timestamp=ts, open=float(row["open"]), high=float(row["high"]),
                  low=float(row["low"]), close=float(row["close"]), volume=float(row["volume"]))
        while btc_i < len(btc_rows) and int(btc_rows[btc_i]["timestamp"]) <= ts:
            br = btc_rows[btc_i]
            feed_ohlcv(timestamp=int(br["timestamp"]), open_=float(br["open"]),
                       high=float(br["high"]), low=float(br["low"]),
                       close=float(br["close"]), volume=float(br.get("volume") or 0.0))
            btc_i += 1
        trader.on_bar(bar)
        snap = trader._htf.snapshot()
        bb = current_bias()
        d = decision_from_trader(trader, symbol=coin, price=float(bar.close), btc_bias=bb, router=router)

        if ts < ENTRY - 5*180000 or ts > EXIT + 5*180000:
            continue
        struct = str(snap.structure or "")
        e50 = float(snap.ema50_4h or 0)
        e200 = float(snap.ema200_4h or 0)
        slope = float(snap.ema_slope_4h or 0)
        ret72 = float(snap.ret_72h or 0)
        ret48 = float(snap.ret_48h or 0)
        ret24 = float(snap.ret_24h or 0)
        htf_up = struct == "HHHL" or (e50 > 0 and e200 > 0 and e50 > e200 and slope >= 0)
        htf_dn = struct == "LHLL" or (e50 > 0 and e200 > 0 and e50 < e200 and slope <= 0)
        adx = float(d.adx or 0)
        adx_exempt = abs(ret72) >= max(ret_thr*2, 0.08) or abs(ret48) >= max(ret_thr*2, 0.08)
        ema_still_up = e50 > 0 and e200 > 0 and e50 > e200 and slope >= 0
        rec = {
            "t": iso(ts),
            "ts": ts,
            "px": float(bar.close),
            "regime": d.regime,
            "reason": d.reason,
            "score": d.score,
            "ts3m": d.trend_strength,
            "adx": adx,
            "btc": bb,
            "struct": struct,
            "dir": snap.direction,
            "ready": bool(snap.ready),
            "n_4h": int(snap.n_4h),
            "e50_4h": e50,
            "e200_4h": e200,
            "e20_4h": float(snap.ema20_4h or 0),
            "slope": slope,
            "ret72": ret72,
            "ret48": ret48,
            "ret24": ret24,
            "htf_up": htf_up,
            "htf_dn": htf_dn,
            "adx_exempt": adx_exempt,
            "adx_blocks": (adx < adx_min) and (not adx_exempt),
            "ema_still_up": ema_still_up,
            "e50_3m": float(getattr(trader, "_ema_50", 0) or 0),
            "e200_3m": float(getattr(trader, "_ema_200", 0) or 0),
        }
        mark = ""
        if ts == ENTRY:
            mark = "ENTRY"
        elif ts == EXIT:
            mark = "EXIT"
        elif ts % (4*3600*1000) < 180000:
            mark = "4H"
        rec["mark"] = mark
        samples.append(rec)
        if mark or ts in (ENTRY, EXIT) or abs(ts-ENTRY) < 180000 or abs(ts-EXIT) < 180000:
            print(mark or "   ", rec["t"], "px", rec["px"], "reg", rec["regime"],
                  "struct", struct, "e50/e200", round(e50,4), round(e200,4),
                  "slope", slope, "ret", round(ret24,4), round(ret48,4), round(ret72,4),
                  "adx", round(adx,2), "exempt", adx_exempt, "htf", htf_up, htf_dn,
                  "ema_up", ema_still_up, "btc", bb, "score", rec["score"],
                  "why", rec["reason"][:100], flush=True)

    out = ROOT / "analysis" / "trend_chain_20260822" / "hype_scratch_recon.json"
    out.write_text(json.dumps(samples, ensure_ascii=False, indent=2), encoding="utf-8")
    print("wrote", out, "n", len(samples))

if __name__ == "__main__":
    walk()
