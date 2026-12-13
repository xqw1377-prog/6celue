# -*- coding: utf-8 -*-
"""每小时交易审计（只读）。用法: python -X utf8 scripts/audit/hourly_trade_audit.py
输出: stdout 的人类可读摘要 + analysis/hourly_audit/audit_YYYYMMDD_HHMM.json
覆盖: 最近1小时成交、当日累计、权益曲线、信号漏斗、风控标志、已知缺陷监测。
原则: 只读；任何文件缺失按"证据缺失"记录，不臆造。
"""
import json, os, glob, time, datetime, collections

ROOT = r"C:\Users\xqw13\6celue_v5"
SL = os.path.join(ROOT, "state_live")
OUTD = os.path.join(ROOT, "analysis", "hourly_audit")
os.makedirs(OUTD, exist_ok=True)
NOW = time.time()
H1 = 3600.0
flags = []          # (level, code, detail)  level: CRIT/WARN/INFO

def load_jsonl(fp):
    rows = []
    try:
        with open(fp, encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln: continue
                try: rows.append(json.loads(ln))
                except Exception: pass
    except FileNotFoundError:
        return rows, False
    return rows, True

def add(lv, code, detail): flags.append((lv, code, detail))

# ---------- 1. 权益与后端活性 ----------
eq_rows, eq_ok = load_jsonl(os.path.join(SL, "equity_snapshots.jsonl"))
cur_eq = None; eq_1h = None; last_eq_ts = 0
if eq_ok and eq_rows:
    snap = []
    for r in eq_rows:
        try:
            ts = float(r.get("ts") or 0); v = r.get("equity")
            if ts and v is not None: snap.append((ts, float(v)))
        except Exception: pass
    snap.sort()
    if snap:
        cur_eq = snap[-1][1]; last_eq_ts = snap[-1][0]
        for ts, v in reversed(snap):
            if NOW - ts >= H1: eq_1h = v; break
        age_min = (NOW - last_eq_ts) / 60
        if age_min > 10:
            add("CRIT", "BACKEND_STALE", f"权益快照已 {age_min:.0f} 分钟未更新（最后 {datetime.datetime.fromtimestamp(last_eq_ts):%H:%M}），后端可能停机")
        day0 = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        day_snaps = [v for ts, v in snap if ts >= day0]
        day_peak = max(day_snaps) if day_snaps else cur_eq
else:
    add("WARN", "NO_EQUITY_DATA", "equity_snapshots.jsonl 缺失或为空")

# ---------- 2. 成交（1小时窗 + 当日） ----------
tr, tr_ok = load_jsonl(os.path.join(SL, "trades.jsonl"))
def trades_since(t0):
    out = []
    for r in tr:
        try:
            c = float(r.get("closed_at") or 0)
            if c >= t0 and r.get("pnl_known"): out.append(r)
        except Exception: pass
    return out
t1h = trades_since(NOW - H1)
day0 = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
tday = trades_since(day0)
def agg(rows):
    n = len(rows)
    if not n: return dict(n=0)
    net = sum(float(r.get("pnl_usd") or 0) - float(r.get("fee_usd") or 0) for r in rows)
    fee = sum(float(r.get("fee_usd") or 0) for r in rows)
    wins = sum(1 for r in rows if (float(r.get("pnl_usd") or 0) - float(r.get("fee_usd") or 0)) > 0)
    sl = sum(1 for r in rows if str(r.get("outcome")) == "sl")
    worst = min(rows, key=lambda r: float(r.get("pnl_usd") or 0)) if rows else None
    return dict(n=n, net=round(net, 2), fee=round(fee, 2), wr=round(wins / n * 100),
                sl=sl, worst=(None if worst is None else dict(
                    sym=worst.get("symbol"), usd=round(float(worst.get("pnl_usd") or 0), 2),
                    out=worst.get("outcome"))))
a1, aday = agg(t1h), agg(tday)

# 日损断路器（当前生效 10%）
if cur_eq and day_peak and aday.get("n"):
    day_dd = (cur_eq / day_peak - 1) * 100
    realized_dd = aday["net"] / day_peak * 100 * -1
    if day_dd <= -10: add("CRIT", "DAILY_LOSS_BREACH", f"日内权益回撤 {day_dd:.1f}% 已达 10% 断路线")
    elif day_dd <= -7: add("WARN", "DAILY_LOSS_APPROACH", f"日内权益回撤 {day_dd:.1f}%，逼近 10% 断路线")

# 连续同币止损
consec = 0; last_sym = None
for r in sorted(t1h, key=lambda r: float(r.get("closed_at") or 0)):
    s = r.get("symbol")
    if s == last_sym and str(r.get("outcome")) == "sl": consec += 1
    elif str(r.get("outcome")) == "sl": consec, last_sym = 1, s
    else: consec, last_sym = 0, s
if consec >= 3: add("WARN", "SYMBOL_SL_STREAK", f"{last_sym} 最近 1 小时连续 {consec} 笔止损")

# P0_ALIGNED_MR 监测（半仓 bug 是否仍在生产：frozen_risk≈全仓）
p0 = [r for r in t1h if r.get("sizing_source") == "P0_ALIGNED_MR"]
if p0:
    add("INFO", "P0_ALIGNED_MR_ACTIVE", f"最近 1 小时 {len(p0)} 笔 P0_ALIGNED_MR（注意: entry_mode 覆写 bug 未确认修复前按全仓风险看待）")

# ---------- 3. 信号漏斗（1小时） ----------
sig, sig_ok = load_jsonl(os.path.join(SL, "signals.jsonl"))
s_ex = s_rej = 0; rej_top = collections.Counter()
for r in sig:
    try:
        ts = float(r.get("timestamp") or 0)
    except Exception: continue
    if ts < NOW - H1: continue
    act = str(r.get("action") or "")
    if act == "executed": s_ex += 1
    elif act == "rejected":
        s_rej += 1
        rej_top[str(r.get("reject_reason") or "?").split("(")[0].split("|")[0].strip()] += 1

# ---------- 4. 运行状态 ----------
st = {}
try:
    st = json.load(open(os.path.join(SL, "state.json"), encoding="utf-8"))
except Exception:
    add("WARN", "NO_STATE", "state.json 不可读")
open_pos = []
try:
    agents = st.get("agents") or st
    if isinstance(agents, dict):
        for sym, a in agents.items():
            try:
                if a.get("position_open"): open_pos.append((sym, a.get("event_mode") or ""))
            except Exception: pass
except Exception: pass
ev = st.get("event_state") or {}
if str(ev.get("mode")) in ("REDUCE_ONLY", "PANIC_EXIT"):
    add("WARN", "EVENT_MODE", f"事件态 {ev.get('mode')}: {ev.get('reason')}")
sides = collections.Counter()
try:
    for sym, _ in open_pos:
        sides[sym] += 1
except Exception: pass

# 汇总
res = dict(ts=NOW, ts_str=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
           equity=dict(cur=cur_eq, chg_1h=(round(cur_eq - eq_1h, 2) if (cur_eq and eq_1h) else None)),
           last_hour=a1, today=aday, signals=dict(executed=s_ex, rejected=s_rej,
           top_rejects=dict(rej_top.most_common(5))), open_positions=len(open_pos),
           flags=[dict(level=l, code=c, detail=d) for l, c, d in flags])
fp = os.path.join(OUTD, datetime.datetime.now().strftime("audit_%Y%m%d_%H%M.json"))
json.dump(res, open(fp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

print(f"=== 小时审计 {res['ts_str']} ===")
print(f"权益: {cur_eq if cur_eq is None else round(cur_eq,2)}  1h变化: {res['equity']['chg_1h']}")
print(f"近1小时成交: {a1}")
print(f"当日累计: {aday}")
print(f"近1小时信号: 执行 {s_ex} / 拒绝 {s_rej}  top拒绝: {dict(rej_top.most_common(3))}")
print(f"持仓数: {len(open_pos)}")
if flags:
    for l, c, d in flags: print(f"[{l}] {c}: {d}")
else:
    print("标志: 无")
print(f"artifact: {fp}")
