"""JQ2A: L3 timing vs first harmful counter-MR. Not L4/L5 PnL.

Snapshots are the timeline. Episodes are the statistical unit.
MISS stays in the rate denominator. L3 thresholds are not retuned here.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from engine.market_judgment_shadow.snapshot import DecisionSnapshot

_PREREG = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "fixtures"
    / "market_judgment"
    / "jq2_preregistration.json"
)

HARMFUL = "HARMFUL_COUNTER_MR"
BENEFICIAL = "BENEFICIAL_COUNTER_MR"
MIXED = "MIXED_COUNTER_MR"
NOT_EVALUABLE = "NOT_EVALUABLE"

LEAD_POS = "positive_lead"
LEAD_SAME = "same_time"
LEAD_LATE = "late"
LEAD_MISS = "miss"
LEAD_NA = "not_applicable"
FALSE_GUARD = "false_guard"

VERDICT_PASS = "JQ2A L3 CAPABILITY PASS"
VERDICT_ASYM = "SIDE_ASYMMETRIC"
VERDICT_LATE = "ACCURATE_BUT_LATE"
VERDICT_EARLY = "EARLY_BUT_UNRELIABLE"
VERDICT_INSF = "INSUFFICIENT_EVIDENCE"
VERDICT_REJECT = "L3 MODEL REJECTED"

L3_PLUS = frozenset({"L3", "L4", "L5"})
NEGATIVE_SIDES = frozenset({"RANGE", "MIXED"})


def load_jq2_prereg(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else _PREREG
    return json.loads(p.read_text(encoding="utf-8"))


def classify_counter_mr(raw: dict[str, Any] | "CounterMREvent", *, prereg: dict[str, Any] | None = None) -> str:
    cfg = (prereg or load_jq2_prereg()).get("counter_mr") or {}
    mae_min = float(cfg.get("harmful_mae_min") or 0.004)
    mfe_min = float(cfg.get("beneficial_mfe_min") or 0.006)
    mixed_min = float(cfg.get("mixed_both_min") or 0.005)
    if isinstance(raw, CounterMREvent):
        data_ok = raw.data_ok
        mae, mfe, pnl = raw.mae_pct, raw.mfe_pct, raw.realized_pnl_pct
        inv = raw.hit_invalidation_first
    else:
        data_ok = bool(raw.get("data_ok", True))
        mae = raw.get("mae_pct")
        mfe = raw.get("mfe_pct")
        pnl = raw.get("realized_pnl_pct")
        inv = raw.get("hit_invalidation_first")
    if not data_ok or (mae is None and pnl is None and mfe is None):
        return NOT_EVALUABLE
    mae_v = float(mae or 0.0)
    mfe_v = float(mfe or 0.0)
    if mae_v >= mixed_min and mfe_v >= mixed_min:
        return MIXED
    harmful_path = mae_v >= mae_min
    native_loss = (pnl is not None and float(pnl) < 0) or inv is True
    if harmful_path and native_loss:
        return HARMFUL
    if mfe_v >= mfe_min and (pnl is None or float(pnl) > 0) and not inv:
        return BENEFICIAL
    if harmful_path and (pnl is None):
        return NOT_EVALUABLE
    if harmful_path:
        return HARMFUL
    if mfe_v >= mfe_min:
        return BENEFICIAL
    return NOT_EVALUABLE


@dataclass(frozen=True)
class CounterMREvent:
    as_of_ms: int
    side: str
    mae_pct: float | None = None
    mfe_pct: float | None = None
    realized_pnl_pct: float | None = None
    hit_invalidation_first: bool | None = None
    data_ok: bool = True
    classification: str = ""

    def classified(self, prereg: dict[str, Any] | None = None) -> "CounterMREvent":
        tag = self.classification or classify_counter_mr(self, prereg=prereg)
        return CounterMREvent(
            as_of_ms=self.as_of_ms, side=str(self.side).upper(),
            mae_pct=self.mae_pct, mfe_pct=self.mfe_pct,
            realized_pnl_pct=self.realized_pnl_pct,
            hit_invalidation_first=self.hit_invalidation_first,
            data_ok=self.data_ok, classification=tag,
        )


@dataclass
class ProcessCase:
    market_episode_id: str
    macro_regime_id: str = ""
    scenario: str = ""
    split: str = "DEV_TRAIN"
    snapshots: list[DecisionSnapshot] = field(default_factory=list)
    counter_mr: list[CounterMREvent] = field(default_factory=list)
    p0_guard_on_ms: int | None = None
    p0_guard_side: str | None = None
    jq0_30m: str = ""
    jq0_2h: str = ""
    expected_side: str = ""  # UP / DOWN / RANGE / MIXED; JQ0 truth, never from J1
    episode_start_ms: int = 0
    episode_end_ms: int = 0
    jq0_origin: str = ""


def _obs_l3(s: DecisionSnapshot, side: str) -> bool:
    st = str(s.extra.get("observed_state") or "")
    return (
        (s.observed_level == "L3" and s.observed_side == side)
        or st == f"L3_DIRECTIONAL_{side}"
    )


def _cmt_l3(s: DecisionSnapshot, side: str) -> bool:
    st = str(s.committed_state or "")
    return (
        (s.committed_level == "L3" and s.committed_side == side)
        or st == f"L3_DIRECTIONAL_{side}"
    )


def _flow_clear(s: DecisionSnapshot, side: str) -> bool:
    extra = s.extra or {}
    return str(extra.get("flow_side") or "") == side and str(extra.get("flow_status") or "") == "ALIGNED"


def _first_ms(snaps: list[DecisionSnapshot], pred) -> int | None:
    for s in sorted(snaps, key=lambda x: x.as_of_ms):
        if pred(s):
            return int(s.as_of_ms)
    return None


def _counter_side(guard_side: str) -> str:
    return "LONG" if guard_side == "DOWN" else "SHORT" if guard_side == "UP" else ""


def _l3_plus(s: DecisionSnapshot) -> bool:
    return str(s.committed_level or "") in L3_PLUS or str(s.committed_state or "").startswith("L3_")


def false_guard_duration_ms(snaps: list[DecisionSnapshot], start_ms: int, end_ms: int) -> tuple[int, int]:
    """Wall-clock L3+ time vs evaluable episode time. Not snapshot counts."""
    start_ms = int(start_ms or 0)
    end_ms = int(end_ms or 0)
    if end_ms <= start_ms:
        rows = sorted(snaps, key=lambda x: x.as_of_ms)
        if len(rows) >= 2:
            start_ms = int(rows[0].as_of_ms)
            end_ms = int(rows[-1].as_of_ms)
        else:
            return 0, 0
    evaluable = max(0, end_ms - start_ms)
    if evaluable <= 0:
        return 0, 0
    rows = sorted(snaps, key=lambda x: x.as_of_ms)
    wrong = 0
    for i, s in enumerate(rows):
        t0 = max(int(s.as_of_ms), start_ms)
        t1 = int(rows[i + 1].as_of_ms) if i + 1 < len(rows) else end_ms
        t1 = min(t1, end_ms)
        if t1 > t0 and _l3_plus(s):
            wrong += t1 - t0
    return wrong, evaluable


def _failure_attribution(
    *,
    bucket: str,
    fail: str,
    t_flow: int | None,
    t_obs: int | None,
    t_cmt: int | None,
    t_first: int | None,
    lead_min: float | None,
) -> tuple[str, list[str], float | None]:
    primary = fail or ""
    contrib: list[str] = []
    delay = None
    if bucket == LEAD_LATE and lead_min is not None:
        delay = round(-float(lead_min), 6)
    elif bucket == LEAD_MISS and t_first is not None and t_cmt is None:
        delay = None
    if bucket in {LEAD_MISS, LEAD_LATE}:
        if t_flow is None or (t_first is not None and t_flow >= t_first):
            if primary != "FLOW_LATE":
                contrib.append("FLOW_LATE")
        if t_obs is not None and t_cmt is not None and t_obs < t_cmt and primary != "PERSISTENCE_LATE":
            contrib.append("PERSISTENCE_LATE")
        if t_obs is not None and t_cmt is None and primary != "STATE_HYSTERESIS_LATE":
            contrib.append("STATE_HYSTERESIS_LATE")
        if t_cmt is not None and t_first is not None and t_cmt > t_first and primary not in {"FLOW_LATE", "PERSISTENCE_LATE"}:
            contrib.append("STATE_HYSTERESIS_LATE")
    contrib = [c for c in contrib if c and c != primary]
    return primary, contrib, delay


def evaluate_process(case: ProcessCase, *, prereg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = prereg or load_jq2_prereg()
    if case.split == "FORMAL_OOS" and (
        case.market_episode_id in set(cfg.get("regression_lock_only") or ())
        or case.macro_regime_id in set(cfg.get("regression_lock_only") or ())
    ):
        raise ValueError("regression lock sample cannot enter FORMAL_OOS")
    side = str(case.expected_side or "").upper()
    if side not in {"UP", "DOWN", "RANGE", "MIXED"}:
        side = "RANGE"
    events = [e.classified(prereg=cfg) if isinstance(e, CounterMREvent) else CounterMREvent(
        as_of_ms=int(e["as_of_ms"]), side=str(e.get("side") or ""),
        mae_pct=e.get("mae_pct"), mfe_pct=e.get("mfe_pct"),
        realized_pnl_pct=e.get("realized_pnl_pct"),
        hit_invalidation_first=e.get("hit_invalidation_first"),
        data_ok=bool(e.get("data_ok", True)),
        classification=str(e.get("classification") or ""),
    ).classified(prereg=cfg) for e in case.counter_mr]
    want = _counter_side(side) if side in {"UP", "DOWN"} else ""
    harmful = [e for e in events if e.classification == HARMFUL and (not want or e.side == want)]
    beneficial = [e for e in events if e.classification == BENEFICIAL and (not want or e.side == want)]
    not_eval = [e for e in events if e.classification == NOT_EVALUABLE]
    t_flow = _first_ms(case.snapshots, lambda s: _flow_clear(s, side)) if side in {"UP", "DOWN"} else None
    t_obs = _first_ms(case.snapshots, lambda s: _obs_l3(s, side)) if side in {"UP", "DOWN"} else _first_ms(
        case.snapshots, lambda s: str(s.observed_level or "") in L3_PLUS
    )
    t_cmt = _first_ms(case.snapshots, lambda s: _cmt_l3(s, side)) if side in {"UP", "DOWN"} else _first_ms(
        case.snapshots, _l3_plus
    )
    t_wrong = None
    if side in {"UP", "DOWN"}:
        opp = "DOWN" if side == "UP" else "UP"
        t_wrong = _first_ms(case.snapshots, lambda s: _cmt_l3(s, opp))
    t_first = int(harmful[0].as_of_ms) if harmful else None
    t_p0 = case.p0_guard_on_ms
    lead_min = None
    bucket = LEAD_NA
    if side in NEGATIVE_SIDES:
        bucket = LEAD_NA
        if t_cmt is not None:
            bucket = FALSE_GUARD
    elif t_first is None:
        bucket = LEAD_NA
    elif t_cmt is None:
        bucket = LEAD_MISS
    else:
        lead_min = (t_first - t_cmt) / 60_000.0
        if lead_min > 0:
            bucket = LEAD_POS
        elif lead_min == 0:
            bucket = LEAD_SAME
        else:
            bucket = LEAD_LATE
    fail = ""
    if bucket == LEAD_MISS:
        fail = "MISS"
        if t_flow is None or (t_first is not None and t_flow >= t_first):
            fail = "FLOW_LATE"
        elif any(str((s.extra or {}).get("flow_veto") or "") for s in case.snapshots):
            extra_v = ",".join(str((s.extra or {}).get("flow_veto") or "") for s in case.snapshots)
            if "BTC" in extra_v:
                fail = "BTC_VETO"
            elif "CORE" in extra_v:
                fail = "CORE_CONFLICT"
            elif "STALE" in extra_v:
                fail = "DATA_STALE"
        elif t_obs is not None and t_cmt is None:
            fail = "STATE_HYSTERESIS_LATE"
        elif t_obs is not None and t_first is not None and t_obs < t_first:
            fail = "PERSISTENCE_LATE"
    elif bucket == LEAD_LATE:
        if t_obs is not None and t_cmt is not None and t_obs < t_cmt:
            fail = "PERSISTENCE_LATE"
        elif t_flow is not None and t_cmt is not None and t_flow < t_cmt:
            fail = "STATE_HYSTERESIS_LATE"
        else:
            fail = "FLOW_LATE"
    jq0 = case.jq0_30m or case.jq0_2h
    direction_ok = None
    if side in {"UP", "DOWN"} and (t_cmt is not None or t_wrong is not None):
        if t_wrong is not None and (t_cmt is None or t_wrong < t_cmt):
            direction_ok = False
            fail = fail or "FALSE_DIRECTION"
        else:
            want_lab = f"FORWARD_{side}"
            labs = {case.jq0_30m, case.jq0_2h}
            if "FORWARD_RANGE" in labs and want_lab not in labs:
                direction_ok = False
                fail = fail or "FALSE_DIRECTION"
            elif want_lab in labs:
                direction_ok = True
            elif jq0:
                direction_ok = want_lab == jq0
    primary, contrib, delay = _failure_attribution(
        bucket=bucket, fail=fail, t_flow=t_flow, t_obs=t_obs, t_cmt=t_cmt,
        t_first=t_first, lead_min=lead_min,
    )
    if bucket == FALSE_GUARD:
        primary = primary or "FALSE_GUARD"
    start_ms = int(case.episode_start_ms or 0)
    end_ms = int(case.episode_end_ms or 0)
    if (not start_ms or not end_ms) and case.snapshots:
        ordered = sorted(case.snapshots, key=lambda s: s.as_of_ms)
        start_ms = start_ms or int(ordered[0].as_of_ms)
        end_ms = end_ms or int(ordered[-1].as_of_ms)
    wrong_ms, eval_ms = false_guard_duration_ms(case.snapshots, start_ms, end_ms)
    false_ratio = (wrong_ms / eval_ms) if eval_ms > 0 else 0.0
    sides = [str(s.committed_side or "") for s in sorted(case.snapshots, key=lambda x: x.as_of_ms)]
    flips = 0
    prev = ""
    for sd in sides:
        if sd in {"UP", "DOWN"} and prev in {"UP", "DOWN"} and sd != prev:
            flips += 1
        if sd in {"UP", "DOWN", "NONE"}:
            prev = sd
    release_ms = None
    if t_cmt is not None:
        ordered = sorted(case.snapshots, key=lambda x: x.as_of_ms)
        released = next((s.as_of_ms for s in ordered if s.as_of_ms > t_cmt and not _l3_plus(s)), None)
        if released is not None:
            release_ms = (int(released) - int(t_cmt)) / 60_000.0
        elif end_ms > t_cmt:
            release_ms = (end_ms - t_cmt) / 60_000.0
    status = "EVALUABLE"
    if side in {"UP", "DOWN"} and t_first is None:
        status = "NO_HARMFUL_COUNTER_MR"
    if not_eval and not harmful and not beneficial:
        status = "NOT_EVALUABLE"
    p0_cmp = "none"
    if t_cmt and t_p0:
        p0_cmp = "both_correct" if bucket == LEAD_POS else "both_wrong" if bucket in {LEAD_LATE, LEAD_MISS} else "both"
        if t_cmt < t_p0:
            p0_cmp = "J1_vs_P0_lead"
    elif t_cmt and not t_p0:
        p0_cmp = "J1_only_guard"
    elif t_p0 and not t_cmt:
        p0_cmp = "P0_only_guard"
    l3_snaps = [s for s in case.snapshots if side in {"UP", "DOWN"} and _cmt_l3(s, side)]
    guard_duration_ms = (l3_snaps[-1].as_of_ms - t_cmt) if t_cmt and l3_snaps else 0
    blocked_wrong = [e for e in beneficial if t_cmt is not None and t_cmt <= e.as_of_ms]
    avoided = sum(float(e.mae_pct or 0.0) for e in harmful if t_cmt is not None and t_cmt <= e.as_of_ms)
    lost = sum(float(e.mfe_pct or 0.0) for e in blocked_wrong)
    before = sum(1 for e in harmful if t_cmt is None or e.as_of_ms < t_cmt)
    after = sum(1 for e in harmful if t_cmt is not None and t_cmt <= e.as_of_ms)
    return {
        "market_episode_id": case.market_episode_id,
        "episode_id": case.market_episode_id,
        "macro_regime_id": case.macro_regime_id,
        "scenario": case.scenario,
        "split": case.split,
        "side": side,
        "truth_side": side,
        "jq0_origin": case.jq0_origin,
        "T_FLOW": t_flow,
        "t_flow": t_flow,
        "T_L3_OBSERVED": t_obs,
        "t_l3_observed": t_obs,
        "T_L3_COMMITTED": t_cmt,
        "t_l3_committed": t_cmt,
        "T_FIRST_HARMFUL_COUNTER_MR": t_first,
        "t_first_harmful_mr": t_first,
        "guard_lead_minutes": lead_min,
        "lead_bucket": bucket,
        "direction_ok": direction_ok,
        "fail_reason": fail,
        "primary_failure_cause": primary,
        "contributing_failure_causes": contrib,
        "marginal_delay_minutes": delay,
        "failure_attribution": {
            "primary_failure_cause": primary,
            "contributing_failure_causes": contrib,
            "marginal_delay_minutes": delay,
        },
        "snapshot_count": len(case.snapshots),
        "jq0_30m": case.jq0_30m,
        "jq0_2h": case.jq0_2h,
        "p0_compare": p0_cmp,
        "not_evaluable_count": len(not_eval),
        "not_evaluable_not_zero_loss": True,
        "guard_duration_ms": guard_duration_ms,
        "false_guard_ms": wrong_ms,
        "evaluable_ms": eval_ms,
        "false_guard_duration_ratio": round(false_ratio, 8),
        "direction_flip_count": flips,
        "transition_release_delay": release_ms,
        "harmful_mr_before_guard": before,
        "harmful_mr_after_guard": after,
        "beneficial_mr_after_guard": len(blocked_wrong),
        "harmful_counter_MR_blocked": after,
        "beneficial_MR_wrongly_blocked": len(blocked_wrong),
        "avoided_MAE": round(avoided, 8),
        "lost_MFE": round(lost, 8),
        "evaluation_status": status,
        "action_table": "ACTION_COUNTERFACTUAL_DESCRIPTION",
        "grants_entry_permission": False,
    }


def _side_stats(rows: list[dict[str, Any]], *, side: str, prereg: dict[str, Any]) -> dict[str, Any]:
    tgt = (prereg.get("pass") or {})
    mine = [r for r in rows if r["side"] == side]
    timed = [r for r in mine if r["lead_bucket"] in {LEAD_POS, LEAD_SAME, LEAD_LATE}]
    denom = [r for r in mine if r["lead_bucket"] in {LEAD_POS, LEAD_SAME, LEAD_LATE, LEAD_MISS}]
    pos = sum(1 for r in mine if r["lead_bucket"] == LEAD_POS)
    miss = sum(1 for r in mine if r["lead_bucket"] == LEAD_MISS)
    l3 = [r for r in mine if r["T_L3_COMMITTED"] is not None or r.get("direction_ok") is False]
    tp = sum(1 for r in l3 if r.get("direction_ok") is True)
    fp = sum(1 for r in l3 if r.get("direction_ok") is False)
    need = [r for r in mine if r["T_FIRST_HARMFUL_COUNTER_MR"] is not None]
    rec_n = sum(1 for r in need if r["T_L3_COMMITTED"] is not None)
    precision = (tp / max(1, tp + fp)) if l3 else None
    recall = (rec_n / max(1, len(need))) if need else None
    pos_rate = (pos / max(1, len(denom))) if denom else None
    leads = [r["guard_lead_minutes"] for r in timed if r["guard_lead_minutes"] is not None]
    med = median(leads) if leads else None
    prevented = pos / max(1, len(denom)) if denom else None
    miss_rate = (miss / max(1, len(denom))) if denom else None
    passed = (
        precision is not None and precision >= float(tgt.get("direction_precision") or 0.70)
        and recall is not None and recall >= float(tgt.get("direction_recall") or 0.65)
        and pos_rate is not None and pos_rate >= float(tgt.get("positive_lead_rate") or 0.60)
        and med is not None and med > float(tgt.get("median_guard_lead_minutes") or 0.0)
        and len(denom) > 0
    )
    return {
        "side": side,
        "episode_count": len(mine),
        "positive_lead": pos,
        "same_time": sum(1 for r in mine if r["lead_bucket"] == LEAD_SAME),
        "late": sum(1 for r in mine if r["lead_bucket"] == LEAD_LATE),
        "miss": miss,
        "not_applicable": sum(1 for r in mine if r["lead_bucket"] == LEAD_NA),
        "direction_precision": precision,
        "direction_recall": recall,
        "positive_lead_rate": pos_rate,
        "median_guard_lead_minutes": med,
        "median_guard_lead": med,
        "first_harmful_trade_prevented_rate": prevented,
        "miss_rate": miss_rate,
        "capability_pass": passed,
        "miss_in_denominator": True,
    }


def negative_class_stats(rows: list[dict[str, Any]], *, side: str) -> dict[str, Any]:
    mine = [r for r in rows if r["side"] == side]
    false_eps = [r for r in mine if r["lead_bucket"] == FALSE_GUARD]
    rates = [float(r.get("false_guard_duration_ratio") or 0.0) for r in mine]
    delays = [r.get("transition_release_delay") for r in false_eps if r.get("transition_release_delay") is not None]
    flips = sum(int(r.get("direction_flip_count") or 0) for r in mine)
    return {
        "side": side,
        "episode_count": len(mine),
        "false_guard_episode_rate": (len(false_eps) / len(mine)) if mine else None,
        "false_guard_duration_ratio": (sum(rates) / len(rates)) if rates else None,
        "direction_flip_count": flips,
        "transition_release_delay": (median(delays) if delays else None),
        "duration_uses_wall_clock": True,
        "duration_not_snapshot_count": True,
    }


def coverage_gate(rows: list[dict[str, Any]], *, prereg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = (prereg or load_jq2_prereg()).get("coverage_min") or {}
    need_up = int(cfg.get("UP_harmful_counter_mr_episodes") or 10)
    need_dn = int(cfg.get("DOWN_harmful_counter_mr_episodes") or 10)
    need_neg = int(cfg.get("RANGE_MIXED_negative_episodes") or 20)
    up_h = [r for r in rows if r["side"] == "UP" and r.get("t_first_harmful_mr") is not None]
    dn_h = [r for r in rows if r["side"] == "DOWN" and r.get("t_first_harmful_mr") is not None]
    neg = [r for r in rows if r["side"] in NEGATIVE_SIDES]
    ok = len(up_h) >= need_up and len(dn_h) >= need_dn and len(neg) >= need_neg
    return {
        "UP_harmful_counter_mr_episodes": len(up_h),
        "DOWN_harmful_counter_mr_episodes": len(dn_h),
        "RANGE_MIXED_negative_episodes": len(neg),
        "need_UP": need_up,
        "need_DOWN": need_dn,
        "need_RANGE_MIXED": need_neg,
        "merge_sides_to_fill_coverage": False,
        "passed": ok,
        "verdict_if_fail": VERDICT_INSF,
    }


def verdict(up: dict[str, Any], down: dict[str, Any], *, negative: dict[str, Any] | None = None,
            coverage: dict[str, Any] | None = None, prereg: dict[str, Any] | None = None) -> str:
    if coverage is not None and not coverage.get("passed"):
        return VERDICT_INSF
    if not up.get("episode_count") or not down.get("episode_count"):
        return VERDICT_INSF
    tgt = ((prereg or load_jq2_prereg()).get("pass") or {})
    false_max = float(tgt.get("false_guard_in_range_max") or 0.10)
    dur_max = float(tgt.get("false_guard_duration_ratio_max") or 0.10)
    rng = (negative or {}).get("RANGE") or {}
    mixed = (negative or {}).get("MIXED") or {}
    false_high = False
    for pack in (rng, mixed):
        ep_rate = pack.get("false_guard_episode_rate")
        dur = pack.get("false_guard_duration_ratio")
        if ep_rate is not None and ep_rate > false_max:
            false_high = True
        if dur is not None and dur > dur_max:
            false_high = True
    if up["capability_pass"] and down["capability_pass"] and not false_high:
        return VERDICT_PASS
    if up["capability_pass"] ^ down["capability_pass"]:
        return VERDICT_ASYM
    late = (up.get("late") or 0) + (down.get("late") or 0)
    pos_u, pos_d = up.get("positive_lead_rate"), down.get("positive_lead_rate")
    prec_u, prec_d = up.get("direction_precision"), down.get("direction_precision")
    if false_high and (pos_u or 0) >= 0.60 and (pos_d or 0) >= 0.60:
        return VERDICT_EARLY
    if (prec_u or 0) >= 0.70 and (prec_d or 0) >= 0.70 and (
        (pos_u or 1) < 0.60 or (pos_d or 1) < 0.60 or late
    ):
        return VERDICT_LATE
    if (pos_u or 0) >= 0.60 and (pos_d or 0) >= 0.60 and (
        (prec_u or 1) < 0.70 or (prec_d or 1) < 0.70 or false_high
    ):
        return VERDICT_EARLY
    return VERDICT_REJECT


def evaluate_jq2a(cases: Iterable[ProcessCase], *, prereg: dict[str, Any] | None = None,
                  enforce_coverage: bool = False) -> dict[str, Any]:
    cfg = prereg or load_jq2_prereg()
    rows = [evaluate_process(c, prereg=cfg) for c in cases]
    up = _side_stats(rows, side="UP", prereg=cfg)
    down = _side_stats(rows, side="DOWN", prereg=cfg)
    negative = {
        "RANGE": negative_class_stats(rows, side="RANGE"),
        "MIXED": negative_class_stats(rows, side="MIXED"),
    }
    cover = coverage_gate(rows, prereg=cfg)
    ability = [
        {
            "Side": r["side"],
            "Episode": r["market_episode_id"],
            "L3时间": r["T_L3_COMMITTED"],
            "第一笔错误MR": r["T_FIRST_HARMFUL_COUNTER_MR"],
            "Lead": r["guard_lead_minutes"],
            "Direction结果": r["direction_ok"],
            "失败原因": r["fail_reason"],
        }
        for r in rows
        if r["side"] in {"UP", "DOWN"}
    ]
    action = [
        {
            "Episode": r["market_episode_id"],
            "被拦错误MR": r["harmful_counter_MR_blocked"],
            "错拦有效MR": r["beneficial_MR_wrongly_blocked"],
            "避免MAE": r["avoided_MAE"],
            "损失MFE": r["lost_MFE"],
            "Guard持续": r["guard_duration_ms"],
            "结论": "ACTION_COUNTERFACTUAL_DESCRIPTION",
        }
        for r in rows
        if r["side"] in {"UP", "DOWN"}
    ]
    return {
        "jq2_step": "JQ2A_L3_TIMING",
        "jq2b": "DESCRIPTIVE_ONLY",
        "jq3": "HOLD",
        "jq5": "HOLD",
        "live_authority": "P0_ONLY",
        "retune_l3": False,
        "up": {
            "precision": up.get("direction_precision"),
            "recall": up.get("direction_recall"),
            "positive_lead_rate": up.get("positive_lead_rate"),
            "median_guard_lead": up.get("median_guard_lead"),
            "miss_rate": up.get("miss_rate"),
            "first_harmful_trade_prevented_rate": up.get("first_harmful_trade_prevented_rate"),
            **up,
        },
        "down": {
            "precision": down.get("direction_precision"),
            "recall": down.get("direction_recall"),
            "positive_lead_rate": down.get("positive_lead_rate"),
            "median_guard_lead": down.get("median_guard_lead"),
            "miss_rate": down.get("miss_rate"),
            "first_harmful_trade_prevented_rate": down.get("first_harmful_trade_prevented_rate"),
            **down,
        },
        "negative": {
            "RANGE_false_guard_episode_rate": negative["RANGE"]["false_guard_episode_rate"],
            "RANGE_false_guard_duration_ratio": negative["RANGE"]["false_guard_duration_ratio"],
            "MIXED_false_guard_episode_rate": negative["MIXED"]["false_guard_episode_rate"],
            "MIXED_false_guard_duration_ratio": negative["MIXED"]["false_guard_duration_ratio"],
            "direction_flip_count": (
                (negative["RANGE"]["direction_flip_count"] or 0)
                + (negative["MIXED"]["direction_flip_count"] or 0)
            ),
            "transition_release_delay": negative["RANGE"]["transition_release_delay"],
            "RANGE": negative["RANGE"],
            "MIXED": negative["MIXED"],
        },
        "coverage": cover,
        "verdict": verdict(
            up, down, negative=negative,
            coverage=cover if enforce_coverage else {**cover, "passed": True},
            prereg=cfg,
        ),
        "ability_table": ability,
        "action_table": action,
        "action_table_status": "ACTION_COUNTERFACTUAL_DESCRIPTION",
        "rows": rows,
        "jq2a_pass_is_not_go_live": True,
        "grants_entry_permission": False,
        "jq2a_pass_does_not_modify_exit": True,
        "jq2a_pass_does_not_grant_trend": True,
    }
