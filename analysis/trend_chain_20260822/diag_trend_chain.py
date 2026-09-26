# -*- coding: utf-8 -*-
"""Read-only TREND-chain diagnostic. Writes only under analysis/trend_chain_20260822."""
from __future__ import annotations

import csv
import json
import math
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(r"C:\Users\xqw13\6celue_v5")
OUT = ROOT / "analysis" / "trend_chain_20260822"
OUT.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(ROOT))

import numpy as np
import polars as pl

from engine.regime_router import RegimeRouter
from engine.trend_continuation_engine import TrendContinuationEngine

TZ = timezone(timedelta(hours=8))
COINS = ["BTC", "ETH", "SOL", "HYPE", "ENA"]
WIN_START = datetime(2026, 6, 1, tzinfo=TZ)
WIN_END = datetime(2026, 8, 22, 0, 0, tzinfo=TZ)  # exclusive 08-22 00:00 CST? user to 08-21 + zoom to 08-22
ZOOM_START = datetime(2026, 8, 19, tzinfo=TZ)
ZOOM_END = datetime(2026, 8, 22, 16, 0, tzinfo=TZ)
WARM_START = datetime(2026, 5, 15, tzinfo=TZ)


def ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def dt_from_ms(x: int) -> datetime:
    return datetime.fromtimestamp(x / 1000.0, TZ)


def parquet_path(coin: str) -> Path:
    p = ROOT / "data" / f"{coin.lower()}_futures_3m_4y.parquet"
    if not p.exists():
        p = ROOT / "data" / f"{coin.lower()}_futures_3m_2y.parquet"
    return p


def ema_series(close: np.ndarray, period: int) -> np.ndarray:
    n = len(close)
    out = np.full(n, np.nan)
    a = 2.0 / (period + 1.0)
    if n < period:
        return out
    out[period - 1] = float(np.mean(close[:period]))
    for i in range(period, n):
        out[i] = a * close[i] + (1.0 - a) * out[i - 1]
    return out


def atr_wilder(h, lo, c, period=60) -> np.ndarray:
    n = len(c)
    tr = np.zeros(n)
    for i in range(1, n):
        tr[i] = max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1]))
    atr = np.full(n, np.nan)
    if n <= period:
        return atr
    atr[period] = float(np.mean(tr[1 : period + 1]))
    for i in range(period + 1, n):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


def adx_wilder(h, lo, c, period=14) -> np.ndarray:
    n = len(c)
    pdi = np.full(n, np.nan)
    mdi = np.full(n, np.nan)
    adx = np.full(n, np.nan)
    tr = np.zeros(n)
    plus_dm = np.zeros(n)
    minus_dm = np.zeros(n)
    for i in range(1, n):
        hd = h[i] - h[i - 1]
        ld = lo[i - 1] - lo[i]
        tr[i] = max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1]))
        if hd > ld and hd > 0:
            plus_dm[i] = hd
        if ld > hd and ld > 0:
            minus_dm[i] = ld
    mult = 1.0 / period
    ema_tr = ema_p = ema_m = 0.0
    dx = np.full(n, np.nan)
    for i in range(period, n):
        if i == period:
            ema_tr = float(np.mean(tr[i - period + 1 : i + 1]))
            ema_p = float(np.mean(plus_dm[i - period + 1 : i + 1]))
            ema_m = float(np.mean(minus_dm[i - period + 1 : i + 1]))
        else:
            ema_tr = ema_tr * (1 - mult) + tr[i] * mult
            ema_p = ema_p * (1 - mult) + plus_dm[i] * mult
            ema_m = ema_m * (1 - mult) + minus_dm[i] * mult
        if ema_tr > 0:
            pdi[i] = ema_p / ema_tr * 100
            mdi[i] = ema_m / ema_tr * 100
            s = pdi[i] + mdi[i]
            if s > 0:
                dx[i] = abs(pdi[i] - mdi[i]) / s * 100
                if i == period:
                    adx[i] = dx[i]
                else:
                    adx[i] = adx[i - 1] * (1 - mult) + dx[i] * mult
    return adx


def vol_ratio_series(v: np.ndarray, win: int = 480) -> np.ndarray:
    n = len(v)
    out = np.full(n, np.nan)
    cs = np.cumsum(v)
    for i in range(win - 1, n):
        prev = cs[i - win] if i >= win else 0.0
        mean = (cs[i] - prev) / win
        if mean > 0:
            out[i] = v[i] / mean
    return out


def load_coin(coin: str) -> dict:
    df = pl.read_parquet(parquet_path(coin))
    df = df.filter(pl.col("timestamp") >= ms(WARM_START))
    df = df.filter(pl.col("timestamp") <= ms(ZOOM_END))
    ts = df["timestamp"].to_numpy().astype(np.int64)
    o = df["open"].to_numpy().astype(np.float64)
    h = df["high"].to_numpy().astype(np.float64)
    lo = df["low"].to_numpy().astype(np.float64)
    c = df["close"].to_numpy().astype(np.float64)
    v = df["volume"].to_numpy().astype(np.float64)
    return {
        "coin": coin,
        "ts": ts,
        "o": o,
        "h": h,
        "lo": lo,
        "c": c,
        "v": v,
        "ema50": ema_series(c, 50),
        "ema200": ema_series(c, 200),
        "atr": atr_wilder(h, lo, c, 60),
        "adx": adx_wilder(h, lo, c, 14),
        "vol_ratio": vol_ratio_series(v, 480),
    }


def btc_bias_from_price(price: float, ema200: float) -> str:
    if ema200 <= 0 or price <= 0 or math.isnan(ema200) or math.isnan(price):
        return "FLAT"
    dist = (price - ema200) / ema200
    if dist > 0.005:
        return "BULLISH"
    if dist < -0.005:
        return "BEARISH"
    return "FLAT"


def classify_row(router: RegimeRouter, rec: dict, i: int, btc_bias: str) -> object:
    e50 = rec["ema50"][i]
    e200 = rec["ema200"][i]
    atr = rec["atr"][i]
    adx = rec["adx"][i]
    if not (e50 == e50 and e200 == e200 and atr == atr and atr > 0 and e50 > 0 and e200 > 0):
        return None
    return router.classify(
        ema50=float(e50),
        ema200=float(e200),
        atr=float(atr),
        adx=0.0 if not (adx == adx) else float(adx),
        btc_bias=btc_bias,
        symbol=rec["coin"],
        price=float(rec["c"][i]),
    )


def ext_label_at(c, i, bars_24=480, bars_72=1440):
    """External one-sided label, independent of router.
    UP: 72h ret>=4% AND 24h ret>0 AND close in upper 65% of 72h range
        AND 72h adverse from max <= 40% of 72h range.
    DOWN: mirror.
    Else CHOP.
    """
    if i < bars_72:
        return "CHOP", 0.0, 0.0, 0.0
    c0_24 = c[i - bars_24]
    c0_72 = c[i - bars_72]
    if c0_24 <= 0 or c0_72 <= 0:
        return "CHOP", 0.0, 0.0, 0.0
    r24 = c[i] / c0_24 - 1.0
    r72 = c[i] / c0_72 - 1.0
    window = c[i - bars_72 : i + 1]
    wmin = float(np.min(window))
    wmax = float(np.max(window))
    rng = wmax - wmin
    if rng <= 0:
        return "CHOP", r24, r72, 0.0
    pos = (c[i] - wmin) / rng
    if r72 >= 0.04 and r24 > 0.0 and pos >= 0.65 and (wmax - c[i]) / rng <= 0.40:
        return "UP", r24, r72, pos
    if r72 <= -0.04 and r24 < 0.0 and pos <= 0.35 and (c[i] - wmin) / rng <= 0.40:
        return "DOWN", r24, r72, pos
    return "CHOP", r24, r72, pos


def hhhl_4h(ts, h, lo, i):
    """Last 5 completed 4H bars: HH-HL or LH-LL."""
    # 4H = 80 * 3m
    bucket = 80
    if i < bucket * 6:
        return "NONE"
    # use last 5 full 4h windows ending at i//80*80
    end = (i // bucket) * bucket
    highs = []
    lows = []
    for k in range(5, 0, -1):
        a = end - k * bucket
        b = end - (k - 1) * bucket
        if a < 0:
            return "NONE"
        highs.append(float(np.max(h[a:b])))
        lows.append(float(np.min(lo[a:b])))
    if all(highs[j] > highs[j - 1] and lows[j] > lows[j - 1] for j in range(1, 5)):
        return "HHHL"
    if all(highs[j] < highs[j - 1] and lows[j] < lows[j - 1] for j in range(1, 5)):
        return "LHLL"
    return "MIXED"


def simulate_trend(rec, regimes, start_i, end_i):
    eng = TrendContinuationEngine()
    events = []
    stages = Counter()
    for i in range(start_i, end_i):
        d = regimes[i]
        if d is None:
            if eng.state.stage != "IDLE":
                eng.reset(reason="no_decision")
            continue
        st, sig = eng.on_bar(
            regime=d.regime,
            bar_idx=i,
            open_=float(rec["o"][i]),
            high=float(rec["h"][i]),
            low=float(rec["lo"][i]),
            close=float(rec["c"][i]),
            ema50=float(rec["ema50"][i]) if rec["ema50"][i] == rec["ema50"][i] else 0.0,
            ema200=float(rec["ema200"][i]) if rec["ema200"][i] == rec["ema200"][i] else 0.0,
            atr=float(rec["atr"][i]) if rec["atr"][i] == rec["atr"][i] else 0.0,
            vol_ratio=float(rec["vol_ratio"][i]) if rec["vol_ratio"][i] == rec["vol_ratio"][i] else 1.0,
        )
        stages[st.stage] += 1
        if sig is not None:
            events.append({
                "i": i,
                "ts": int(rec["ts"][i]),
                "dt": dt_from_ms(int(rec["ts"][i])).isoformat(),
                "side": sig.side,
                "entry": float(sig.entry_price),
                "stop": float(sig.stop_loss),
                "bo": float(sig.breakout_price),
                "pb": float(sig.pullback_extreme),
                "regime": d.regime,
                "reason": sig.reason,
            })
    return events, stages


def hold_until_leave_strong(rec, regimes, ev, end_i):
    """If hold from entry until regime leaves STRONG_* or end, what R vs native-like exits."""
    i0 = ev["i"]
    side = ev["side"]
    ep = ev["entry"]
    sl = ev["stop"]
    rd = abs(ep - sl) if sl else 0.0
    if rd <= 0:
        return None
    # native-like: ema200 buffer 0.35 ATR, lost breakout, max_hold 1440
    native_i = None
    native_why = ""
    leave_i = None
    bo = ev["bo"]
    for i in range(i0 + 1, end_i):
        d = regimes[i]
        atr = rec["atr"][i]
        e200 = rec["ema200"][i]
        if native_i is None and atr == atr and atr > 0 and e200 == e200:
            if side == "LONG":
                if rec["lo"][i] < e200 - 0.35 * atr:
                    native_i, native_why = i, "ema200"
                elif bo > 0 and rec["c"][i] < bo - 0.35 * atr:
                    native_i, native_why = i, "breakout_lost"
            else:
                if rec["h"][i] > e200 + 0.35 * atr:
                    native_i, native_why = i, "ema200"
                elif bo > 0 and rec["c"][i] > bo + 0.35 * atr:
                    native_i, native_why = i, "breakout_lost"
            if native_i is None and (i - i0) >= 1440:
                native_i, native_why = i, "max_hold"
        if leave_i is None:
            if d is None or d.regime not in {"STRONG_UP", "STRONG_DOWN"}:
                leave_i = i
        if native_i is not None and leave_i is not None:
            break
    if native_i is None:
        native_i = end_i - 1
        native_why = "window_end"
    if leave_i is None:
        leave_i = end_i - 1
        leave_why = "still_strong"
    else:
        leave_why = "left_strong"
    def r_at(i):
        px = rec["c"][i]
        return (px - ep) / rd if side == "LONG" else (ep - px) / rd
    return {
        "native_i": native_i,
        "native_why": native_why,
        "native_r": r_at(native_i),
        "native_hold_bars": native_i - i0,
        "leave_i": leave_i,
        "leave_why": leave_why,
        "leave_r": r_at(leave_i),
        "leave_hold_bars": leave_i - i0,
        "mfe_r": max(
            ((rec["h"][j] - ep) / rd if side == "LONG" else (ep - rec["lo"][j]) / rd)
            for j in range(i0, min(end_i, i0 + 2000))
        ),
    }


def main():
    router = RegimeRouter()
    print("router defaults", router.strong_threshold, router.transition_threshold, router.score_strong, router.symbol_weight, router.btc_weight)

    data = {}
    for coin in COINS:
        print("load", coin)
        data[coin] = load_coin(coin)
        print(" ", coin, "bars", len(data[coin]["ts"]), dt_from_ms(int(data[coin]["ts"][0])), dt_from_ms(int(data[coin]["ts"][-1])))

    btc = data["BTC"]
    # align helper: map ts -> i
    btc_ts_to_i = {int(t): i for i, t in enumerate(btc["ts"])}

    results = {}
    regime_csv_rows = []
    daily_rows = []
    trend_events_all = []

    for coin in COINS:
        rec = data[coin]
        n = len(rec["ts"])
        # find window indices
        i_win0 = int(np.searchsorted(rec["ts"], ms(WIN_START), side="left"))
        i_win1 = int(np.searchsorted(rec["ts"], ms(WIN_END), side="left"))
        i_z0 = int(np.searchsorted(rec["ts"], ms(ZOOM_START), side="left"))
        i_z1 = n

        regimes_flat = [None] * n
        regimes_livebtc = [None] * n
        ext = ["CHOP"] * n
        r24s = np.zeros(n)
        r72s = np.zeros(n)

        for i in range(n):
            ts = int(rec["ts"][i])
            # live-style BTC bias from BTC 3m EMA200
            bi = btc_ts_to_i.get(ts)
            if bi is None:
                # nearest
                bi = int(np.searchsorted(btc["ts"], ts))
                if bi >= len(btc["ts"]):
                    bi = len(btc["ts"]) - 1
            bb = btc_bias_from_price(float(btc["c"][bi]), float(btc["ema200"][bi]) if btc["ema200"][bi] == btc["ema200"][bi] else 0.0)
            regimes_flat[i] = classify_row(router, rec, i, "FLAT")
            regimes_livebtc[i] = classify_row(router, rec, i, bb)
            lab, r24, r72, pos = ext_label_at(rec["c"], i)
            ext[i] = lab
            r24s[i] = r24
            r72s[i] = r72

        def summarize(name, regimes, i0, i1):
            cnt = Counter()
            conf = Counter()  # (router, ext)
            mr_in_onesided = 0
            onesided = 0
            false_strong = 0  # STRONG while ext CHOP
            missed_strong = 0  # ext UP/DOWN while router not matching STRONG_*
            adx_strong_low = 0
            adx_range_high = 0
            n_valid = 0
            flips = 0
            prev = None
            for i in range(i0, i1):
                d = regimes[i]
                if d is None:
                    continue
                n_valid += 1
                cnt[d.regime] += 1
                el = ext[i]
                conf[(d.regime, el)] += 1
                if el in {"UP", "DOWN"}:
                    onesided += 1
                    if d.mr_allowed:
                        mr_in_onesided += 1
                    want = "STRONG_UP" if el == "UP" else "STRONG_DOWN"
                    if d.regime != want:
                        missed_strong += 1
                if d.regime in {"STRONG_UP", "STRONG_DOWN"} and el == "CHOP":
                    false_strong += 1
                adx = rec["adx"][i]
                if adx == adx:
                    if d.regime in {"STRONG_UP", "STRONG_DOWN"} and adx < 20:
                        adx_strong_low += 1
                    if d.regime == "RANGE" and adx > 30:
                        adx_range_high += 1
                if prev is not None and d.regime != prev:
                    flips += 1
                prev = d.regime
            return {
                "name": name,
                "n_valid": n_valid,
                "regime_counts": dict(cnt),
                "regime_pct": {k: round(v / n_valid, 4) for k, v in cnt.items()} if n_valid else {},
                "onesided_bars": onesided,
                "onesided_pct": round(onesided / n_valid, 4) if n_valid else 0,
                "mr_allowed_in_onesided": mr_in_onesided,
                "mr_allowed_in_onesided_pct_of_onesided": round(mr_in_onesided / onesided, 4) if onesided else 0,
                "false_strong_bars": false_strong,
                "false_strong_pct": round(false_strong / n_valid, 4) if n_valid else 0,
                "missed_strong_bars": missed_strong,
                "missed_strong_pct_of_onesided": round(missed_strong / onesided, 4) if onesided else 0,
                "adx_strong_but_adx20": adx_strong_low,
                "adx_range_but_adx30": adx_range_high,
                "regime_flips": flips,
                "confusion": {f"{a}|{b}": v for (a, b), v in conf.items()},
            }

        s_full_flat = summarize("full_flat", regimes_flat, i_win0, i_win1)
        s_full_btc = summarize("full_btcbias", regimes_livebtc, i_win0, i_win1)
        s_zoom_flat = summarize("zoom_flat", regimes_flat, i_z0, i_z1)
        s_zoom_btc = summarize("zoom_btcbias", regimes_livebtc, i_z0, i_z1)

        ev_flat, st_flat = simulate_trend(rec, regimes_flat, i_win0, i_win1)
        ev_zoom, st_zoom = simulate_trend(rec, regimes_flat, i_z0, i_z1)
        ev_btc, _ = simulate_trend(rec, regimes_livebtc, i_win0, i_win1)

        hold_stats = []
        for ev in ev_flat:
            hs = hold_until_leave_strong(rec, regimes_flat, ev, i_win1)
            if hs:
                row = {**ev, **hs, "coin": coin}
                hold_stats.append(row)
                trend_events_all.append(row)

        def avg(xs):
            return round(float(np.mean(xs)), 4) if xs else None

        results[coin] = {
            "n_bars_full": i_win1 - i_win0,
            "n_bars_zoom": i_z1 - i_z0,
            "price_full_start": float(rec["c"][i_win0]),
            "price_full_end": float(rec["c"][min(i_win1, n - 1)]),
            "ret_full": round(float(rec["c"][min(i_win1, n - 1)] / rec["c"][i_win0] - 1), 4) if rec["c"][i_win0] else None,
            "price_zoom_start": float(rec["c"][i_z0]),
            "price_zoom_end": float(rec["c"][-1]),
            "ret_zoom": round(float(rec["c"][-1] / rec["c"][i_z0] - 1), 4) if rec["c"][i_z0] else None,
            "summaries": [s_full_flat, s_full_btc, s_zoom_flat, s_zoom_btc],
            "trend_events_full_flat": len(ev_flat),
            "trend_events_full_btcbias": len(ev_btc),
            "trend_events_zoom_flat": len(ev_zoom),
            "trend_stage_full": dict(st_flat),
            "trend_stage_zoom": dict(st_zoom),
            "zoom_events": ev_zoom,
            "hold": {
                "n": len(hold_stats),
                "avg_native_r": avg([h["native_r"] for h in hold_stats]),
                "avg_leave_r": avg([h["leave_r"] for h in hold_stats]),
                "avg_mfe_r": avg([h["mfe_r"] for h in hold_stats]),
                "avg_native_hold": avg([h["native_hold_bars"] for h in hold_stats]),
                "avg_leave_hold": avg([h["leave_hold_bars"] for h in hold_stats]),
                "why": dict(Counter(h["native_why"] for h in hold_stats)),
            },
        }

        # hourly zoom timeline
        for i in range(i_z0, i_z1, 20):  # every 1h
            d = regimes_flat[i]
            db = regimes_livebtc[i]
            regime_csv_rows.append({
                "coin": coin,
                "dt": dt_from_ms(int(rec["ts"][i])).isoformat(),
                "ts": int(rec["ts"][i]),
                "close": float(rec["c"][i]),
                "ret24": round(float(r24s[i]), 4),
                "ret72": round(float(r72s[i]), 4),
                "ext": ext[i],
                "hhhl": hhhl_4h(rec["ts"], rec["h"], rec["lo"], i),
                "router_flat": d.regime if d else "",
                "score_flat": d.score if d else None,
                "ts_flat": d.trend_strength if d else None,
                "adx": None if not (rec["adx"][i] == rec["adx"][i]) else round(float(rec["adx"][i]), 2),
                "mr_flat": d.mr_allowed if d else None,
                "tr_flat": d.trend_allowed if d else None,
                "router_btc": db.regime if db else "",
                "btc_bias": db.btc_bias if db else "",
                "ema50": None if not (rec["ema50"][i] == rec["ema50"][i]) else float(rec["ema50"][i]),
                "ema200": None if not (rec["ema200"][i] == rec["ema200"][i]) else float(rec["ema200"][i]),
            })

        # daily snapshot noon CST
        t = WIN_START
        while t < ZOOM_END:
            target = t.replace(hour=12, minute=0, second=0, microsecond=0)
            ti = int(np.searchsorted(rec["ts"], ms(target)))
            if 0 <= ti < n:
                d = regimes_flat[ti]
                db = regimes_livebtc[ti]
                daily_rows.append({
                    "coin": coin,
                    "date": target.date().isoformat(),
                    "close": float(rec["c"][ti]),
                    "ext": ext[ti],
                    "ret24": round(float(r24s[ti]), 4),
                    "ret72": round(float(r72s[ti]), 4),
                    "router_flat": d.regime if d else "",
                    "score": d.score if d else None,
                    "trend_strength": d.trend_strength if d else None,
                    "adx": None if not (rec["adx"][ti] == rec["adx"][ti]) else round(float(rec["adx"][ti]), 2),
                    "mr_allowed": d.mr_allowed if d else None,
                    "router_btc": db.regime if db else "",
                    "btc_bias": db.btc_bias if db else "",
                    "hhhl": hhhl_4h(rec["ts"], rec["h"], rec["lo"], ti),
                })
            t += timedelta(days=1)

        print(coin, "full ret", results[coin]["ret_full"], "zoom ret", results[coin]["ret_zoom"],
              "STRONG% flat", s_full_flat["regime_pct"], "trend fires", len(ev_flat), "zoom fires", len(ev_zoom))

    # live shadows
    live = {}
    shadow = ROOT / "state_live" / "regime_router_shadow.jsonl"
    if shadow.exists():
        rows = [json.loads(l) for l in shadow.open(encoding="utf-8") if l.strip()]
        live["router_n"] = len(rows)
        live["btc_bias"] = dict(Counter(r.get("btc_bias") for r in rows))
        live["adx_zero"] = sum(1 for r in rows if float(r.get("adx") or 0) == 0)
        live["regime"] = dict(Counter(r.get("regime") for r in rows))
        live["symbols"] = sorted(set(r.get("symbol") for r in rows))
        live["has_btcusdt"] = "BTCUSDT" in live["symbols"]
        live["t0"] = datetime.fromtimestamp(rows[0]["ts"], TZ).isoformat()
        live["t1"] = datetime.fromtimestamp(rows[-1]["ts"], TZ).isoformat()
        last = {}
        for r in rows:
            last[r["symbol"]] = {"regime": r["regime"], "score": r["score"], "ts": r["trend_strength"], "mr": r["mr_allowed"], "tr": r["trend_allowed"], "btc_bias": r["btc_bias"]}
        live["last_per_symbol"] = last

    tshadow = ROOT / "state_live" / "trend_continuation_shadow.jsonl"
    if tshadow.exists():
        rows = [json.loads(l) for l in tshadow.open(encoding="utf-8") if l.strip()]
        live["trend_shadow_n"] = len(rows)
        live["trend_stage"] = dict(Counter(r.get("stage") for r in rows))
        live["trend_fired_n"] = sum(1 for r in rows if r.get("stage") == "FIRED")
        by = Counter()
        for r in rows:
            if r.get("stage") == "FIRED":
                by[r.get("symbol")] += 1
        live["trend_fired_by_symbol"] = dict(by)
        reasons = Counter()
        for r in rows:
            reasons[str(r.get("reason") or "").split(":")[0]] += 1
        live["trend_reason"] = dict(reasons)

    allow = ROOT / "state_live" / "open_allow_symbols.json"
    if allow.exists():
        live["open_allow"] = json.loads(allow.read_text(encoding="utf-8"))

    # write outputs
    (OUT / "regime_summary.json").write_text(json.dumps({"router_defaults": {
        "STRONG_TS": router.strong_threshold,
        "TRANSITION_TS": router.transition_threshold,
        "SCORE_STRONG": router.score_strong,
        "SYMBOL_WEIGHT": router.symbol_weight,
        "BTC_WEIGHT": router.btc_weight,
    }, "coins": results, "live": live}, ensure_ascii=False, indent=2), encoding="utf-8")

    with (OUT / "zoom_hourly.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(regime_csv_rows[0].keys()))
        w.writeheader()
        w.writerows(regime_csv_rows)

    with (OUT / "daily_noon.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(daily_rows[0].keys()))
        w.writeheader()
        w.writerows(daily_rows)

    if trend_events_all:
        keys = list(trend_events_all[0].keys())
        with (OUT / "trend_events.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=keys)
            w.writeheader()
            w.writerows(trend_events_all)

    print("wrote", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
