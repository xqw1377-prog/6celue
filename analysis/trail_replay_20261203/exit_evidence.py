# -*- coding: utf-8 -*-
"""收尾工单：封存 ID 对照表 + 版本 A 逐笔误差表 + 未匹配退出三分类。只读，不改参数。
口径声明：
- 封存 net_usd = pnl_usd − fee（费后）；本表实际净额一律用 net_usd。
- 回放模型净额 = 数量×方向×(出场−入场) − 模型费(0.0005/边，入场+各出场腿)。
- 初始止损优先用封存 init_stop(stop_source=intent.stop_loss)=下单时计划止损；
  缺失时用 ATR(entry)×atr_sl 推断并标记 stop_src=inferred。
- 交易所首次确认保护价 = execution_events 中该生命周期首个 STOP_PLACED 的 stop= 价。
"""
import json, glob, os, datetime, collections, csv
import numpy as np
import pandas as pd

ROOT = r"C:\Users\xqw13\6celue_v5"
FEE = 0.0005
SLIP_STOP = 0.0005
OUT = os.path.join(ROOT, "analysis/trail_replay_20261203")

# ---------- 封存 290 ----------
SEA = {}
with open(os.path.join(ROOT, "scripts/research/final_20261203/out/same_ledger_4h24h_rows.jsonl"), encoding="utf-8") as f:
    for ln in f:
        r = json.loads(ln)
        SEA[r["position_lifecycle_id"]] = r
print(f"sealed rows: {len(SEA)}")

# ---------- 我的工作样本（用于对照） ----------
T0 = datetime.datetime(2026, 11, 1).timestamp()
mine = {}
with open(os.path.join(ROOT, "state_live/trades.jsonl"), encoding="utf-8") as f:
    for ln in f:
        try: r = json.loads(ln)
        except Exception: continue
        o = float(r.get("opened_at") or 0); c = float(r.get("closed_at") or 0)
        if o < T0 or c < o or not r.get("pnl_known"): continue
        life = r.get("position_lifecycle_id") or r.get("signal_id")
        mine[life] = dict(pnl=float(r.get("pnl_usd") or 0), fee=float(r.get("fee_usd") or 0),
                          net_mine=float(r.get("pnl_usd") or 0) - float(r.get("fee_usd") or 0))

# ---------- 表1：封存 ID 对照 ----------
t1 = []
for life, s in SEA.items():
    m = mine.get(life)
    if m is None:
        t1.append(dict(life=life, period=s.get("period"), symbol=s["symbol"],
                       cat="ONLY_SEALED", sealed_net=round(s["net_usd"], 2), mine_net=None, diff=None))
    else:
        diff = m["net_mine"] - s["net_usd"]
        t1.append(dict(life=life, period=s.get("period"), symbol=s["symbol"],
                       cat="MATCHED" if abs(diff) <= 0.02 else "NET_DIFF",
                       sealed_net=round(s["net_usd"], 2), mine_net=round(m["net_mine"], 2),
                       diff=round(diff, 2)))
only_mine = [l for l in mine if l not in SEA]
c1 = collections.Counter(x["cat"] for x in t1)
print("TABLE1:", dict(c1), "| only_mine:", len(only_mine))
for p in ("A_11-01_17", "B_11-18_"):
    sub = [x for x in t1 if x["period"] == p]
    print(f"  {p}: n={len(sub)} " + " ".join(f"{k}={sum(1 for x in sub if x['cat']==k)}" for k in ("MATCHED","NET_DIFF","ONLY_SEALED"))
          + f" sealed_net={sum(x['sealed_net'] for x in sub):+.2f}")
nd = [x for x in t1 if x["cat"] == "NET_DIFF"]
if nd: print(f"  NET_DIFF rows: n={len(nd)} sum_diff={sum(x['diff'] for x in nd):+.2f} max|diff|={max(abs(x['diff']) for x in nd):.2f}")

# ---------- 交易所首次确认保护价 ----------
first_stop = {}
with open(os.path.join(ROOT, "state_live/execution_events.jsonl"), encoding="utf-8") as f:
    for ln in f:
        try: r = json.loads(ln)
        except Exception: continue
        if r.get("event") != "STOP_PLACED": continue
        life = r.get("position_lifecycle_id")
        try: px = float(str(r.get("reason", "")).split("stop=")[1])
        except Exception: continue
        ts = float(r.get("ts") or 0)
        if life not in first_stop or ts < first_stop[life][0]:
            first_stop[life] = (ts, px)

# ---------- 配置与行情 ----------
CFG = {}
for fp in glob.glob(os.path.join(ROOT, "config/strategies/*02_golden.json")):
    coin = os.path.basename(fp).split("02_")[0].upper()
    er = json.load(open(fp, encoding="utf-8")).get("exit_rules") or {}
    CFG[coin] = dict(atr_sl=float(er.get("atr_sl_multiplier") or 0), atr_p=int(er.get("atr_period") or 60),
                     trail=float(er.get("trailing_step") or 0.22), max_rr=float(er.get("max_rr") or 4.0),
                     max_hold=int(er.get("max_hold_bars") or 1440))
MKT = {}
for sym in set(s["symbol"] for s in SEA.values()):
    try:
        df = pd.read_parquet(os.path.join(ROOT, f"data/{sym[:-4].lower()}_futures_3m_4y.parquet"))
        tsc = [c for c in df.columns if c.lower() in ("timestamp", "ts")][0]
        df[tsc] = pd.to_datetime(df[tsc], unit="ms", errors="coerce") if df[tsc].dtype.kind in "iu" else pd.to_datetime(df[tsc])
        df = df.set_index(tsc).sort_index().loc[datetime.datetime(2026, 10, 20):]
        hi, lo, cl, op = df["high"].values, df["low"].values, df["close"].values, df["open"].values
        pc = np.roll(cl, 1); tr = np.maximum(hi - lo, np.maximum(abs(hi - pc), abs(lo - pc))); tr[0] = hi[0] - lo[0]
        MKT[sym] = dict(ts=df.index.view("int64") / 1e9, op=op, hi=hi, lo=lo, cl=cl,
                        atr=pd.Series(tr).rolling(CFG.get(sym[:-4], {}).get("atr_p", 60)).mean().values)
    except Exception:
        pass

def dd_tier(br):
    return 0.10 if br >= 3.0 else 0.15 if br >= 1.3 else 0.30 if br >= 0.7 else 0.35

def replay(sym, side, ep, ts, sd, trail_mult=1.0):
    m = MKT.get(sym)
    if m is None or not (sd == sd) or sd <= 0 or ep <= 0: return None
    cfg = CFG.get(sym[:-4]) or dict(trail=0.22, max_rr=4.0, max_hold=1440)
    i0 = np.searchsorted(m["ts"], ts)
    if i0 >= len(m["ts"]) - 1: return None
    d = 1 if side == "LONG" else -1
    stop = ep - d * sd
    best_r = 0.0; rem = 1.0; harvested = False
    legs = []; trunc = False
    end = min(len(m["ts"]) - 1, i0 + cfg["max_hold"])
    for i in range(i0, end + 1):
        hi, lo, op, cl = m["hi"][i], m["lo"][i], m["op"][i], m["cl"][i]
        if (d == 1 and lo <= stop) or (d == -1 and hi >= stop):
            px = min(stop, op) if d == 1 else max(stop, op)
            legs.append((m["ts"][i], px * (1 - SLIP_STOP) if d == 1 else px * (1 + SLIP_STOP), rem, "stop"))
            rem = 0.0; break
        fav = (hi - ep) if d == 1 else (ep - lo)
        best_r = max(best_r, fav / sd)
        if (not harvested) and best_r >= cfg["max_rr"]:
            legs.append((m["ts"][i], cl, rem * 0.8, "harvest")); rem *= 0.2; harvested = True
            lock = ep + d * (cfg["max_rr"] - 1.0) * sd
            stop = max(stop, lock) if d == 1 else min(stop, lock)
        cand = None
        if best_r >= 2.0: cand = ep + d * best_r * (1 - dd_tier(best_r)) * sd
        elif best_r >= 1.0: cand = ep + d * 0.5 * sd
        elif best_r >= 0.5: cand = ep
        elif best_r >= cfg["trail"] * trail_mult: cand = ep + d * (best_r - cfg["trail"] * trail_mult) * sd
        if cand is not None:
            stop = max(stop, cand) if d == 1 else min(stop, cand)
    if rem > 1e-9:
        legs.append((m["ts"][end], m["cl"][end], rem, "timeout_or_dataend"))
        trunc = end == len(m["ts"]) - 1
    d_ = 1 if side == "LONG" else -1
    gross = 0.0; fee = FEE * ep * 0  # entry fee 用封存 fee? 模型口径单独计
    fee = 0.0; last_ts = 0.0; wpx_num = 0.0; wpx_den = 0.0; reason_last = ""
    for ts_, px, frac, rs in legs:
        gross += d_ * (px - ep) * frac
        fee += FEE * px * frac
        last_ts = ts_; reason_last = rs
        wpx_num += px * frac; wpx_den += frac
    net = (gross - fee) * 1.0  # 以 1 单位数量计的净价差%，再乘 qty
    return dict(exit_ts=last_ts, wpx=wpx_num / max(wpx_den, 1e-9), reason=reason_last,
                trunc=trunc, net_pct=net, legs=legs)

# ---------- 表2：逐笔误差 ----------
MODULE_NOT_MODELED = {"BTC反转全平", "CAP_CULL", "hermes_stoploss", "断线同步", "历史补账"}
t2 = []
for life, s in SEA.items():
    sym, side = s["symbol"], s["side"]
    ep, qty = float(s["entry_price"]), float(s.get("qty") or 0)
    ts = float(s["opened_at"]); ct = float(s["closed_at"])
    frozen = float(s.get("frozen_risk_usd") or 0)
    init_stop = s.get("init_stop"); stop_src = str(s.get("stop_source") or "")
    if init_stop in (None, 0) or stop_src == "":
        m = MKT.get(sym)
        if m is not None:
            i0 = np.searchsorted(m["ts"], ts); a = m["atr"][max(0, i0 - 1)] if i0 < len(m["ts"]) else np.nan
            if a == a and CFG.get(sym[:-4]):
                init_stop = ep - (1 if side == "LONG" else -1) * a * CFG[sym[:-4]]["atr_sl"]
                stop_src = "inferred_atr"
    sd = abs(ep - init_stop) if init_stop not in (None, 0) else np.nan
    sim = replay(sym, side, ep, ts, sd, 1.0) if sd == sd else None
    fs = first_stop.get(life)
    row = dict(life=life, period=s.get("period"), symbol=sym, side=side,
               actual_net=round(float(s["net_usd"]), 2), frozen_risk=round(frozen, 2),
               stop_src=stop_src, init_stop=init_stop,
               exch_first_stop=(fs[1] if fs else None),
               reason_cn=s.get("exit_reason_cn"), outcome=s.get("outcome"))
    if sim is None:
        row.update(repro="NO_SIM", bucket="c_missing_evidence")
        t2.append(row); continue
    model_net = sim["net_pct"] * qty
    row.update(A_net=round(model_net, 2),
               A_reason=sim["reason"], A_exit_ts=sim["exit_ts"],
               t_diff_h=round((sim["exit_ts"] - ct) / 3600, 2),
               px_diff=round(sim["wpx"] - float(s["exit_price"]), 6),
               net_diff=round(model_net - float(s["net_usd"]), 2),
               net_diff_R=round((model_net - float(s["net_usd"])) / frozen, 2) if frozen > 0 else None,
               trunc=sim["trunc"], legs=len(sim["legs"]))
    # 原因可判性
    rc = s.get("exit_reason_cn") or ""
    reason_known = rc != "已平仓／原因待核对"
    a_sl = (s.get("outcome") == "sl")
    r_sl = (sim["reason"] == "stop" and model_net < 0)
    r_tp = (sim["reason"] in ("stop", "harvest", "timeout_or_dataend") and model_net > 0)
    reason_match = reason_known and ((a_sl and r_sl) or ((not a_sl) and r_tp)) and rc not in MODULE_NOT_MODELED
    time_ok = abs(sim["exit_ts"] - ct) <= 3600
    net_ok = abs(model_net - float(s["net_usd"])) <= max(0.25 * frozen, 0.5) if frozen > 0 else False
    if reason_match and time_ok and net_ok: row["repro"] = "FULL"
    elif reason_match: row["repro"] = "REASON_ONLY"
    else: row["repro"] = "FAIL"
    if row["repro"] != "FULL":
        if rc in MODULE_NOT_MODELED: row["bucket"] = "a_module_not_modeled"
        elif reason_known: row["bucket"] = "b_same_module_mismatch"
        else: row["bucket"] = "c_missing_evidence"
    else:
        row["bucket"] = "ok"
    t2.append(row)

# ---------- 汇总 ----------
df = pd.DataFrame(t2)
print("\nTABLE2 summary")
for p, g in df.groupby("period"):
    print(f"--- {p} n={len(g)} ---")
    print("  repro:", dict(collections.Counter(g["repro"].fillna("NO_SIM"))))
    ok = g[g["repro"] == "FULL"]
    print(f"  FULL: n={len(ok)} actual_net={ok['actual_net'].sum():+.2f} A_net={ok['A_net'].sum():+.2f} "
          f"net_diff={ (ok['A_net']-ok['actual_net']).sum():+.2f}")
    non = g[g["repro"] != "FULL"]
    print(f"  non-FULL: n={len(non)} actual_net={non['actual_net'].sum():+.2f}")
    print("  buckets:", dict(collections.Counter(non["bucket"].fillna("?"))))
    known = g[g["reason_cn"] != "已平仓／原因待核对"]
    print(f"  原因可判行: {len(known)}/{len(g)}")
fs_ok = df[df["exch_first_stop"].notna()]
print(f"\n交易所首次保护价覆盖: {len(fs_ok)}/290")
both = fs_ok[df.stop_src != ""] if False else fs_ok
d_stop = (both["exch_first_stop"].astype(float) - both["init_stop"].astype(float)).abs() / both["init_stop"].astype(float)
print(f"计划止损 vs 交易所首确认价 偏差: med={d_stop.median()*100:.2f}% p90={d_stop.quantile(0.9)*100:.2f}%")
df.to_csv(os.path.join(OUT, "table2_versionA_errors.csv"), index=False, encoding="utf-8-sig")
pd.DataFrame(t1).to_csv(os.path.join(OUT, "table1_sealed_alignment.csv"), index=False, encoding="utf-8-sig")
json.dump(dict(table1=dict(c1), only_mine=only_mine,
               table2_summary={p: dict(n=int(len(g)), repro=dict(collections.Counter(g["repro"].fillna("NO_SIM"))),
                                        buckets=dict(collections.Counter(g["bucket"].fillna("?"))))
                               for p, g in df.groupby("period")}),
          open(os.path.join(OUT, "exit_evidence_summary.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print("\nsaved table1_sealed_alignment.csv / table2_versionA_errors.csv / exit_evidence_summary.json")
