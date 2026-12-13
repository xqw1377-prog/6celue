"""Near-live funnel for stall-switch P0 candidates. Read only.

Does not retune filters to force 13 fills. Missing evidence stays unknown.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.research.aligned_switch_abc import impulse_windows, load_btc, logged_windows  # noqa: E402

Z = timezone(timedelta(hours=8))
T0 = datetime(2026, 11, 18, tzinfo=Z).timestamp()
T1 = datetime(2026, 11, 26, tzinfo=Z).timestamp()


def bucket(reason: str, status: str) -> str:
    r = reason or ""
    if r.startswith("FILLED") or status == "CONSUMED" and r.startswith("ORDER_INTENT_ACK"):
        return "成交或已提交"
    if r.startswith("FILLED"):
        return "成交或已提交"
    if "SIGNAL_TTL_EXPIRED" in r or "SIGNAL_MAX_AGE" in r:
        return "确认队列过期"
    if r.startswith("TRY_OPEN_FAIL"):
        return "开仓阶段失败"
    if "MrWindowNewRisk" in r or "MaxTotal" in r or "MaxSame" in r or "BREACH_OPEN" in r:
        return "仓位或风险约束"
    if r.startswith("FINAL_GATE:P0GuardBlock"):
        return "提交时守卫已撤权"
    if r.startswith("FINAL_GATE"):
        return "终检失败"
    if not r and status in {"CREATED", "WAITING", "CONFIRMED", "SUBMITTING", "SUSPENDED"}:
        return "队列仍未终态"
    if not r:
        return "原因空缺"
    return "其他已记录原因"


def main():
    logged = logged_windows()
    print("logged windows", len(logged))
    ts, op, hi, lo, cl, vol = load_btc()
    replay = [w for w in impulse_windows(ts, op, hi, lo, cl, vol) if T0 <= w["start"] < T1]
    unmatched = []
    for a, b, side in logged:
        if not any(w["side"] == side and abs(w["start"] - a) <= 15 * 60 for w in replay):
            same = [w for w in replay if w["side"] == side]
            nearest = min(same, key=lambda w: abs(w["start"] - a)) if same else None
            gap = abs(nearest["start"] - a) / 60 if nearest else None
            unmatched.append((a, b, side, gap))
    print("replay windows in week", len(replay), "unmatched logged", len(unmatched))
    for a, b, side, gap in unmatched:
        print(
            " UNMATCHED",
            datetime.fromtimestamp(a, Z).strftime("%m-%d %H:%M:%S"),
            side,
            "hours",
            round((b - a) / 3600, 2),
            "nearest_min",
            None if gap is None else round(gap, 1),
        )

    p0 = defaultdict(list)
    pat = re.compile(r"\[([A-Z0-9]+)_V5: P0_ALIGNED_MR (LONG|SHORT)")
    with (ROOT / "state_live" / "logs" / "live_20261116_134101.out.log").open(encoding="utf8", errors="ignore") as f:
        for line in f:
            if "P0_ALIGNED_MR" not in line or not line.startswith("2026-11-"):
                continue
            m = pat.search(line)
            if not m:
                continue
            ts_ = datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=Z).timestamp()
            p0[m.group(1)].append((ts_, m.group(2)))

    items = json.load(open(ROOT / "state_live" / "confirm_queue.json", encoding="utf8"))["items"]
    intents = {
        x["client_order_id"]: x
        for x in json.load(open(ROOT / "state_live" / "order_intents.json", encoding="utf8"))["intents"]
        if x.get("client_order_id")
    }
    trades = {}
    for line in open(ROOT / "state_live" / "trades.jsonl", encoding="utf8"):
        r = json.loads(line)
        coid = r.get("open_client_order_id") or ""
        it = intents.get(coid)
        if not it or r.get("invalid_for_parity") or float(r.get("quantity") or 0) <= 0 or not r.get("closed_at"):
            continue
        sub = float(it.get("submit_attempted_at") or 0)
        if not (T0 <= sub < T1):
            continue
        trades[coid] = dict(
            net=float(r.get("pnl_usd") or 0) - abs(float(r.get("fee_usd") or 0)),
            opened=float(r.get("open_fill_ts") or r.get("opened_at") or 0),
            closed=float(r.get("close_fill_ts") or r.get("closed_at") or 0),
            side=str(it.get("side") or "").upper(),
            coin=it["symbol"].replace("USDT", ""),
        )

    cands = []
    for it in items:
        created = float(it.get("created_at") or 0)
        if not (T0 <= created < T1):
            continue
        coin = str(it.get("symbol") or "").replace("USDT", "")
        side = str(it.get("side") or "").upper()
        if not any(abs(ts_ - created) <= 3 and sd == side for ts_, sd in p0.get(coin, [])):
            continue
        w = next((w for w in logged if w[2] == side and w[0] <= created < w[1]), None)
        if not w:
            continue
        tr = trades.get(str(it.get("client_order_id") or ""))
        stale = bool(tr and tr["opened"] + 60 < created)
        if stale:
            tr = None
        cands.append(dict(it=it, tr=tr, w=w, coin=coin, side=side, created=created))

    print("armed p0 in logged windows", len(cands), "clean fills", sum(c["tr"] is not None for c in cands))
    by = Counter()
    reason = Counter()
    filled_u = 0.0
    for c in cands:
        st = str(c["it"].get("status") or "")
        rs = str(c["it"].get("consume_reason") or "")
        b = bucket(rs, st)
        if c["tr"] is not None:
            b = "真实成交"
            filled_u += c["tr"]["net"]
        by[b] += 1
        reason[rs[:80] or f"(empty status={st})"] += 1
    print("funnel")
    for k, v in by.most_common():
        print(f"  {v:4d}  {k}")
    print("filled U", round(filled_u, 4))
    print("filled queue reasons")
    fr = Counter(str(c["it"].get("consume_reason") or "") or f"(empty {c['it'].get('status')})" for c in cands if c["tr"])
    for k, v in fr.most_common():
        print(f"  {v:4d}  {k[:80]}")
    print("reasons")
    for k, v in reason.most_common():
        print(f"  {v:4d}  {k}")

    # capacity rejects inside logged windows, from the signal log
    cap_keys = ("MaxTotalPositions", "MaxSameDirectionPositions", "MrWindowNewRisk", "RiskBudget:BREACH_OPEN")
    inside = Counter()
    outside = Counter()
    open_spans = [(c["tr"]["opened"], c["tr"]["closed"], c["side"]) for c in cands if c["tr"]]
    overlap = Counter()
    for line in open(ROOT / "state_live" / "signals.jsonl", encoding="utf8"):
        r = json.loads(line)
        ts_ = float(r.get("timestamp") or 0)
        if not (T0 <= ts_ < T1):
            continue
        why = str(r.get("reject_reason") or "")
        if not any(k in why for k in cap_keys):
            continue
        key = why.split("(")[0][:40]
        w = next((w for w in logged if w[0] <= ts_ < w[1]), None)
        if not w:
            outside[key] += 1
            continue
        inside[key] += 1
        if any(a <= ts_ <= b for a, b, _s in open_spans):
            overlap[key] += 1
    print("capacity rejects inside switch windows")
    for k, v in inside.most_common():
        print(f"  {v:4d}  overlap_open_aligned_fill {overlap[k]:4d}  {k}")
    print("same reasons outside those windows")
    for k, v in outside.most_common():
        print(f"  {v:4d}  {k}")

    shadow = ROOT / "state_live" / "orthogonal_shadow.jsonl"
    if shadow.exists():
        first = shadow.open(encoding="utf8").readline()
        print("orthogonal_shadow first", first[:180].replace("\n", ""))
    else:
        print("orthogonal_shadow missing")
    print("coin state on queue items", sum(1 for c in cands if c["it"].get("coin_state") or c["it"].get("coin_trend")))


if __name__ == "__main__":
    main()
