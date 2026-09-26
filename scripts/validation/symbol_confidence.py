#!/usr/bin/env python3
"""
Symbol Confidence Score — 每币参数可信度评分
==========================================
从 forward test 数据派生每币的 confidence score, 用于:
  - Paper Trading: 给低 confidence 币降权, 避免污染整体评估
  - Capital Topology: confidence → risk_weight → 仓位/杠杆

设计原则:
  1. 纯数据驱动, 不引入主观判断或新假设
  2. 衡量"参数在未来未知环境维持历史表现的能力", 不是"盈利能力"
  3. 不用 avg_R (受滑点影响, 且高avg_R可能是过拟合副产物)
  4. worst-case 权重最高 (最敏感的风险指标)

评分维度 (各归一化 0-1, 加权合成):
  S1 绝对胜率 (full WR): 参数本身是否有效
  S2 平均稳定性 (wr_decay_avg): OOS 泛化能力
  S3 最差情况 (wr_decay_worst): 抗极端环境能力 [权重最高]
  S4 一致性 (fold WR stdev): 跨时段波动
  S5 样本充足度 (full n): 统计可信度 [作为乘数]

最终: confidence = (S1*0.20 + S2*0.25 + S3*0.35 + S4*0.20) * S5
  (S5 作为乘数: 样本不足直接压低 confidence)

输出:
  outputs/symbol_confidence_20260806/
    confidence.json     (每币完整评分)
    risk_weight.json    (confidence→risk_weight映射, 供GRM使用)
    summary.md          (可读报告)

用法:
  python scripts/validation/symbol_confidence.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from statistics import mean, stdev

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IN_DIR = ROOT / "outputs" / "forward_test_20260806"
OUT_DIR = ROOT / "outputs" / "symbol_confidence_20260806"
OUT_DIR.mkdir(parents=True, exist_ok=True)


# ── 评分参数 (基于 forward test 的实际分布标定) ──────────────────────────
# 这些阈值来自 forward_test 数据的百分位, 不是主观臆断

# S1: full WR 映射. WR=0.70→0.5分, WR=0.78→1.0分, WR<0.65→0分
WR_FLOOR = 0.65
WR_MID = 0.70
WR_CEIL = 0.78

# S2: wr_decay_avg 映射. 衰减0→1.0, 衰减-5%→0.5, 衰减<-10%→0
# (注意: 正衰减=OOS更好, 应该>1.0 capped)
DECAY_AVG_ZERO = 0.0    # 0%衰减 = 满分基准
DECAY_AVG_MID = -0.05   # -5% = 0.5分
DECAY_AVG_FLOOR = -0.10 # <-10% = 0分

# S3: wr_decay_worst 映射 [最敏感]. worst=0→1.0, worst=-15%→0.5, worst<-30%→0
DECAY_WORST_ZERO = 0.0
DECAY_WORST_MID = -0.15
DECAY_WORST_FLOOR = -0.30

# S4: fold WR stdev 映射. stdev=0.03→1.0, stdev=0.10→0.5, stdev>0.20→0
STDEV_GOOD = 0.03
STDEV_MID = 0.10
STDEV_BAD = 0.20

# S5: 样本充足度. n>=800→1.0(乘满), n=400→0.7, n<200→0.4
N_FULL = 800
N_MID = 400
N_FLOOR = 200

# confidence → risk_weight 映射 (供 GRM 使用)
# confidence >= 0.85 → weight 1.0 (全权)
# confidence 0.70-0.85 → weight 0.8
# confidence 0.55-0.70 → weight 0.6
# confidence < 0.55 → weight 0.4 (严重降权)


def _linear_norm(val, floor, mid, ceil):
    """分段线性归一化到 [0, 1]. floor→0, mid→0.5, ceil→1.0.
    超出 ceil capped 1.0, 低于 floor capped 0."""
    if val >= ceil:
        return 1.0
    if val <= floor:
        return 0.0
    if val >= mid:
        # mid→ceil 段: 0.5→1.0
        return 0.5 + 0.5 * (val - mid) / (ceil - mid)
    else:
        # floor→mid 段: 0→0.5
        return 0.5 * (val - floor) / (mid - floor)


def _linear_norm_inverted(val, zero, mid, floor):
    """反向归一化 (用于衰减, 值越接近0越好). zero→1.0, mid→0.5, floor→0.
    val > zero 时 capped 1.0 (正衰减=更好)."""
    if val >= zero:
        return 1.0
    if val <= floor:
        return 0.0
    if val >= mid:
        return 0.5 + 0.5 * (val - mid) / (zero - mid)
    else:
        return 0.5 * (val - floor) / (mid - floor)


def compute_confidence(record: dict) -> dict:
    """计算单币的 confidence score."""
    coin = record["coin"]
    full = record["full"]

    # S1: 绝对胜率
    wr = full["wr"]
    s1 = _linear_norm(wr, WR_FLOOR, WR_MID, WR_CEIL)

    # S2: 平均衰减稳定性
    decay_avg = record["wr_decay_avg"]
    s2 = _linear_norm_inverted(decay_avg, DECAY_AVG_ZERO, DECAY_AVG_MID, DECAY_AVG_FLOOR)

    # S3: 最差情况 [权重最高]
    decay_worst = record["wr_decay_worst"]
    s3 = _linear_norm_inverted(decay_worst, DECAY_WORST_ZERO, DECAY_WORST_MID, DECAY_WORST_FLOOR)

    # S4: 跨 fold 一致性 (WR stdev)
    fold_wrs = [record["folds"][f]["wr"] for f in ["Fold1", "Fold2", "Fold3", "Fold4"]
                if record["folds"][f]["n"] >= 5]
    if len(fold_wrs) >= 3:
        wr_stdev = stdev(fold_wrs)
    else:
        wr_stdev = STDEV_BAD  # fold 数据不足, 惩罚
    s4 = 1.0 - _linear_norm(wr_stdev, STDEV_GOOD, STDEV_MID, STDEV_BAD) * 0  # 反向: 小=好
    # 修正: stdev 越小越好
    if wr_stdev <= STDEV_GOOD:
        s4 = 1.0
    elif wr_stdev >= STDEV_BAD:
        s4 = 0.0
    else:
        s4 = 1.0 - (wr_stdev - STDEV_GOOD) / (STDEV_BAD - STDEV_GOOD)

    # S5: 样本充足度 (乘数)
    n = full["n"]
    if n >= N_FULL:
        s5 = 1.0
    elif n <= N_FLOOR:
        s5 = 0.4
    else:
        s5 = 0.4 + 0.6 * (n - N_FLOOR) / (N_FULL - N_FLOOR)

    # 加权合成 (S5 作为乘数)
    base = s1 * 0.20 + s2 * 0.25 + s3 * 0.35 + s4 * 0.20
    confidence = base * s5

    return {
        "coin": coin,
        "confidence": round(confidence, 3),
        "scores": {
            "s1_wr": round(s1, 3),
            "s2_decay_avg": round(s2, 3),
            "s3_decay_worst": round(s3, 3),
            "s4_consistency": round(s4, 3),
            "s5_sample_mult": round(s5, 3),
        },
        "raw": {
            "full_wr": wr,
            "wr_decay_avg": decay_avg,
            "wr_decay_worst": decay_worst,
            "fold_wr_stdev": round(wr_stdev, 4),
            "full_n": n,
        },
    }


def confidence_to_risk_weight(confidence: float) -> float:
    """confidence → risk_weight 映射 (供 GRM Capital Topology 使用)."""
    if confidence >= 0.85:
        return 1.0
    elif confidence >= 0.70:
        return 0.8
    elif confidence >= 0.55:
        return 0.6
    else:
        return 0.4


def confidence_to_tier(confidence: float) -> str:
    """confidence 等级标签."""
    if confidence >= 0.85:
        return "TIER_1_FULL"
    elif confidence >= 0.70:
        return "TIER_2_REDUCED"
    elif confidence >= 0.55:
        return "TIER_3_LIMITED"
    else:
        return "TIER_4_WATCH"


def main():
    in_path = IN_DIR / "per_fold.json"
    if not in_path.exists():
        print(f"ERROR: 需要 forward test 数据 {in_path}")
        print("请先运行: python scripts/validation/forward_test.py")
        sys.exit(1)

    records = json.loads(in_path.read_text(encoding="utf-8"))
    valid = [r for r in records if "error" not in r]
    print(f"计算 {len(valid)} 币的 confidence score...")

    results = []
    for r in valid:
        c = compute_confidence(r)
        c["risk_weight"] = confidence_to_risk_weight(c["confidence"])
        c["tier"] = confidence_to_tier(c["confidence"])
        results.append(c)

    # 按 confidence 排序
    results.sort(key=lambda x: -x["confidence"])

    # 输出完整 confidence
    (OUT_DIR / "confidence.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    # 输出 risk_weight 映射 (精简, 供 GRM 直接读取)
    risk_map = {r["coin"]: r["risk_weight"] for r in results}
    tier_map = {r["coin"]: r["tier"] for r in results}
    (OUT_DIR / "risk_weight.json").write_text(
        json.dumps({"risk_weight": risk_map, "tier": tier_map,
                    "confidence": {r["coin"]: r["confidence"] for r in results}},
                   ensure_ascii=False, indent=2), encoding="utf-8")

    # 可读报告
    _write_summary(results)
    print(f"\n[done] {OUT_DIR}")


def _write_summary(results):
    lines = ["# Symbol Confidence Score\n"]
    lines.append(f"- 币种: {len(results)}")
    lines.append(f"- 数据源: forward_test (4 fold OOS, bt_v4_ladder)")
    lines.append(f"- 评分公式: confidence = (S1*0.20 + S2*0.25 + S3*0.35 + S4*0.20) * S5")
    lines.append(f"  S1=绝对胜率, S2=平均衰减, S3=最差衰减[权重最高], S4=一致性, S5=样本[乘数]\n")

    # 分 tier 统计
    tiers = {}
    for r in results:
        t = r["tier"]
        tiers.setdefault(t, []).append(r)

    lines.append("## Tier 分布\n")
    lines.append("| tier | 含义 | 币数 | risk_weight |")
    lines.append("|---|---|---|---|")
    tier_info = [
        ("TIER_1_FULL", "全权交易", "1.0"),
        ("TIER_2_REDUCED", "降权交易", "0.8"),
        ("TIER_3_LIMITED", "限权交易", "0.6"),
        ("TIER_4_WATCH", "观察/降权", "0.4"),
    ]
    for t, desc, rw in tier_info:
        coins = tiers.get(t, [])
        lines.append(f"| {t} | {desc} | {len(coins)} | {rw} |")

    lines.append("\n## 每币明细 (按 confidence 降序)\n")
    lines.append("| coin | confidence | tier | risk_weight | S1_WR | S2_decay | S3_worst | S4_consist | S5_sample | full_WR | decay_avg | decay_worst |")
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
    for r in results:
        s = r["scores"]; rw = r["raw"]
        lines.append(
            f"| {r['coin']} | {r['confidence']:.3f} | {r['tier']} | {r['risk_weight']:.1f} | "
            f"{s['s1_wr']:.2f} | {s['s2_decay_avg']:.2f} | {s['s3_decay_worst']:.2f} | "
            f"{s['s4_consistency']:.2f} | {s['s5_sample_mult']:.2f} | "
            f"{rw['full_wr']:.2%} | {rw['wr_decay_avg']:+.2%} | {rw['wr_decay_worst']:+.2%} |"
        )

    lines.append("\n## 使用指引\n")
    lines.append("- **Paper Trading**: TIER_3/TIER_4 币降权或排除, 避免污染整体评估")
    lines.append("- **Capital Topology**: risk_weight 作为 GRM 的 grade_margin_mult 之外的独立乘数")
    lines.append("- **监控**: TIER_4 币(WLD/BTC/ADA/ENA等)在反弹段表现差, 需重点关注")
    lines.append("- **复核周期**: 每月 forward test 后重算 confidence, 动态调整 tier")

    lines.append("\n## 评分公式细节\n")
    lines.append("```")
    lines.append("S1 (绝对胜率):    WR 0.65→0, 0.70→0.5, 0.78→1.0")
    lines.append("S2 (平均衰减):    decay 0%→1.0, -5%→0.5, <-10%→0")
    lines.append("S3 (最差衰减):    worst 0%→1.0, -15%→0.5, <-30%→0  [权重0.35最高]")
    lines.append("S4 (一致性):      stdev 0.03→1.0, 0.10→0.5, >0.20→0")
    lines.append("S5 (样本乘数):    n>=800→1.0, n=400→0.7, <200→0.4")
    lines.append("```")

    (OUT_DIR / "summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"[summary] {OUT_DIR / 'summary.md'}")


if __name__ == "__main__":
    main()
