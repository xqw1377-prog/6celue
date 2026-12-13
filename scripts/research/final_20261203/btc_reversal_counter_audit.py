"""Read-only: do B-period losses concentrate in BTC-reversal windows
and/or counter-BTC opens?

Definitions fixed before looking at splits.
No production changes.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent / "out"
TZ = timezone(timedelta(hours=8))

# Pre-registered
LEAN_THR = 0.01          # |4h ret| >= 1% → directional lean
REV_RECENT = 0.015       # recent 4h |ret| >= 1.5%
REV_PRIOR_MIN = 0.005    # prior 4h had at least 0.5% the other way
BARS_4H = 80             # 3m * 80 = 4h
BARS_1H = 20


def dt(ts: float) -> str:
    return datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d %H:%M:%S")


def main():
    df = pd.read_parquet(ROOT / "data" / "btc_futures_3m_4y.parquet")
    ts = df["timestamp"].astype(np.int64).to_numpy()
    close = df["close"].astype(float).to_numpy()

    def idx_at(t_s: float) -> int:
        return int(np.searchsorted(ts, int(t_s * 1000), side="right") - 1)

    def ret(i: int, n: int) -> float | None:
        if i < n or i < 0:
            return None
        a, b = close[i - n], close[i]
        if a <= 0 or b <= 0:
            return None
        return b / a - 1.0

    def lean(r: float | None, thr: float = LEAN_THR) -> str:
        if r is None:
            return "UNKNOWN"
        if r >= thr:
            return "UP"
        if r <= -thr:
            return "DOWN"
        return "FLAT"

    trades = [
        json.loads(l)
        for l in (OUT / "risk_ledger_nov2026.jsonl").read_text(encoding="utf-8").splitlines()
        if l.strip()
    ]

    rows = []
    for t in trades:
        i = idx_at(t["opened_at"])
        r4 = ret(i, BARS_4H)
        r4_prior = ret(i - BARS_4H, BARS_4H) if i >= 2 * BARS_4H else None
        r1 = ret(i, BARS_1H)
        ln = lean(r4)

        side = t.get("side") or "UNKNOWN"
        # counter to BTC 4h lean
        if ln == "DOWN" and side == "LONG":
            vs_btc = "COUNTER"
        elif ln == "UP" and side == "SHORT":
            vs_btc = "COUNTER"
        elif ln in {"UP", "DOWN"} and side in {"LONG", "SHORT"}:
            vs_btc = "WITH"
        elif ln == "FLAT":
            vs_btc = "FLAT_BTC"
        else:
            vs_btc = "UNKNOWN"

        # reversal: prior 4h and recent 4h opposite signs, recent material
        is_rev = False
        rev_kind = None
        if r4 is not None and r4_prior is not None:
            if abs(r4) >= REV_RECENT and abs(r4_prior) >= REV_PRIOR_MIN and (r4 * r4_prior) < 0:
                is_rev = True
                rev_kind = "4h_sign_flip"
        # sharp 1h against prior 4h lean
        sharp_against = False
        if r1 is not None and r4_prior is not None:
            prior_lean = lean(r4_prior, 0.005)
            if prior_lean == "UP" and r1 <= -REV_RECENT:
                sharp_against = True
            if prior_lean == "DOWN" and r1 >= REV_RECENT:
                sharp_against = True
        if sharp_against:
            is_rev = True
            rev_kind = (rev_kind + "+1h_against_prior") if rev_kind else "1h_against_prior4h"

        # hold-window BTC path adverse to side (first 4h of hold or until close)
        closed = t.get("opened_at")
        # use closed_at from ledger? not stored — approximate from path on BTC only
        # mark adverse if within next 80 bars BTC moves >=1.5% against side
        adverse_hold = False
        mfe_btc = None
        if i >= 0 and i + 1 < len(close):
            fwd = close[i + 1 : i + 1 + BARS_4H]
            if len(fwd):
                if side == "LONG":
                    # adverse = BTC drop
                    mfe_btc = float(np.min(fwd) / close[i] - 1.0)
                    adverse_hold = mfe_btc <= -REV_RECENT
                elif side == "SHORT":
                    mfe_btc = float(np.max(fwd) / close[i] - 1.0)
                    adverse_hold = mfe_btc >= REV_RECENT

        rows.append(
            {
                **t,
                "btc_ret_4h": None if r4 is None else round(r4, 5),
                "btc_ret_4h_prior": None if r4_prior is None else round(r4_prior, 5),
                "btc_ret_1h": None if r1 is None else round(r1, 5),
                "btc_lean": ln,
                "vs_btc": vs_btc,
                "in_reversal_window": is_rev,
                "reversal_kind": rev_kind,
                "btc_adverse_hold_1p5": adverse_hold,
                "btc_extreme_against_hold": None if mfe_btc is None else round(mfe_btc, 5),
            }
        )

    def summarize(subset, label):
        if not subset:
            return {"label": label, "n": 0, "net_usd": 0.0, "share_of_parent_net": None}
        net = sum(r["net_usd"] for r in subset)
        losses = [r for r in subset if r["net_usd"] < 0]
        wins = [r for r in subset if r["net_usd"] > 0]
        return {
            "label": label,
            "n": len(subset),
            "net_usd": round(net, 4),
            "n_loss": len(losses),
            "loss_usd": round(sum(r["net_usd"] for r in losses), 4),
            "n_win": len(wins),
            "win_usd": round(sum(r["net_usd"] for r in wins), 4),
            "avg_net": round(net / len(subset), 4),
        }

    def pack(period_rows, parent_net):
        out = {
            "n": len(period_rows),
            "net_usd": round(sum(r["net_usd"] for r in period_rows), 4),
            "by_vs_btc": {},
            "by_reversal": {},
            "combo": {},
            "long_short_x_vs_btc": {},
        }
        for key in ("COUNTER", "WITH", "FLAT_BTC", "UNKNOWN"):
            sub = [r for r in period_rows if r["vs_btc"] == key]
            s = summarize(sub, key)
            s["share_of_period_net"] = (
                round(s["net_usd"] / parent_net, 4) if parent_net else None
            )
            s["share_of_period_n"] = round(len(sub) / len(period_rows), 4) if period_rows else None
            out["by_vs_btc"][key] = s
        for key, pred in (
            ("in_reversal", lambda r: r["in_reversal_window"]),
            ("not_reversal", lambda r: not r["in_reversal_window"]),
            ("adverse_hold_btc", lambda r: r["btc_adverse_hold_1p5"]),
            ("not_adverse_hold", lambda r: not r["btc_adverse_hold_1p5"]),
        ):
            sub = [r for r in period_rows if pred(r)]
            s = summarize(sub, key)
            s["share_of_period_net"] = (
                round(s["net_usd"] / parent_net, 4) if parent_net else None
            )
            out["by_reversal"][key] = s
        for rev in (True, False):
            for vs in ("COUNTER", "WITH", "FLAT_BTC"):
                sub = [
                    r
                    for r in period_rows
                    if r["in_reversal_window"] is rev and r["vs_btc"] == vs
                ]
                k = f"{'REV' if rev else 'NO_REV'}×{vs}"
                s = summarize(sub, k)
                s["share_of_period_net"] = (
                    round(s["net_usd"] / parent_net, 4) if parent_net else None
                )
                out["combo"][k] = s
        for side in ("LONG", "SHORT"):
            for vs in ("COUNTER", "WITH", "FLAT_BTC"):
                sub = [r for r in period_rows if r["side"] == side and r["vs_btc"] == vs]
                out["long_short_x_vs_btc"][f"{side}×{vs}"] = summarize(sub, f"{side}×{vs}")
        return out

    A = [r for r in rows if str(r.get("period", "")).startswith("A_")]
    B = [r for r in rows if str(r.get("period", "")).startswith("B_")]
    a_net = sum(r["net_usd"] for r in A)
    b_net = sum(r["net_usd"] for r in B)

    # top loss days for counter/rev
    by_day = defaultdict(lambda: {"n": 0, "net": 0.0, "counter_net": 0.0, "rev_net": 0.0, "counter_n": 0, "rev_n": 0})
    for r in B:
        d = r["day"]
        by_day[d]["n"] += 1
        by_day[d]["net"] += r["net_usd"]
        if r["vs_btc"] == "COUNTER":
            by_day[d]["counter_n"] += 1
            by_day[d]["counter_net"] += r["net_usd"]
        if r["in_reversal_window"]:
            by_day[d]["rev_n"] += 1
            by_day[d]["rev_net"] += r["net_usd"]
    day_table = []
    for d, v in sorted(by_day.items()):
        day_table.append(
            {
                "day": d,
                "n": v["n"],
                "net": round(v["net"], 2),
                "counter_n": v["counter_n"],
                "counter_net": round(v["counter_net"], 2),
                "rev_n": v["rev_n"],
                "rev_net": round(v["rev_net"], 2),
            }
        )

    # worst individual counter / rev losses in B
    worst = sorted(B, key=lambda r: r["net_usd"])[:15]
    worst_rows = [
        {
            "when": r["opened_at_str"],
            "symbol": r["symbol"],
            "side": r["side"],
            "net": round(r["net_usd"], 2),
            "btc_lean": r["btc_lean"],
            "btc_ret_4h": r["btc_ret_4h"],
            "vs_btc": r["vs_btc"],
            "rev": r["in_reversal_window"],
            "rev_kind": r["reversal_kind"],
            "adverse_hold": r["btc_adverse_hold_1p5"],
            "entry_source": r.get("entry_source") or "UNKNOWN",
        }
        for r in worst
    ]

    # Hypothesis test language
    b_pack = pack(B, b_net)
    counter_net = b_pack["by_vs_btc"]["COUNTER"]["net_usd"]
    with_net = b_pack["by_vs_btc"]["WITH"]["net_usd"]
    rev_net = b_pack["by_reversal"]["in_reversal"]["net_usd"]
    norev_net = b_pack["by_reversal"]["not_reversal"]["net_usd"]
    counter_share_n = b_pack["by_vs_btc"]["COUNTER"]["share_of_period_n"]
    counter_share_net = b_pack["by_vs_btc"]["COUNTER"]["share_of_period_net"]

    # "mainly from" if counter accounts for >=50% of |negative contribution|
    # Use loss_usd magnitude
    b_loss_total = sum(r["net_usd"] for r in B if r["net_usd"] < 0)
    counter_loss = sum(r["net_usd"] for r in B if r["vs_btc"] == "COUNTER" and r["net_usd"] < 0)
    rev_loss = sum(r["net_usd"] for r in B if r["in_reversal_window"] and r["net_usd"] < 0)
    counter_or_rev_loss = sum(
        r["net_usd"]
        for r in B
        if (r["vs_btc"] == "COUNTER" or r["in_reversal_window"]) and r["net_usd"] < 0
    )

    if b_loss_total < 0:
        counter_loss_share = counter_loss / b_loss_total
        rev_loss_share = rev_loss / b_loss_total
        either_loss_share = counter_or_rev_loss / b_loss_total
    else:
        counter_loss_share = rev_loss_share = either_loss_share = None

    verdict = {
        "counter_is_majority_of_B_losses": bool(
            counter_loss_share is not None and counter_loss_share >= 0.5
        ),
        "reversal_is_majority_of_B_losses": bool(
            rev_loss_share is not None and rev_loss_share >= 0.5
        ),
        "either_is_majority_of_B_losses": bool(
            either_loss_share is not None and either_loss_share >= 0.5
        ),
        "counter_loss_share_of_B_losses": None
        if counter_loss_share is None
        else round(counter_loss_share, 4),
        "reversal_loss_share_of_B_losses": None
        if rev_loss_share is None
        else round(rev_loss_share, 4),
        "either_loss_share_of_B_losses": None
        if either_loss_share is None
        else round(either_loss_share, 4),
        "note": (
            "COUNTER = open against BTC 4h lean (|ret|>=1%). "
            "Reversal = 4h sign-flip with |recent|>=1.5% and |prior|>=0.5%, "
            "or 1h move >=1.5% against prior 4h lean. "
            "Shares are of sum of losing trades' net (not of period net)."
        ),
    }

    # Soften: also WITH-trend losses matter?
    with_loss = sum(r["net_usd"] for r in B if r["vs_btc"] == "WITH" and r["net_usd"] < 0)
    flat_loss = sum(r["net_usd"] for r in B if r["vs_btc"] == "FLAT_BTC" and r["net_usd"] < 0)

    result = {
        "definitions": {
            "lean_thr_4h": LEAN_THR,
            "reversal_recent_4h": REV_RECENT,
            "reversal_prior_min": REV_PRIOR_MIN,
            "counter": "LONG when BTC lean DOWN; SHORT when BTC lean UP",
        },
        "period_A": pack(A, a_net),
        "period_B": b_pack,
        "B_loss_decomposition": {
            "all_losses_usd": round(b_loss_total, 4),
            "counter_losses_usd": round(counter_loss, 4),
            "with_losses_usd": round(with_loss, 4),
            "flat_losses_usd": round(flat_loss, 4),
            "reversal_window_losses_usd": round(rev_loss, 4),
            "counter_or_reversal_losses_usd": round(counter_or_rev_loss, 4),
        },
        "verdict": verdict,
        "B_days": day_table,
        "B_worst_15": worst_rows,
        "plain": None,
    }

    # plain language
    parts = []
    parts.append(
        f"B段亏损单合计 {b_loss_total:.2f}U：逆向(COUNTER)占其中 {100*(counter_loss_share or 0):.1f}%（{counter_loss:.2f}U），"
        f"反转窗占 {100*(rev_loss_share or 0):.1f}%（{rev_loss:.2f}U），二者并集 {100*(either_loss_share or 0):.1f}%。"
    )
    parts.append(
        f"COUNTER 笔数占比 {100*(counter_share_n or 0):.1f}%，净额 {counter_net:.2f}U；WITH 净额 {with_net:.2f}U；"
        f"反转窗净额 {rev_net:.2f}U，非反转窗 {norev_net:.2f}U。"
    )
    if verdict["either_is_majority_of_B_losses"]:
        parts.append("你的假设在「占亏损单金额过半」意义上成立（反转∪逆向）；仍需看来源字段才能缩具体路径。")
    else:
        parts.append("反转∪逆向未占到亏损单金额过半，不能把后半段亏损主要归到这两类。")
    if with_loss < -10:
        parts.append(f"顺 BTC 的亏损单仍有 {with_loss:.2f}U，说明不全是逆向问题。")
    result["plain"] = " ".join(parts)

    (OUT / "btc_reversal_counter_audit.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    # also write annotated trades for B
    (OUT / "btc_reversal_counter_B_trades.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in B) + "\n",
        encoding="utf-8",
    )
    print(result["plain"])
    print(json.dumps(result["verdict"], ensure_ascii=False, indent=2))
    print(json.dumps(result["B_loss_decomposition"], ensure_ascii=False, indent=2))
    print("by_vs_btc", json.dumps(result["period_B"]["by_vs_btc"], ensure_ascii=False, indent=2))
    print("by_reversal", json.dumps(result["period_B"]["by_reversal"], ensure_ascii=False, indent=2))
    print("worst", json.dumps(worst_rows[:8], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
