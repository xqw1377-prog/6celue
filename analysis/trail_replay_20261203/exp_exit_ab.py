# -*- coding: utf-8 -*-
"""只读实验：冻结真实入场，对比现行追踪(A) vs trail×2(B)。
方法约束（2026-12-03 批复）：
- A 先复现真实退出；不可复现单保留总分母、单列，其差额不计入优化收益。
- B 只改 trailing_step×2；硬止损/阶梯阈值/max_rr/执行优先级不变。
- 同棒止损与止盈先后不明 → 主结果保守(先止损)，附乐观界。
- MFE 与收益均按同一笔冻结初始风险(sd=ATR(entry)×atr_sl)换算；sd 缺失标记未知。
- 交付绝对差额，不用倍数验收；B 若持有越过真实平仓点，继续读行情计成本。
"""
import json, glob, os, datetime, collections
import numpy as np
import pandas as pd

ROOT = r"C:\Users\xqw13\6celue_v5"
CUT = datetime.datetime(2026, 11, 18).timestamp()
T0 = datetime.datetime(2026, 11, 1).timestamp()   # 封存窗口：A=11-01~17, B=11-18+（行情预热另从 10-20 起）
FEE = 0.0005          # taker / side（run_env V5_RISK_TAKER_FEE）
SLIP_STOP = 0.0005    # 止损滑点（run_env V5_RISK_STOP_SLIPPAGE）

# ---------- 配置 ----------
CFG = {}
for fp in glob.glob(os.path.join(ROOT, "config/strategies/*02_golden.json")):
    name = os.path.basename(fp)
    coin = name.split("02_")[0].upper()
    try:
        d = json.load(open(fp, encoding="utf-8"))
        er = d.get("exit_rules") or {}
        CFG[coin] = dict(atr_sl=float(er.get("atr_sl_multiplier") or 0),
                         atr_p=int(er.get("atr_period") or 60),
                         trail=float(er.get("trailing_step") or 0.22),
                         max_rr=float(er.get("max_rr") or 4.0),
                         max_hold=int(er.get("max_hold_bars") or 1440))
    except Exception:
        pass

# ---------- 成交（冻结账） ----------
rows = []
with open(os.path.join(ROOT, "state_live/trades.jsonl"), encoding="utf-8") as f:
    for ln in f:
        try: r = json.loads(ln)
        except Exception: continue
        o = float(r.get("opened_at") or 0); c = float(r.get("closed_at") or 0)
        if o < T0 or c < o or not r.get("pnl_known"): continue
        usd = float(r.get("pnl_usd") or 0)
        ep = float(r.get("entry_price") or 0); xp = float(r.get("exit_price") or 0)
        s = str(r.get("side") or "").upper(); inferred = False
        if s in ("BUY", "LONG"): side = "LONG"
        elif s in ("SELL", "SHORT"): side = "SHORT"
        elif ep > 0 and xp != ep:
            side = "LONG" if (usd >= 0) == (xp > ep) else "SHORT"; inferred = True
        else: continue
        rows.append(dict(sym=str(r.get("symbol")), side=side, inferred=inferred,
                         ts=o, ct=c, ep=ep, xp=xp, qty=abs(float(r.get("quantity") or 0)),
                         usd=usd, r=float(r.get("pnl_r") or 0), out=str(r.get("outcome") or "?"),
                         invalid=bool(r.get("invalid_for_parity")),
                         st=str(r.get("signal_type") or "")))
print(f"ledger rows loaded: {len(rows)}  (invalid_for_parity: {sum(x['invalid'] for x in rows)})")

# ---------- 行情 ----------
MKT = {}
need = set(x["sym"] for x in rows)
for sym in need:
    coin = sym[:-4]
    try:
        df = pd.read_parquet(os.path.join(ROOT, f"data/{coin.lower()}_futures_3m_4y.parquet"))
        tsc = [c for c in df.columns if c.lower() in ("timestamp", "ts")][0]
        df[tsc] = pd.to_datetime(df[tsc], unit="ms", errors="coerce") if df[tsc].dtype.kind in "iu" else pd.to_datetime(df[tsc])
        df = df.set_index(tsc).sort_index().loc[datetime.datetime(2026, 10, 20):]
        if len(df) < 600: continue
        cfg = CFG.get(coin)
        p = cfg["atr_p"] if cfg else 60
        hi, lo, cl, op = df["high"].values, df["low"].values, df["close"].values, df["open"].values
        pc = np.roll(cl, 1); tr = np.maximum(hi - lo, np.maximum(abs(hi - pc), abs(lo - pc))); tr[0] = hi[0] - lo[0]
        atr = pd.Series(tr).rolling(p).mean().values
        MKT[sym] = dict(ts=df.index.view("int64") / 1e9, op=op, hi=hi, lo=lo, cl=cl, atr=atr)
    except Exception:
        pass
missing = need - set(MKT)
print(f"market loaded: {len(MKT)}/{len(need)}; missing: {sorted(missing)}")

def dd_tier(br):
    if br >= 3.0: return 0.10
    if br >= 1.3: return 0.15
    if br >= 0.7: return 0.30
    return 0.35

def simulate(sym, side, ep, ts, mkt, trail_mult=1.0, favorable_first=False):
    """返回 (exit_ts, exit_price_list, frac_list, truncated, reason_last)"""
    cfg = CFG.get(sym[:-4])
    if not cfg or cfg["atr_sl"] <= 0: return None
    m = MKT[sym]
    i0 = np.searchsorted(m["ts"], ts)
    if i0 >= len(m["ts"]) - 1: return None
    a = m["atr"][max(0, i0 - 1)]
    if not (a == a) or a <= 0 or ep <= 0: return None
    sd = a * cfg["atr_sl"] * ep / ep * ep  # sd in price units
    sd = a * cfg["atr_sl"]
    d = 1 if side == "LONG" else -1
    stop = ep - d * sd
    best_r = 0.0; rem = 1.0; harvested = False
    exits = []; trunc = False
    maxrr = cfg["max_rr"]; trail = cfg["trail"] * trail_mult
    end = min(len(m["ts"]) - 1, i0 + cfg["max_hold"])
    for i in range(i0, end + 1):
        hi, lo, op, cl = m["hi"][i], m["lo"][i], m["op"][i], m["cl"][i]
        def do_stop():
            nonlocal rem
            px = stop
            if d == 1: px = min(stop, op); fill = px * (1 - SLIP_STOP)
            else: px = max(stop, op); fill = px * (1 + SLIP_STOP)
            exits.append((m["ts"][i], fill, rem, "stop")); rem = 0.0
        def do_fav():
            nonlocal best_r
            fav = (hi - ep) if d == 1 else (ep - lo)
            best_r = max(best_r, fav / sd)
        if favorable_first:
            do_fav()
            if rem > 0 and stop is not None and ((d == 1 and lo <= stop) or (d == -1 and hi >= stop)):
                do_stop()
            if rem <= 0: break
        else:
            if (d == 1 and lo <= stop) or (d == -1 and hi >= stop):
                do_stop(); break
            do_fav()
        # max_rr 收割（收盘价 80%）
        if rem > 0 and (not harvested) and best_r >= maxrr:
            exits.append((m["ts"][i], cl, rem * 0.8, "harvest"))
            rem *= 0.2; harvested = True
            lock = ep + d * (maxrr - 1.0) * sd
            stop = max(stop, lock) if d == 1 else min(stop, lock)
        # 阶梯（tighter-only，下一棒生效）
        if rem > 0:
            cand = None
            if best_r >= 2.0:
                cand = ep + d * best_r * (1 - dd_tier(best_r)) * sd
            elif best_r >= 1.0:
                cand = ep + d * 0.5 * sd
            elif best_r >= 0.5:
                cand = ep
            elif best_r >= trail:
                cand = ep + d * (best_r - trail) * sd
            if cand is not None:
                stop = max(stop, cand) if d == 1 else min(stop, cand)
        if rem <= 0: break
    if rem > 1e-9:
        exits.append((m["ts"][end], m["cl"][end], rem, "timeout_or_dataend"))
        if end == len(m["ts"]) - 1: trunc = True
    return dict(sd=sd, exits=exits, trunc=trunc)

def net_of(sim, side, ep, qty):
    if not sim: return None
    d = 1 if side == "LONG" else -1
    gross = 0.0; fee = FEE * ep * qty; last_ts = 0.0; last_px = ep
    for ts_, px, frac, _r in sim["exits"]:
        gross += d * (px - ep) * qty * frac
        fee += FEE * px * qty * frac
        last_ts = ts_; last_px = px
    return dict(net=gross - fee, exit_ts=last_ts, sd=sim["sd"], trunc=sim["trunc"],
                risk_usd=qty * sim["sd"])

# ---------- 主循环 ----------
res = []
for x in rows:
    sym = x["sym"]
    if sym not in MKT: x["tag"] = "no_market"; res.append(x); continue
    a_sim = simulate(sym, x["side"], x["ep"], x["ts"], MKT, 1.0, favorable_first=False)
    if a_sim is None: x["tag"] = "no_sd"; res.append(x); continue
    A = net_of(a_sim, x["side"], x["ep"], x["qty"])
    b_sim = simulate(sym, x["side"], x["ep"], x["ts"], MKT, 2.0, favorable_first=False)
    B = net_of(b_sim, x["side"], x["ep"], x["qty"])
    o_sim = simulate(sym, x["side"], x["ep"], x["ts"], MKT, 2.0, favorable_first=True)
    O = net_of(o_sim, x["side"], x["ep"], x["qty"]) if o_sim else None
    # 复现判定：结果类别一致 且 净额差 <= 0.5×初始风险 或 $1
    risk = A["risk_usd"]
    ok_class = (A["net"] < 0) == (x["usd"] < 0)
    ok_mag = abs(A["net"] - x["usd"]) <= max(0.5 * risk, 1.0)
    x.update(tag="repro" if (ok_class and ok_mag) else "devi",
             A=A, B=B, O=O, risk=risk,
             dAB=B["net"] - A["net"], hold_extra_h=(B["exit_ts"] - A["exit_ts"]) / 3600.0)
    res.append(x)

# ---------- 汇总 ----------
def win_of_seg(seg):
    out = {}
    for lbl, arr in (("all", seg), ("A_seg", [z for z in seg if z["ct"] < CUT]),
                     ("B_seg", [z for z in seg if z["ct"] >= CUT])):
        act = sum(z["usd"] for z in arr)
        cov = [z for z in arr if z.get("tag") in ("repro", "devi")]
        rep = [z for z in cov if z["tag"] == "repro"]
        dev = [z for z in cov if z["tag"] == "devi"]
        a_net = lambda zz: sum(z["A"]["net"] for z in zz)
        b_net = lambda zz: sum(z["B"]["net"] for z in zz)
        out[lbl] = dict(n=len(arr), actual_net=round(act, 2),
                        n_covered=len(cov), n_repro=len(rep), n_devi=len(dev),
                        devi_actual_net=round(sum(z["usd"] for z in dev), 2),
                        A_repro=round(a_net(rep), 2), B_repro=round(b_net(rep), 2),
                        dAB_repro=round(b_net(rep) - a_net(rep), 2),
                        A_cov=round(a_net(cov), 2), B_cov=round(b_net(cov), 2),
                        dAB_cov=round(b_net(cov) - a_net(cov), 2))
    return out

seg = [z for z in res if z.get("tag") in ("repro", "devi")]
summ = win_of_seg(seg)
rep = [z for z in res if z.get("tag") == "repro"]
less_loss = [z for z in rep if z["A"]["net"] < 0 and z["dAB"] > 0]
more_win = [z for z in rep if z["A"]["net"] > 0 and z["dAB"] > 0]
turned_lw = [z for z in rep if z["A"]["net"] < 0 <= z["B"]["net"]]
turned_wl = [z for z in rep if z["A"]["net"] > 0 >= z["B"]["net"]]
worse = [z for z in rep if z["dAB"] < 0]
opt = [z for z in rep if z.get("O")]
byw = collections.defaultdict(float)
for z in rep: byw[datetime.datetime.fromtimestamp(z["ct"]).isocalendar()[1]] += z["dAB"]
wk = sorted(byw.items(), key=lambda kv: -kv[1])
clus = collections.defaultdict(float)
for z in rep:
    k = (z["side"], int(z["ts"] // 14400))
    clus[k] += z["dAB"]
worst_cl = sorted(clus.items(), key=lambda kv: kv[1])[:3]
print(json.dumps(summ, ensure_ascii=False, indent=1))
print(f"\nrepro subset detail:")
print(f"  少亏 trades={len(less_loss)} sum_dAB={sum(z['dAB'] for z in less_loss):+.2f}U")
print(f"  漏赚 trades={len(more_win)} sum_dAB={sum(z['dAB'] for z in more_win):+.2f}U")
print(f"  亏转盈={len(turned_lw)} ({sum(z['dAB'] for z in turned_lw):+.2f}U)  盈转亏={len(turned_wl)} ({sum(z['dAB'] for z in turned_wl):+.2f}U)")
print(f"  变差 trades={len(worse)} sum={sum(z['dAB'] for z in worse):+.2f}U")
print(f"  额外持仓: med={np.median([z['hold_extra_h'] for z in rep]):+.2f}h mean={np.mean([z['hold_extra_h'] for z in rep]):+.2f}h p90={np.percentile([z['hold_extra_h'] for z in rep],90):+.2f}h")
print(f"  B 截断(dataend)={sum(1 for z in rep if z['B'].get('trunc'))}")
print(f"  乐观界(favorable-first) dAB_repro={sum(z['O']['net'] - z['A']['net'] for z in opt if z.get('O')):+.2f}U")
print(f"  周度集中: top2 weeks {wk[0]} {wk[1] if len(wk)>1 else ''} / total {sum(byw.values()):+.2f}U")
print(f"  最差同向4h簇: {[(k, round(v,2)) for k, v in worst_cl]}")
tagc = collections.Counter(z.get("tag", "?") for z in res)
print(f"\ncoverage: {dict(tagc)}")
out = dict(summary=summ,
           detail=[dict(sym=z["sym"], side=z["side"], ts=z["ts"], tag=z.get("tag"),
                        actual=round(z["usd"], 2), A=round(z["A"]["net"], 2) if z.get("A") else None,
                        B=round(z["B"]["net"], 2) if z.get("B") else None,
                        dAB=round(z["dAB"], 2) if z.get("dAB") is not None else None,
                        inferred=z.get("inferred", False), invalid=z.get("invalid", False))
                   for z in res])
os.makedirs(os.path.join(ROOT, "analysis/trail_replay_20261203"), exist_ok=True)
json.dump(out, open(os.path.join(ROOT, "analysis/trail_replay_20261203/out.json"), "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
print("saved out.json")
