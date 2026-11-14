"""配对指标。样本不足或不是已实现净额时，差额保持 null，不用 0 冒充持平。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from shadow_exit_overlay.config import Config
from shadow_exit_overlay.pricing import apply_adverse_slippage, price_pnl

SHANGHAI = timezone(timedelta(hours=8))
GROUPS = (
    "system_open_system_close",
    "system_open_manual_close",
    "external_unknown",
)
ROLES = ("synthetic_example", "exploratory_replay", "forward", "mixed")

GLOSSARY_ZH = {
    "funding_not_provided": "没有逐笔资金费，净值不补 0",
    "fee_missing": "费用缺失，不能称为已实现净利润",
    "shadow_exec_unpriced": "决策后的下一根开盘不存在或间隔过大，不编造成交价",
    "same_bar_unorderable": "同一根里不利止损和有利价都碰到，且开盘不能决定先后，已排除主指标",
    "same_bar_open_fill_suspected": "疑似用了决策当根的开盘价，已排除主指标",
    "gap_stop_unverified": "持仓期间有数据缺口，硬止损是否先触发无法确认",
    "hard_stop_missing": "没有入场时的硬止损价，影子路径不能证明没有放宽止损",
    "tape_late_bar": "迟到的行情没有回写，这段对照不可用",
    "not_realized_exit": "影子成交不是真实成交",
    "bar_duration_not_v1": "K 线间隔不是冻结的 3 分钟，v1 阈值不适用",
}


def summarize(rows: list[dict[str, Any]], equity: list[dict[str, Any]], config: Config, meta: dict[str, Any]) -> dict[str, Any]:
    roles = {role: _blank() for role in ("synthetic_example", "exploratory_replay", "forward")}
    groups = {name: _group_blank() for name in GROUPS}
    open_n = 0
    exclusion: dict[str, int] = {}
    for row in rows:
        if row.get("status") == "open" or row.get("group") == "open":
            open_n += 1
        group = row.get("group")
        if group in groups:
            _accumulate_group(groups[group], row)
        for reason in row.get("eligibility_blockers") or []:
            exclusion[reason] = exclusion.get(reason, 0) + 1
        role = row.get("sample_role")
        if role not in roles:
            continue
        if _price_eligible(row):
            _accumulate(roles[role], row, config)
    scenario = _scenario(rows, config)
    stress = _stress(rows, config)
    dd = _drawdowns(equity)
    comparable = bool(equity) and all(_price_eligible(row) or row.get("group") == "open" for row in rows) and any(
        _price_eligible(row) for row in rows
    )
    dd["comparable"] = comparable
    dd["note_zh"] = "权益在同一时间轴上重算。影子提前离场后敞口降为现金，同敞口回撤只统计两边敞口仍一致的时点。"
    days = _days(rows)
    run_role = _run_role(rows, meta)
    return {
        "schema": "shadow_exit_daily_summary_v1",
        "version": config.version,
        "config_hash": config.config_hash,
        "config_source": config.doc.get("source"),
        "hypothesis_status": config.doc.get("hypothesis_status"),
        "commissioned_at": config.commissioned_at,
        "rules_frozen_at": config.rules_frozen_at,
        "collection_started_at": meta.get("collection_started_at"),
        "code_sha": meta.get("code_sha"),
        "forward_effective": run_role == "forward" and bool(meta.get("collection_started_at")) and bool(meta.get("code_sha")),
        "sample_role": run_role,
        "validated_edge_claim": None,
        "improvement_pct": None,
        "claim_reason_zh": (
            "v1 参数是冻结的实验假设，不是有效性证据。"
            "描述性差额只有在规则冻结且采集开始之后的样本上才算 forward；"
            "本版本不把任何差额自动说成收益提升。"
        ),
        "annualized": False,
        "return_denominator": "entry_notional_usd",
        "input_sha256": meta.get("input_sha256"),
        "input_not_sorted": bool(meta.get("input_not_sorted")),
        "watermark_ts_ms": meta.get("watermark_ts_ms"),
        "coverage": _coverage(meta, rows),
        "exclusion_reason_counts": exclusion,
        "reason_glossary_zh": GLOSSARY_ZH,
        "open_positions": open_n,
        "groups": groups,
        "paired_by_sample_role": roles,
        "headline_paired_net_diff_usd": None,
        "scenario_not_realized": scenario,
        "stress_slippage_not_realized": stress,
        "max_dd": dd,
        "days_shanghai": days,
        "equity_basis_zh": "同一时间戳上的价格盈亏，加上已归属的资金费；费用只在已经知道时计入。不是年化收益率。",
    }


def max_drawdown(values: list[float]) -> float | None:
    if not values:
        return None
    peak = values[0]
    worst = 0.0
    for value in values:
        peak = max(peak, value)
        worst = max(worst, peak - value)
    return worst


def _price_eligible(row: dict[str, Any]) -> bool:
    if row.get("eligibility_blockers"):
        return False
    if row.get("paired_price_diff_usd") is None:
        return False
    if row.get("status") != "closed":
        return False
    return True


def _net_eligible(row: dict[str, Any]) -> bool:
    if not _price_eligible(row):
        return False
    if row.get("funding_status") not in {"provided", "assumed_none"}:
        return False
    if "fee_missing" in (row.get("flags") or []):
        return False
    return row.get("paired_counterfactual_net_diff_usd") is not None


def _realized_eligible(row: dict[str, Any]) -> bool:
    exit_ = row.get("shadow_exit") or {}
    return (
        _net_eligible(row)
        and row.get("funding_status") == "provided"
        and exit_.get("exec_kind") == "baseline_fill"
        and exit_.get("fee_is_actual_fill") is True
        and row.get("paired_realized_net_diff_usd") is not None
    )


def _blank() -> dict[str, Any]:
    return {
        "n_price_eligible": 0,
        "paired_price_diff_usd": None,
        "paired_price_diff_on_entry_notional": None,
        "entry_notional_usd": None,
        "n_counterfactual_net": 0,
        "paired_counterfactual_net_diff_usd": None,
        "counterfactual_realized_profit": False,
        "n_realized_net": 0,
        "paired_realized_net_diff_usd": None,
        "realized_profit": False,
        "n_funding_assumed_net": 0,
        "paired_net_funding_assumed_diff_usd": None,
        "funding_assumed": False,
        "improved_price_count": 0,
        "worsened_price_count": 0,
        "tie_price_count": 0,
        "post_shadow_favorable_runup_usd": None,
        "truncated_winner_count": 0,
        "annualized": False,
        "return_denominator": "entry_notional_usd",
    }


def _group_blank() -> dict[str, Any]:
    return {
        "n": 0,
        "n_baseline_losses": 0,
        "n_price_eligible": 0,
        "paired_price_diff_usd": None,
        "kept_despite_loss_or_manual": True,
    }


def _accumulate_group(bucket: dict[str, Any], row: dict[str, Any]) -> None:
    bucket["n"] += 1
    pnl = row.get("pnl_price_baseline")
    if pnl is not None and pnl < 0:
        bucket["n_baseline_losses"] += 1
    if _price_eligible(row):
        bucket["n_price_eligible"] += 1
        diff = float(row["paired_price_diff_usd"])
        bucket["paired_price_diff_usd"] = diff if bucket["paired_price_diff_usd"] is None else bucket["paired_price_diff_usd"] + diff


def _accumulate(bucket: dict[str, Any], row: dict[str, Any], config: Config) -> None:
    diff = float(row["paired_price_diff_usd"])
    notional = float(row["entry_notional_usd"] or 0.0)
    bucket["n_price_eligible"] += 1
    bucket["paired_price_diff_usd"] = diff if bucket["paired_price_diff_usd"] is None else bucket["paired_price_diff_usd"] + diff
    bucket["entry_notional_usd"] = notional if bucket["entry_notional_usd"] is None else bucket["entry_notional_usd"] + notional
    if diff > 1e-9:
        bucket["improved_price_count"] += 1
    elif diff < -1e-9:
        bucket["worsened_price_count"] += 1
    else:
        bucket["tie_price_count"] += 1
    runup = row.get("post_shadow_favorable_runup_usd")
    if runup is not None:
        bucket["post_shadow_favorable_runup_usd"] = (
            float(runup)
            if bucket["post_shadow_favorable_runup_usd"] is None
            else bucket["post_shadow_favorable_runup_usd"] + float(runup)
        )
        if float(runup) > 0 and (row.get("shadow_exit") or {}).get("rules"):
            bucket["truncated_winner_count"] += 1
    if _net_eligible(row):
        net = float(row["paired_counterfactual_net_diff_usd"])
        if row.get("funding_status") == "assumed_none":
            bucket["n_funding_assumed_net"] += 1
            bucket["funding_assumed"] = True
            prev = bucket["paired_net_funding_assumed_diff_usd"]
            bucket["paired_net_funding_assumed_diff_usd"] = net if prev is None else prev + net
        else:
            bucket["n_counterfactual_net"] += 1
            prev = bucket["paired_counterfactual_net_diff_usd"]
            bucket["paired_counterfactual_net_diff_usd"] = net if prev is None else prev + net
            bucket["counterfactual_realized_profit"] = False
    if _realized_eligible(row):
        realized = float(row["paired_realized_net_diff_usd"])
        bucket["n_realized_net"] += 1
        prev = bucket["paired_realized_net_diff_usd"]
        bucket["paired_realized_net_diff_usd"] = realized if prev is None else prev + realized
        bucket["realized_profit"] = True
    if bucket["entry_notional_usd"]:
        bucket["paired_price_diff_on_entry_notional"] = bucket["paired_price_diff_usd"] / bucket["entry_notional_usd"]


def _scenario(rows: list[dict[str, Any]], config: Config) -> dict[str, Any]:
    bps = float(config.param("scenario_fee_bps_per_side"))
    total = None
    n = 0
    notional = 0.0
    for row in rows:
        if not _price_eligible(row):
            continue
        exit_b = (row.get("baseline_exit") or {}).get("price")
        exit_s = (row.get("shadow_exit") or {}).get("price")
        if exit_b is None or exit_s is None:
            continue
        qty = float(row["entry"]["qty"])
        entry = float(row["entry"]["price"])
        gross_b = price_pnl(row["side"], entry, float(exit_b), qty)
        gross_s = price_pnl(row["side"], entry, float(exit_s), qty)
        fee_b = (entry + float(exit_b)) * qty * bps / 10_000.0
        fee_s = (entry + float(exit_s)) * qty * bps / 10_000.0
        diff = (gross_s - fee_s) - (gross_b - fee_b)
        total = diff if total is None else total + diff
        notional += entry * qty
        n += 1
    return {
        "scenario_fee_bps_per_side": bps,
        "n": n,
        "paired_diff_usd": total,
        "paired_diff_on_entry_notional": None if not n or notional == 0 else total / notional,
        "includes_funding": False,
        "includes_stress_slippage": False,
        "realized_profit": False,
        "annualized": False,
        "note_zh": "两边都改用冻结的单边费率情景，用来看费用假设，不是已实现净利润，也不包含未提供的资金费。",
    }


def _stress(rows: list[dict[str, Any]], config: Config) -> dict[str, Any]:
    bps = float(config.param("stress_extra_slippage_bps"))
    total = None
    n = 0
    for row in rows:
        if not _price_eligible(row):
            continue
        exit_ = row.get("shadow_exit") or {}
        base_px = (row.get("baseline_exit") or {}).get("price")
        raw = exit_.get("raw_price")
        if base_px is None or raw is None:
            continue
        qty = float(row["entry"]["qty"])
        entry = float(row["entry"]["price"])
        if exit_.get("exec_kind") == "baseline_fill":
            stressed = float(raw)
        else:
            stressed = apply_adverse_slippage(row["side"], float(raw), bps)
        diff = price_pnl(row["side"], entry, stressed, qty) - price_pnl(row["side"], entry, float(base_px), qty)
        total = diff if total is None else total + diff
        n += 1
    return {
        "stress_extra_slippage_bps": bps,
        "applied_to": "simulated_shadow_exit_only",
        "n": n,
        "paired_price_diff_usd": total,
        "realized_profit": False,
        "annualized": False,
        "note_zh": "主路径额外滑点是 0。这里的 5 bps 是不利方向情景，不是实测滑点，也不是已实现净利润。",
    }


def _drawdowns(equity: list[dict[str, Any]]) -> dict[str, Any]:
    if not equity:
        return {
            "basis": "shared_timestamp_price_pnl",
            "annualized": False,
            "comparable": False,
            "baseline_usd": None,
            "shadow_usd": None,
            "same_exposure_baseline_usd": None,
            "same_exposure_shadow_usd": None,
            "n_points": 0,
            "n_same_exposure_points": 0,
        }
    base = [float(point["baseline_equity_usd"]) for point in equity]
    shadow = [float(point["shadow_equity_usd"]) for point in equity]
    same_b: list[float] = []
    same_s: list[float] = []
    for point in equity:
        b_exp = float(point["baseline_exposure_usd"])
        s_exp = float(point["shadow_exposure_usd"])
        denom = max(abs(b_exp), abs(s_exp), 1e-9)
        if abs(b_exp) < 1e-9 and abs(s_exp) < 1e-9 or abs(b_exp - s_exp) / denom <= 0.01:
            same_b.append(float(point["baseline_equity_usd"]))
            same_s.append(float(point["shadow_equity_usd"]))
    return {
        "basis": "shared_timestamp_price_pnl",
        "annualized": False,
        "comparable": False,
        "baseline_usd": max_drawdown(base),
        "shadow_usd": max_drawdown(shadow),
        "same_exposure_baseline_usd": max_drawdown(same_b),
        "same_exposure_shadow_usd": max_drawdown(same_s),
        "n_points": len(equity),
        "n_same_exposure_points": len(same_b),
    }


def _days(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for row in rows:
        ts = None
        if row.get("baseline_exit"):
            ts = row["baseline_exit"].get("ts_ms")
        if ts is None:
            ts = (row.get("entry") or {}).get("ts_ms")
        if ts is None:
            continue
        day = datetime.fromtimestamp(int(ts) / 1000, SHANGHAI).date().isoformat()
        bucket = buckets.setdefault(
            day,
            {
                "date_shanghai": day,
                "timezone": "Asia/Shanghai",
                "n": 0,
                "n_open": 0,
                "n_price_eligible": 0,
                "paired_price_diff_usd": None,
                "by_group": {name: 0 for name in GROUPS},
            },
        )
        bucket["n"] += 1
        if row.get("status") == "open":
            bucket["n_open"] += 1
        if row.get("group") in bucket["by_group"]:
            bucket["by_group"][row["group"]] += 1
        if _price_eligible(row):
            bucket["n_price_eligible"] += 1
            diff = float(row["paired_price_diff_usd"])
            bucket["paired_price_diff_usd"] = diff if bucket["paired_price_diff_usd"] is None else bucket["paired_price_diff_usd"] + diff
    return [buckets[key] for key in sorted(buckets)]


def _run_role(rows: list[dict[str, Any]], meta: dict[str, Any]) -> str:
    if meta.get("any_synthetic") or any(row.get("sample_role") == "synthetic_example" for row in rows):
        return "synthetic_example"
    roles = {row.get("sample_role") for row in rows}
    roles.discard(None)
    if not roles:
        return "empty"
    if roles == {"forward"}:
        return "forward"
    if roles == {"exploratory_replay"}:
        return "exploratory_replay"
    return "mixed"


def _coverage(meta: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    coverage = dict(meta.get("coverage") or {})
    coverage["positions"] = len(rows)
    coverage["funding_events_seen"] = bool(meta.get("seen_funding"))
    coverage["funding_coverage"] = "provided" if meta.get("seen_funding") else (
        "assumed_none" if meta.get("funding_mode") == "none_expected" else "not_provided"
    )
    coverage["bar_quality_field"] = "provided" if meta.get("bar_quality_seen") else "not_provided"
    coverage["stale_unverifiable_without_quality_field"] = not bool(meta.get("bar_quality_seen"))
    coverage["fee_missing_positions"] = sum(1 for row in rows if "fee_missing" in (row.get("flags") or []))
    coverage["baseline_pnl_unknown"] = sum(1 for row in rows if row.get("pnl_price_baseline") is None and row.get("status") != "open")
    return coverage
