# -*- coding: utf-8 -*-
"""收口表1/表2/归因：只读现有产物，不重跑策略回放。"""
from __future__ import annotations

import collections
import datetime as dt
import json
from pathlib import Path

import pandas as pd

ROOT = Path(r"C:\Users\xqw13\6celue_v5")
OUT = ROOT / "analysis" / "trail_replay_20261203"
T0 = dt.datetime(2026, 11, 1).timestamp()

SEA: dict = {}
with open(ROOT / "scripts/research/final_20261203/out/same_ledger_4h24h_rows.jsonl", encoding="utf-8") as f:
    for ln in f:
        r = json.loads(ln)
        SEA[r["position_lifecycle_id"]] = r

mine: dict = {}
with open(ROOT / "state_live/trades.jsonl", encoding="utf-8") as f:
    for ln in f:
        try:
            r = json.loads(ln)
        except Exception:
            continue
        o = float(r.get("opened_at") or 0)
        c = float(r.get("closed_at") or 0)
        if o < T0 or c < o or not r.get("pnl_known"):
            continue
        life = r.get("position_lifecycle_id") or r.get("signal_id")
        mine[life] = {
            "pnl": float(r.get("pnl_usd") or 0),
            "fee": float(r.get("fee_usd") or 0),
            "net": float(r.get("pnl_usd") or 0) - float(r.get("fee_usd") or 0),
            "symbol": r.get("symbol"),
            "opened_at": o,
            "closed_at": c,
            "exit_reason": r.get("exit_reason_cn") or r.get("exit_reason") or "",
            "outcome": r.get("outcome"),
            "raw": r,
        }

only_mine = sorted(l for l in mine if l not in SEA)
only_sealed = sorted(l for l in SEA if l not in mine)
matched_ids = sorted(set(mine) & set(SEA))

# ---------- 表1 footer ----------
footer = {
    "signable": "290_sealed_ids_all_found_in_trades",
    "not_signed": "old_gap_fully_explained_by_fees",
    "counts": {
        "sealed_raw_rows": len(SEA),
        "sealed_unique_lives": len(SEA),
        "mine_closed_since_nov1": len(mine),
        "matched_lives": len(matched_ids),
        "only_mine": len(only_mine),
        "only_sealed": len(only_sealed),
        "prior_work_sample_rows": 299,
        "this_pass_mine_plus_note": "290_matched + 10_only_mine = 300 closed lives in mine window",
    },
    "segments": {},
    "only_mine_rows": [],
    "amount_alignment_A": {},
}

for lab, prefix in (("A", "A_"), ("B", "B_")):
    lives = [l for l, s in SEA.items() if str(s.get("period", "")).startswith(prefix)]
    sealed_net = sum(float(SEA[l]["net_usd"]) for l in lives)
    sealed_pnl = sum(float(SEA[l].get("pnl_usd") or 0) for l in lives)
    sealed_fee = sum(float(SEA[l].get("fee_usd") or 0) for l in lives)
    mine_net = sum(mine[l]["net"] for l in lives if l in mine)
    mine_pnl = sum(mine[l]["pnl"] for l in lives if l in mine)
    mine_fee = sum(mine[l]["fee"] for l in lives if l in mine)
    diffs = [mine[l]["net"] - float(SEA[l]["net_usd"]) for l in lives if l in mine]
    footer["segments"][lab] = {
        "raw_rows": len(lives),
        "unique_lives": len(set(lives)),
        "sealed_pnl_unrounded": sealed_pnl,
        "sealed_fee_unrounded": sealed_fee,
        "sealed_net_unrounded": sealed_net,
        "mine_pnl_unrounded": mine_pnl,
        "mine_fee_unrounded": mine_fee,
        "mine_net_unrounded": mine_net,
        "sum_net_diff_unrounded": sum(diffs) if diffs else None,
        "max_abs_row_diff": max(abs(d) for d in diffs) if diffs else None,
        "sealed_net_round2_sum": sum(round(float(SEA[l]["net_usd"]), 2) for l in lives),
        "mine_net_round2_sum": sum(round(mine[l]["net"], 2) for l in lives if l in mine),
        "identity_ok": all(l in mine for l in lives),
    }

# A 段金额：解释 61.91−7.35 vs 54.83
A = footer["segments"]["A"]
pnl_r2 = round(A["sealed_pnl_unrounded"], 2)
# 用户引用的 7.35：常见来自 round(fee,2) 逐行相加或另一口径
fee_round2_sum = sum(round(float(SEA[l].get("fee_usd") or 0), 2) for l, s in SEA.items() if str(s.get("period", "")).startswith("A_"))
footer["amount_alignment_A"] = {
    "sealed_pnl_unrounded": A["sealed_pnl_unrounded"],
    "sealed_fee_unrounded": A["sealed_fee_unrounded"],
    "sealed_net_unrounded": A["sealed_net_unrounded"],
    "pnl_round2": pnl_r2,
    "fee_round2_rowsum": fee_round2_sum,
    "pnl_round2_minus_fee_round2_rowsum": round(pnl_r2 - fee_round2_sum, 4),
    "gap_vs_sealed_net": round((pnl_r2 - fee_round2_sum) - A["sealed_net_unrounded"], 4),
        "note": (
            "身份：290 个封存 ID 均在 trades 找到，only_sealed=0。"
            "金额未舍入：A 段 sealed 与 mine 的 pnl/fee/net 逐字相等（diff=0），"
            "net=54.83066839 = 61.91476305 − 7.08409466。"
            "若混用 round(pnl)=61.91 与某口径 fee=7.35，得 54.56，距封存净额差 0.27——"
            "这是混合舍入伪差，不是身份缺口，也不足以签「旧差额全由手续费解释」这一历史表述的闭合。"
            "表尾 round2 之和 54.87 相对未舍入 54.83 差约 0.04，属逐行舍入。"
            "多出的一行：先前工作样本 118+181=299；本窗 mine 闭仓 300=290 匹配 +10 only_mine"
            "（10 笔为封存过滤外币种/断线同步零账/封存后新平仓，见 only_mine_rows）。"
        ),
}

for l in only_mine:
    m = mine[l]
    footer["only_mine_rows"].append(
        {
            "life": l,
            "symbol": m["symbol"],
            "net": round(m["net"], 4),
            "opened_at": dt.datetime.fromtimestamp(m["opened_at"]).isoformat(sep=" ", timespec="seconds"),
            "closed_at": dt.datetime.fromtimestamp(m["closed_at"]).isoformat(sep=" ", timespec="seconds"),
            "exit_reason": m["exit_reason"],
            "outcome": m["outcome"],
            "why_not_in_sealed": "closed_after_seal_cutoff_or_outside_sealed_period_filter",
        }
    )

# ---------- 表2 交叉表 ----------
t2 = pd.read_csv(OUT / "table2_versionA_errors.csv")


def attr_category(row) -> str:
    """归因列：与匹配等级正交。"""
    rc = str(row.get("reason_cn") or "")
    bucket = str(row.get("bucket") or "")
    if rc == "已平仓／原因待核对":
        return "book_label_pending"
    if bucket == "a_module_not_modeled":
        return "module_not_modeled"
    if bucket == "b_same_module_mismatch":
        return "same_exit_label_mechanism_unknown"
    if bucket == "ok":
        return "model_matched_ok"
    return "other"


t2["attr"] = t2.apply(attr_category, axis=1)
# 修正：REASON_ONLY 不应再吃 FAIL 三分类。交叉表按 repro×attr
cross = (
    t2.groupby(["repro", "attr"], dropna=False)
    .agg(
        n=("life", "count"),
        net=("actual_net", "sum"),
        win_sum=("actual_net", lambda s: float(s[s > 0].sum())),
        loss_sum=("actual_net", lambda s: float(s[s < 0].sum())),
        A_net=("A_net", "sum"),
    )
    .reset_index()
)

# 透视
pivot_n = t2.pivot_table(index="repro", columns="attr", values="life", aggfunc="count", fill_value=0)
pivot_net = t2.pivot_table(index="repro", columns="attr", values="actual_net", aggfunc="sum", fill_value=0.0)

# 按唯一生命周期：核对 FAIL 三分类旧 bug
old_bucket_on_nonfull = t2[t2["repro"] != "FULL"]["bucket"].value_counts().to_dict()
bucket_on_fail_only = t2[t2["repro"] == "FAIL"]["bucket"].value_counts().to_dict()

# 原因可判 / 账面待核：与匹配等级分列
reason_known = t2["reason_cn"] != "已平仓／原因待核对"
layer = {
    "reason_decidable_rows": int(reason_known.sum()),
    "book_pending_rows": int((~reason_known).sum()),
    "note": "原因可判 vs 账面待核是标签层；FULL/REASON_ONLY/FAIL 是模型匹配层；二者非互斥替代。",
}

# 匹配等级合计
repro_stats = []
for repro, g in t2.groupby("repro"):
    wins = g.loc[g["actual_net"] > 0, "actual_net"]
    losses = g.loc[g["actual_net"] < 0, "actual_net"]
    repro_stats.append(
        {
            "repro": repro,
            "n": int(len(g)),
            "win_sum": float(wins.sum()),
            "loss_sum": float(losses.sum()),
            "net": float(g["actual_net"].sum()),
            "A_net": float(g["A_net"].sum()),
            "A_minus_actual": float(g["A_net"].sum() - g["actual_net"].sum()),
        }
    )

matched58 = t2[t2["repro"].isin(["FULL", "REASON_ONLY"])]
matched_note = {
    "n": int(len(matched58)),
    "actual_net": float(matched58["actual_net"].sum()),
    "A_net": float(matched58["A_net"].sum()),
    "gap": float(matched58["actual_net"].sum() - matched58["A_net"].sum()),
    "verdict": "version_A_not_reliable_trail_baseline",
}

# 归因组（按 attr，不按旧 bucket 混 REASON_ONLY）
attr_stats = []
for attr, g in t2.groupby("attr"):
    wins = g.loc[g["actual_net"] > 0, "actual_net"]
    losses = g.loc[g["actual_net"] < 0, "actual_net"]
    attr_stats.append(
        {
            "attr": attr,
            "n": int(len(g)),
            "win_sum": float(wins.sum()),
            "loss_sum": float(losses.sum()),
            "net": float(g["actual_net"].sum()),
            "language": (
                "同模块"
                if attr == "model_matched_ok"
                else "同类退出标签、机制未知"
                if attr == "same_exit_label_mechanism_unknown"
                else "账面原因待核对"
                if attr == "book_label_pending"
                else "模型未覆盖模块"
            ),
        }
    )

# 系统平仓细分
sys_flat = t2[t2["reason_cn"] == "系统平仓"]
sys_stats = {
    "n": int(len(sys_flat)),
    "win_sum": float(sys_flat.loc[sys_flat["actual_net"] > 0, "actual_net"].sum()),
    "loss_sum": float(sys_flat.loc[sys_flat["actual_net"] < 0, "actual_net"].sum()),
    "net": float(sys_flat["actual_net"].sum()),
    "repro": dict(collections.Counter(sys_flat["repro"])),
    "note": "「系统平仓」=同类退出标签；不能签同模块触发。",
}

# 时间偏差
td = t2["t_diff_h"].dropna()
time_bias = {
    "median_h": float(td.median()) if len(td) else None,
    "p90_h": float(td.quantile(0.9)) if len(td) else None,
    "late_5_1h_count": int((td >= 5.1).sum()) if len(td) else 0,
    "note": "晚 5.1h 可作为时序偏差报告；10s 标记价追踪/守卫提前退出仍待验。",
}

table2_closeout = {
    "repro_counts": dict(collections.Counter(t2["repro"])),
    "repro_closure_check": "13 FULL + 45 REASON_ONLY + 232 FAIL = 290",
    "old_bug": {
        "description": "非 FULL 行仍填 FAIL 三分类 bucket，导致 0+73+204=277 = FAIL232+REASON_ONLY45",
        "bucket_on_non_FULL": old_bucket_on_nonfull,
        "bucket_on_FAIL_only": bucket_on_fail_only,
        "FAIL_bucket_sum": int(sum(bucket_on_fail_only.values())),
    },
    "layers": layer,
    "cross_n": pivot_n.to_dict(),
    "cross_net": {k: {kk: round(float(vv), 4) for kk, vv in v.items()} for k, v in pivot_net.to_dict().items()},
    "cross_long": cross.to_dict(orient="records"),
    "repro_stats": repro_stats,
    "attr_stats": attr_stats,
    "sys_flat_stats": sys_stats,
    "matched58_version_A": matched_note,
    "time_bias": time_bias,
    "signatures": {
        "signed": [
            "290 sealed IDs found in trades",
            "version A reproduction FAILED as trail-distance baseline",
            "trail params unchanged; do not restart trail×2",
        ],
        "not_signed": [
            "sample issues all closed",
            "exit gap fully attributed",
            "old A-segment gap fully explained by fees",
            "book_pending −2.92U means losses are not there",
            "系统平仓 == same module",
        ],
    },
}

# save
cross.to_csv(OUT / "table2_repro_attr_crosstab.csv", index=False, encoding="utf-8-sig")
pivot_n.to_csv(OUT / "table2_cross_n.csv", encoding="utf-8-sig")
(OUT / "closeout_table1.json").write_text(json.dumps(footer, ensure_ascii=False, indent=2), encoding="utf-8")
(OUT / "closeout_table2.json").write_text(json.dumps(table2_closeout, ensure_ascii=False, indent=2), encoding="utf-8")

print("=== TABLE1 ===")
print(json.dumps(footer["counts"], ensure_ascii=False, indent=2))
print(json.dumps(footer["segments"], ensure_ascii=False, indent=2))
print(json.dumps(footer["amount_alignment_A"], ensure_ascii=False, indent=2))
print("only_mine", len(footer["only_mine_rows"]))
for r in footer["only_mine_rows"]:
    print(" ", r["life"][:22], r["symbol"], r["net"], r["closed_at"], r["exit_reason"])

print("\n=== TABLE2 CROSS n ===")
print(pivot_n)
print("\n=== TABLE2 CROSS net ===")
print(pivot_net.round(2))
print("\nrepro_stats", json.dumps(repro_stats, ensure_ascii=False, indent=2))
print("attr_stats", json.dumps(attr_stats, ensure_ascii=False, indent=2))
print("matched58", matched_note)
print("old_bug FAIL-only buckets", bucket_on_fail_only, "sum", sum(bucket_on_fail_only.values()))
print("saved closeout_table1.json / closeout_table2.json / table2_repro_attr_crosstab.csv")
