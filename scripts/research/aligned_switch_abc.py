"""Offline A/B/C for stall-switch aligned MR entries.

Does not change live exits, confirm bars, trail distance, or the risk cap.
Nov 18-25 2026 (Beijing) is a mechanism check only.
The judgment interval is the preceding 90 days, fixed before the results.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.backtest import precompute  # noqa: E402
from engine.orthogonal.mr_premise import judge_impulse_engine  # noqa: E402

Z = timezone(timedelta(hours=8))
BAR_MS = 180_000
FOUR_H = 14_400_000
COST = 0.0006
HOLD_START = datetime(2026, 8, 20, tzinfo=Z)
MECH_START = datetime(2026, 11, 18, tzinfo=Z)
MECH_END = datetime(2026, 11, 26, tzinfo=Z)
LOAD_START = datetime(2026, 8, 18, tzinfo=Z)


def ts_of(dt: datetime) -> float:
    return dt.timestamp()


def classify(closes: list[float], stalled: str) -> str:
    """Frozen three-step close path. Recovery is the only C trigger."""
    if len(closes) < 3:
        return "SHORT_TIME"
    last = len(closes) - 1
    if stalled == "DOWN":
        i_old = max(i for i, v in enumerate(closes) if v == min(closes))
        if i_old == last:
            return "CONTINUE_OLD"
        after = closes[i_old:]
        if closes[last] >= max(after[:-1]):
            return "RETRACE_ONLY"
        peak = max(range(len(after) - 1), key=lambda i: after[i])
        if peak == 0:
            return "NO_SHAPE"
        tail = after[peak:]
        if len(tail) < 3:
            return "NO_SHAPE"
        trough = min(range(len(tail) - 1), key=lambda i: tail[i])
        if trough == 0:
            return "NO_SHAPE"
        if tail[-1] > tail[trough] and tail[-1] > tail[-2]:
            return "RECOVERY"
        return "NO_SHAPE"
    i_old = max(i for i, v in enumerate(closes) if v == max(closes))
    if i_old == last:
        return "CONTINUE_OLD"
    after = closes[i_old:]
    if closes[last] <= min(after[:-1]):
        return "RETRACE_ONLY"
    trough = min(range(len(after) - 1), key=lambda i: after[i])
    if trough == 0:
        return "NO_SHAPE"
    tail = after[trough:]
    if len(tail) < 3:
        return "NO_SHAPE"
    peak = max(range(len(tail) - 1), key=lambda i: tail[i])
    if peak == 0:
        return "NO_SHAPE"
    if tail[-1] < tail[peak] and tail[-1] < tail[-2]:
        return "RECOVERY"
    return "NO_SHAPE"


def load_btc():
    df = pl.read_parquet(ROOT / "data" / "btc_futures_3m_4y.parquet").select(
        ["timestamp", "open", "high", "low", "close", "volume"]
    ).sort("timestamp")
    t0 = int(LOAD_START.timestamp() * 1000)
    t1 = int(MECH_END.timestamp() * 1000)
    df = df.filter((pl.col("timestamp") >= t0) & (pl.col("timestamp") < t1))
    return (
        df["timestamp"].to_numpy().astype(np.int64),
        df["open"].to_numpy().astype(np.float64),
        df["high"].to_numpy().astype(np.float64),
        df["low"].to_numpy().astype(np.float64),
        df["close"].to_numpy().astype(np.float64),
        df["volume"].to_numpy().astype(np.float64),
    )


def impulse_windows(ts, op, hi, lo, cl, vol):
    hold_ms = int(ts_of(HOLD_START) * 1000)
    windows = []
    cur = None
    last_allow = ""
    n = len(ts)
    for i in range(480, n):
        if int(ts[i]) < hold_ms:
            continue
        r24 = cl[i] / cl[i - 480] - 1.0 if cl[i - 480] > 0 else 0.0
        a = i - 159
        rows = [
            (int(ts[j]), float(op[j]), float(hi[j]), float(lo[j]), float(cl[j]), float(vol[j]))
            for j in range(a, i + 1)
        ]
        eng = judge_impulse_engine(r24, ohlcv_3m=rows)
        allow = ""
        stalled = ""
        if eng.mode == "4H_REVERSAL" and eng.stalled_side == "DOWN":
            allow, stalled = "LONG", "DOWN"
        elif eng.mode == "4H_REVERSAL" and eng.stalled_side == "UP":
            allow, stalled = "SHORT", "UP"
        close_t = int(ts[i]) / 1000.0 + 180.0
        if cur is not None and allow != cur["side"]:
            cur["end"] = close_t
            windows.append(cur)
            cur = None
        if allow and allow != last_allow and cur is None:
            cur = {"start": close_t, "end": None, "side": allow, "stalled": stalled, "i0": i}
        if allow:
            last_allow = allow
        elif cur is None:
            last_allow = ""
    if cur is not None:
        cur["end"] = int(ts[-1]) / 1000.0 + 180.0
        windows.append(cur)
    return windows


def logged_windows():
    import re
    from collections import defaultdict
    guard = []
    path = ROOT / "state_live" / "logs" / "live_20261116_134101.out.log"
    t0 = ts_of(MECH_START)
    t1 = ts_of(MECH_END)
    with path.open(encoding="utf8", errors="ignore") as f:
        for line in f:
            if not line.startswith("2026-11-") or "P0Guard market_direction=" not in line:
                continue
            ts = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=Z).timestamp()

            def grab(k, src=line):
                mm = re.search(rf"{k}=(\S*)", src)
                return mm.group(1) if mm else ""

            guard.append(dict(
                ts=ts, state=grab("guard_state"), blocked=grab("blocked_side"),
                reason=grab("block_reason"), ml=grab("mr_long"), ms=grab("mr_short"),
            ))

    def allowed(g):
        if g["ml"] == "ALLOW" and g["blocked"] not in {"LONG", "BOTH"}:
            if g["ms"] == "ALLOW" and g["blocked"] not in {"SHORT", "BOTH"}:
                return "BOTH"
            return "LONG"
        if g["ms"] == "ALLOW" and g["blocked"] not in {"SHORT", "BOTH"}:
            return "SHORT"
        return ""

    out = []
    for i, g in enumerate(guard):
        if not (t0 <= g["ts"] < t1):
            continue
        if g["state"] != "OFF" or not str(g["reason"]).startswith("IMPULSE_4H_REVERSAL"):
            continue
        side = allowed(g)
        if side not in {"LONG", "SHORT"}:
            continue
        prev = allowed(guard[i - 1]) if i else ""
        if prev == side:
            continue
        until = t1
        for h in guard[i + 1 :]:
            if allowed(h) != side:
                until = h["ts"]
                break
        out.append((g["ts"], until, side))
    return out


def load_coin_cfg():
    cfgs = {}
    for p in sorted((ROOT / "config" / "strategies").glob("*02_golden.json")):
        coin = p.name.split("02_")[0]
        raw = json.loads(p.read_text(encoding="utf8"))
        sig = raw.get("signal") or {}
        ex = raw.get("exit_rules") or {}
        om = sig.get("omega_range") or [0.0, 900.0]
        cfgs[coin] = dict(
            edge=float(sig.get("edge_threshold") or 0.0),
            vol_max=float(sig.get("volume_ratio_max") or 1.0),
            om_lo=float(om[0]),
            om_hi=float(om[1]) if float(om[1]) < 900 else 25.0,
            kappa=bool(sig.get("kappa_direction_filter")),
            adx=bool(sig.get("adx_filter")),
            adx_thr=float(sig.get("adx_threshold") or 0.0),
            atr_sl=float(ex.get("atr_sl_multiplier") or 0.0),
            atr_p=int(ex.get("atr_period") or 60),
            trail=float(ex.get("trailing_step") or 0.0),
            max_rr=float(ex.get("max_rr") or 1.0),
            cool=int(ex.get("cooldown_bars") or 0),
            confirm=int(ex.get("confirm_bars") or 0),
            hold=int(ex.get("max_hold_bars") or 480),
        )
    return cfgs


def simulate(H, L, C, O, signals, cfg):
    """Native ATR stop + trail + max R, same indexing as bt_v4. One R per trade."""
    n = len(H)
    atr_p = cfg["atr_p"]
    tr = np.empty(n)
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    cs = np.cumsum(tr)
    atr = np.full(n, np.nan)
    for i in range(atr_p - 1, n):
        atr[i] = (cs[i] - (cs[i - atr_p] if i >= atr_p else 0.0)) / atr_p
    last_exit = -1
    trades = []
    confirm = cfg["confirm"]
    for sb, side, wid in signals:
        eb = sb + confirm if confirm > 0 else sb + 1
        if eb >= n or eb <= last_exit + cfg["cool"]:
            continue
        if np.isnan(atr[sb]):
            continue
        ep_raw = O[eb]
        sd = atr[sb] * cfg["atr_sl"]
        if sd < 1e-12 or ep_raw < 1e-12:
            continue
        ep = ep_raw * (1.0 + COST) if side == 0 else ep_raw * (1.0 - COST)
        tsl = ep - sd if side == 0 else ep + sd
        best_r = 0.0
        pr = 0.0
        xb = min(eb + cfg["hold"], n) - 1
        exited = False
        for k in range(eb, min(eb + cfg["hold"], n)):
            if side == 0:
                if L[k] <= tsl:
                    pr = (tsl - ep) / sd
                    xb = k
                    exited = True
                    break
                cr = (H[k] - ep) / sd
            else:
                if H[k] >= tsl:
                    pr = (ep - tsl) / sd
                    xb = k
                    exited = True
                    break
                cr = (ep - L[k]) / sd
            if cr > best_r:
                best_r = cr
                if best_r >= cfg["trail"]:
                    if side == 0:
                        new_tsl = ep + (best_r - cfg["trail"]) * sd
                        if new_tsl > tsl:
                            tsl = new_tsl
                    else:
                        new_tsl = ep - (best_r - cfg["trail"]) * sd
                        if new_tsl < tsl:
                            tsl = new_tsl
            if best_r >= cfg["max_rr"]:
                pr = cfg["max_rr"] - cfg["trail"]
                xb = k
                exited = True
                break
        if not exited:
            pr = (C[xb] - ep) / sd if side == 0 else (ep - C[xb]) / sd
        pr -= ep * COST / sd
        last_exit = xb
        trades.append((wid, side, float(pr)))
    return trades


def common_ok(pc, i, cfg):
    if pc["is_event"][i]:
        return False
    om = pc["omega"][i]
    if np.isnan(om) or om <= cfg["om_lo"] or om >= cfg["om_hi"]:
        return False
    vr = pc["vol_ratio"][i]
    if np.isnan(vr) or vr >= cfg["vol_max"]:
        return False
    if cfg["adx"]:
        ax, pd, md = pc["adx"][i], pc["pdi"][i], pc["mdi"][i]
        if np.isnan(ax) or np.isnan(pd) or np.isnan(md) or not (ax > cfg["adx_thr"]):
            return False
    hm, lm = pc["h_max_4h"][i], pc["l_min_4h"][i]
    if np.isnan(hm) or np.isnan(lm) or hm <= lm:
        return False
    return True


def interior(pc, i, cfg, side: str) -> bool:
    c = pc["c"][i]
    hm, lm = pc["h_max_4h"][i], pc["l_min_4h"][i]
    thr = cfg["edge"]
    on_high = c >= hm * (1.0 - thr)
    on_low = c <= lm * (1.0 + thr)
    if on_high and on_low:
        return False
    if side == "LONG":
        if cfg["kappa"]:
            km = pc["kappa_mom5"][i]
            if not np.isnan(km) and km < 0:
                return False
        return (not on_low) and c < hm * (1.0 - thr)
    if cfg["kappa"]:
        km = pc["kappa_mom5"][i]
        if not np.isnan(km) and km > 0:
            return False
    return (not on_high) and c > lm * (1.0 + thr)


def coin_signals(coin, cfg, windows, bar_ts):
    src = ROOT / "data" / f"{coin}_futures_3m_4y.parquet"
    if not src.exists():
        return None
    t0 = int(LOAD_START.timestamp() * 1000)
    t1 = int(MECH_END.timestamp() * 1000)
    df = pl.read_parquet(src).select(
        ["timestamp", "open", "high", "low", "close", "volume"]
    ).filter((pl.col("timestamp") >= t0) & (pl.col("timestamp") < t1)).sort("timestamp")
    if df.height < 1000:
        return None
    pc = precompute(df)
    ts = df["timestamp"].to_numpy().astype(np.int64)
    # map window scan onto this coin's bars by close time
    close_t = ts.astype(np.float64) / 1000.0 + 180.0
    sig_a = []
    sig_c = []
    for w in windows:
        i0 = int(np.searchsorted(close_t, w["start"], side="right"))
        i1 = int(np.searchsorted(close_t, w["end"], side="right"))
        if i1 - i0 < 1:
            continue
        closes = []
        prev_path = ""
        seen_a = set()
        seen_c = set()
        stalled = w["stalled"]
        side = w["side"]
        side_i = 0 if side == "LONG" else 1
        for i in range(i0, i1):
            closes.append(float(pc["c"][i]))
            if not common_ok(pc, i, cfg) or not interior(pc, i, cfg, side):
                prev_path = classify(closes, stalled)
                continue
            bucket = int(ts[i]) // FOUR_H
            if bucket not in seen_a:
                seen_a.add(bucket)
                sig_a.append((i, side_i, w["id"]))
            path = classify(closes, stalled)
            if path == "RECOVERY" and prev_path != "RECOVERY" and bucket not in seen_c:
                seen_c.add(bucket)
                sig_c.append((i, side_i, w["id"]))
            prev_path = path
    return sig_a, sig_c, pc, ts


def summarize(trades, windows, label):
    by = {w["id"]: [] for w in windows}
    for wid, side, pr in trades:
        by.setdefault(wid, []).append((side, pr))
    hold_ids = [w["id"] for w in windows if w["band"] == "hold"]
    mech_ids = [w["id"] for w in windows if w["band"] == "mech"]

    def block(ids):
        rows = []
        longs = shorts = 0
        lu = su = 0.0
        for wid in ids:
            xs = by.get(wid) or []
            u = sum(p for _, p in xs)
            rows.append((wid, len(xs), u))
            for side, p in xs:
                if side == 0:
                    longs += 1
                    lu += p
                else:
                    shorts += 1
                    su += p
        traded = [r for r in rows if r[1]]
        worst = min(rows, key=lambda r: r[2]) if rows else None
        return dict(
            windows=len(ids),
            with_trades=len(traded),
            trades=sum(r[1] for r in rows),
            u=sum(r[2] for r in rows),
            worst=worst,
            long_n=longs, long_u=lu, short_n=shorts, short_u=su,
            rows=rows,
        )

    return block(hold_ids), block(mech_ids)


def main():
    print("loading btc", flush=True)
    ts, op, hi, lo, cl, vol = load_btc()
    print("bars", len(ts), flush=True)
    windows = impulse_windows(ts, op, hi, lo, cl, vol)
    mech0, mech1 = ts_of(MECH_START), ts_of(MECH_END)
    for i, w in enumerate(windows):
        w["id"] = i
        w["band"] = "mech" if w["start"] >= mech0 else "hold"
    print("windows", len(windows), "hold", sum(w["band"] == "hold" for w in windows),
          "mech", sum(w["band"] == "mech" for w in windows), flush=True)
    logged = logged_windows()
    matched = 0
    for a, b, side in logged:
        if any(w["side"] == side and abs(w["start"] - a) <= 15 * 60 and w["band"] == "mech" for w in windows):
            matched += 1
    print("logged", len(logged), "matched_within_15m", matched, flush=True)
    durs = [(w["end"] - w["start"]) / 3600 for w in windows if w["band"] == "mech"]
    if durs:
        durs.sort()
        print("mech duration hours p50", round(durs[len(durs) // 2], 2), "max", round(durs[-1], 2), flush=True)

    cfgs = load_coin_cfg()
    all_a = []
    all_c = []
    for coin, cfg in cfgs.items():
        print("coin", coin, flush=True)
        got = coin_signals(coin, cfg, windows, None)
        if not got:
            continue
        sig_a, sig_c, pc, _ts = got
        H, L, C, O = pc["h"], pc["lo"], pc["c"], pc["o"]
        all_a.extend(simulate(H, L, C, O, sig_a, cfg))
        all_c.extend(simulate(H, L, C, O, sig_c, cfg))
        print("  signals", len(sig_a), len(sig_c), "trades_so_far", len(all_a), len(all_c), flush=True)

    for name, trades in (("A", all_a), ("C", all_c)):
        hold, mech = summarize(trades, windows, name)
        print(f"\n== {name} ==")
        for band, b in (("HOLD", hold), ("MECH", mech)):
            worst = b["worst"]
            wtxt = "none"
            if worst:
                ww = windows[worst[0]]
                wtxt = f"{datetime.fromtimestamp(ww['start'], Z).strftime('%m-%d %H:%M')} {ww['side']} n={worst[1]} {worst[2]:.4f}"
            print(
                band,
                "windows", b["windows"],
                "with_trades", b["with_trades"],
                "trades", b["trades"],
                "U", round(b["u"], 4),
                "long", b["long_n"], round(b["long_u"], 4),
                "short", b["short_n"], round(b["short_u"], 4),
                "worst", wtxt,
            )
            if band == "HOLD":
                rows = b["rows"]
                neg = sum(1 for _, ntr, u in rows if ntr and u < 0)
                pos = sum(1 for _, ntr, u in rows if ntr and u > 0)
                print("  active pos", pos, "neg", neg, "flat_windows", b["windows"] - b["with_trades"])
                ranked = sorted(rows, key=lambda r: r[2])
                for wid, ntr, u in ranked[:5]:
                    ww = windows[wid]
                    print("  worst", datetime.fromtimestamp(ww["start"], Z).strftime("%m-%d %H:%M"), ww["side"], ntr, round(u, 4))
                for wid, ntr, u in ranked[-3:]:
                    ww = windows[wid]
                    print("  best", datetime.fromtimestamp(ww["start"], Z).strftime("%m-%d %H:%M"), ww["side"], ntr, round(u, 4))
    print("\nB is no new stall-switch entries: U 0 on every window")


if __name__ == "__main__":
    main()
