# -*- coding: utf-8 -*-
import os, sys, math
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
ROOT = Path(r"C:\Users\xqw13\6celue_v5")
sys.path.insert(0, str(ROOT)); os.chdir(ROOT)
os.environ["V5_HTF_WARMUP_BARS"] = "1600"
os.environ["BACKTEST_START_DATE"] = "2026-08-19"
os.environ["BACKTEST_END_DATE"] = "2026-08-22"
from run_v5 import load_data
from engine.coin_registry import COIN_MAP
from engine.htf_structure import htf_ret_threshold, adx_strong_min
from engine.regime_router import decision_from_trader, RegimeRouter
from engine.trader import V4LiveTrader, Bar
from engine.live.btc_observer import feed_ohlcv, reset as reset_obs, current_bias
from engine.alpha_override import BTCDirectionManager

TZ = timezone(timedelta(hours=8))
WIN0 = datetime(2026,8,19,tzinfo=timezone.utc).timestamp()*1000
WIN1 = datetime(2026,8,23,tzinfo=timezone.utc).timestamp()*1000
ret_thr = htf_ret_threshold(); adx_min = adx_strong_min()

def analyze(coin):
    df = load_data(coin)
    trader = V4LiveTrader.from_config(str(ROOT/"config"/"strategies"/COIN_MAP[coin][0]), coin=coin)
    router = RegimeRouter()
    BTCDirectionManager.reset(); reset_obs()
    btc_rows = None; btc_i=0
    if coin != "BTC":
        btc_rows = list(load_data("BTC").iter_rows(named=True))
    n=0; veto=0; want=0; regimes=Counter(); adx_when_want=[]
    first_veto=None; min_adx_want=999; min_ret72_want=9
    for row in df.iter_rows(named=True):
        ts=int(row["timestamp"])
        bar=Bar(timestamp=ts,open=float(row["open"]),high=float(row["high"]),low=float(row["low"]),close=float(row["close"]),volume=float(row["volume"]))
        if btc_rows is not None:
            while btc_i < len(btc_rows) and int(btc_rows[btc_i]["timestamp"])<=ts:
                br=btc_rows[btc_i]
                feed_ohlcv(timestamp=int(br["timestamp"]),open_=float(br["open"]),high=float(br["high"]),low=float(br["low"]),close=float(br["close"]),volume=float(br.get("volume") or 0))
                btc_i+=1
        trader.on_bar(bar)
        if ts<WIN0 or ts>=WIN1: continue
        n+=1
        snap=trader._htf.snapshot()
        d=decision_from_trader(trader, symbol=coin, price=float(bar.close), btc_bias=current_bias(), router=router)
        regimes[d.regime]+=1
        struct=str(snap.structure or "")
        e50=float(snap.ema50_4h or 0); e200=float(snap.ema200_4h or 0); slope=float(snap.ema_slope_4h or 0)
        htf_up = struct=="HHHL" or (e50>0 and e200>0 and e50>e200 and slope>=0)
        ret72=float(snap.ret_72h or 0); ret48=float(snap.ret_48h or 0); ret24=float(snap.ret_24h or 0)
        ret_up = ret72>=ret_thr or ret48>=ret_thr or ret24>=ret_thr
        want_up = bool(snap.ready and htf_up and ret_up)
        adx=float(d.adx or 0)
        exempt = abs(ret72)>=max(ret_thr*2,0.08) or abs(ret48)>=max(ret_thr*2,0.08)
        if want_up:
            want+=1
            adx_when_want.append(adx)
            min_adx_want=min(min_adx_want, adx)
            min_ret72_want=min(min_ret72_want, ret72)
            if adx < adx_min and not exempt:
                veto+=1
                if first_veto is None:
                    first_veto=(datetime.fromtimestamp(ts/1000,TZ).isoformat(), adx, ret24, ret48, ret72, struct, d.regime)
    print(coin, "bars", n, "want_up", want, "adx_veto", veto,
          "pct_strong", round(100*regimes.get("STRONG_UP",0)/max(n,1),1),
          "min_adx_want", None if min_adx_want==999 else round(min_adx_want,2),
          "min_ret72_want", None if min_ret72_want==9 else round(min_ret72_want,4),
          "first_veto", first_veto, "regimes", dict(regimes), flush=True)

for c in ["BTC","ETH","SOL","HYPE","ENA"]:
    analyze(c)
