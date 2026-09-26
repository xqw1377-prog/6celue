"""JQ2R: L3 failure decomposition. Does not retune. Does not rerun JQ2A capability."""
from __future__ import annotations

import json
from pathlib import Path
from statistics import median
from typing import Any

import numpy as np

from engine.market_judgment_shadow.jq2_l3_timing import L3_PLUS

ROOT = Path(__file__).resolve().parents[2]
SEAL = ROOT / "tests" / "fixtures" / "market_judgment" / "jq2a_seal.json"
FROZEN = ROOT / "analysis" / "market_judgment_jq2a_real_20260912" / "jq2a_real_replay_result.json"

OBS_EARLY_CMT_LATE = "OBSERVED_EARLY_COMMITTED_LATE"
OBS_LATE = "OBSERVED_ALSO_LATE"
OBS_WRONG = "OBSERVED_WRONG_DIRECTION"
OBS_MISS = "OBSERVED_MISS"


def load_seal() -> dict[str, Any]:
    return json.loads(SEAL.read_text(encoding="utf-8"))


def load_frozen_episodes(path: str | Path | None = None) -> list[dict[str, Any]]:
    p = Path(path) if path else FROZEN
    obj = json.loads(p.read_text(encoding="utf-8"))
    if str(obj.get("verdict") or "") != "L3 MODEL REJECTED":
        raise ValueError("JQ2R requires sealed L3 MODEL REJECTED")
    return list(obj.get("episode_table") or [])


def _min_lead(t_event: int | None, t_ref: int | None) -> float | None:
    if t_event is None or t_ref is None:
        return None
    return (int(t_ref) - int(t_event)) / 60_000.0


def classify_obs_vs_cmt(row: dict[str, Any]) -> str:
    primary = str((row.get("failure_attribution") or {}).get("primary_failure_cause") or "")
    t_obs = row.get("t_l3_observed")
    t_cmt = row.get("t_l3_committed")
    t_mr = row.get("t_first_harmful_mr")
    if primary == "FALSE_DIRECTION":
        return OBS_WRONG
    if t_mr is None:
        return "NOT_APPLICABLE"
    if t_obs is None:
        return OBS_MISS
    obs_lead = _min_lead(t_obs, t_mr)
    cmt_lead = _min_lead(t_cmt, t_mr)
    if obs_lead is not None and obs_lead > 0 and (cmt_lead is None or cmt_lead <= 0):
        return OBS_EARLY_CMT_LATE
    if obs_lead is not None and obs_lead <= 0:
        return OBS_LATE
    if cmt_lead is not None and cmt_lead <= 0:
        return OBS_LATE
    return "OBSERVED_AND_COMMITTED_EARLY"


def decompose_observed_committed(rows: list[dict[str, Any]]) -> dict[str, Any]:
    directional = [r for r in rows if r.get("truth_side") in {"UP", "DOWN"} and r.get("t_first_harmful_mr") is not None]
    buckets = {"UP": {}, "DOWN": {}}
    out_sides: dict[str, Any] = {}
    for side in ("UP", "DOWN"):
        mine = [r for r in directional if r.get("truth_side") == side]
        obs_leads = [_min_lead(r.get("t_l3_observed"), r.get("t_first_harmful_mr")) for r in mine]
        cmt_leads = [_min_lead(r.get("t_l3_committed"), r.get("t_first_harmful_mr")) for r in mine]
        tags = [classify_obs_vs_cmt(r) for r in mine]
        present_obs = [x for x in obs_leads if x is not None]
        present_cmt = [x for x in cmt_leads if x is not None]
        buckets[side] = {k: tags.count(k) for k in (
            OBS_EARLY_CMT_LATE, OBS_LATE, OBS_WRONG, OBS_MISS, "OBSERVED_AND_COMMITTED_EARLY", "NOT_APPLICABLE"
        )}
        out_sides[side] = {
            "n_with_harmful_mr": len(mine),
            "median_observed_lead_minutes": median(present_obs) if present_obs else None,
            "median_committed_lead_minutes": median(present_cmt) if present_cmt else None,
            "observed_early_rate": (sum(1 for x in present_obs if x > 0) / len(mine)) if mine else None,
            "committed_early_rate": (sum(1 for x in present_cmt if x > 0) / len(mine)) if mine else None,
            "observed_wrong_rate": (tags.count(OBS_WRONG) / len(mine)) if mine else None,
            "observed_also_late_rate": (tags.count(OBS_LATE) / len(mine)) if mine else None,
            "observed_early_committed_late_rate": (tags.count(OBS_EARLY_CMT_LATE) / len(mine)) if mine else None,
            "buckets": buckets[side],
        }
    n = len(directional)
    early_cmt_late = sum(1 for r in directional if classify_obs_vs_cmt(r) == OBS_EARLY_CMT_LATE)
    also_late = sum(1 for r in directional if classify_obs_vs_cmt(r) == OBS_LATE)
    wrong = sum(1 for r in directional if classify_obs_vs_cmt(r) == OBS_WRONG)
    if n and wrong / n >= 0.20:
        diagnosis = "EVIDENCE_WRONG_DIRECTION_NOT_PERSISTENCE"
    elif n and also_late / n >= 0.40:
        diagnosis = "EVIDENCE_HAS_NO_EARLY_INFORMATION"
    elif n and early_cmt_late / n >= 0.40:
        diagnosis = "STATE_MACHINE_HYSTERESIS"
    else:
        diagnosis = "MIXED_FAILURE_MODES"
    return {
        "question": "A_OBSERVED_VS_COMMITTED",
        "up": out_sides["UP"],
        "down": out_sides["DOWN"],
        "diagnosis": diagnosis,
        "retune_l3": False,
        "jq2a_verdict_frozen": "L3 MODEL REJECTED",
    }


def _idx(as_of: np.ndarray, t: int | None) -> int | None:
    if t is None:
        return None
    i = int(np.searchsorted(as_of, int(t), side="left"))
    if i >= len(as_of):
        return int(len(as_of) - 1)
    return i


def _l3p(level: str) -> bool:
    return str(level or "") in L3_PLUS or str(level or "").startswith("L3")


def domain_at(timeline: dict[str, np.ndarray], i: int, *, want: str) -> dict[str, Any]:
    flow_side = str(timeline["flow_side"][i])
    flow_st = str(timeline["flow_status"][i])
    btc = str(timeline["btc_role"][i]) if "btc_role" in timeline else "UNKNOWN"
    core_up = int(timeline["core_up"][i]) if "core_up" in timeline else 0
    core_dn = int(timeline["core_down"][i]) if "core_down" in timeline else 0
    core_side = "UP" if core_up > core_dn else "DOWN" if core_dn > core_up else "NONE"
    flow_wrong = flow_side in {"UP", "DOWN"} and want in {"UP", "DOWN"} and flow_side != want
    aligned = flow_st == "ALIGNED"
    biased = flow_st == "BIASED"
    return {
        "PRESSURE": {
            "side": "UNKNOWN", "valid": False, "occurrence_time": None, "against_truth": None,
            "status": "NOT_IN_JQ2A_REPLAY",
        },
        "FLOW": {
            "side": flow_side, "valid": aligned or biased, "occurrence_time": int(timeline["as_of_ms"][i]),
            "against_truth": flow_wrong, "status": flow_st,
            "direction_ratio": float(timeline["direction_ratio"][i]),
        },
        "STRUCTURE": {
            "side": "UNKNOWN", "valid": False, "occurrence_time": None, "against_truth": None,
            "status": "NOT_IN_JQ2A_REPLAY",
        },
        "PHASE": {
            "side": "UNKNOWN", "valid": False, "occurrence_time": None, "against_truth": None,
            "status": "NOT_IN_JQ2A_REPLAY",
        },
        "btc_role": btc,
        "core_side": core_side,
        "any_usable_direction_evidence": aligned,
        "weak_bias_present": biased,
        "usable_evidence_agrees_with_truth": bool(aligned and flow_side == want),
        "weak_bias_agrees_with_truth": bool(biased and flow_side == want),
    }


def first_wrong_source(timeline: dict[str, np.ndarray], i: int, *, want: str) -> str:
    flow_side = str(timeline["flow_side"][i])
    flow_st = str(timeline["flow_status"][i])
    btc = str(timeline.get("btc_role", np.array([""]))[i] if "btc_role" in timeline else "")
    core_up = int(timeline["core_up"][i]) if "core_up" in timeline else 0
    core_dn = int(timeline["core_down"][i]) if "core_down" in timeline else 0
    obs = str(timeline["observed_side"][i])
    if flow_st == "STALE":
        return "STALE_CARRY_FORWARD"
    n_valid = int(timeline["n_valid"][i]) if "n_valid" in timeline else 0
    if n_valid < 16:
        return "STALE_CARRY_FORWARD"
    if flow_side in {"UP", "DOWN"} and flow_side != want:
        return "FLOW_WRONG"
    if btc == "STRONG_REVERSE_HOLD":
        return "BTC_WRONG"
    if want == "DOWN" and core_up >= 2 and core_up > core_dn:
        return "CORE_WRONG"
    if want == "UP" and core_dn >= 2 and core_dn > core_up:
        return "CORE_WRONG"
    if obs in {"UP", "DOWN"} and obs != want:
        return "CONTRADICTION_IGNORED"
    if flow_side == want:
        return "MACRO_CONFLICT"
    return "STALE_CARRY_FORWARD"


def decompose_false_direction(rows: list[dict[str, Any]], timeline: dict[str, np.ndarray],
                              manifest_eps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    as_of = timeline["as_of_ms"]
    by_id = {e.get("episode_id"): e for e in (manifest_eps or [])}
    bad = [r for r in rows if str((r.get("failure_attribution") or {}).get("primary_failure_cause") or "") == "FALSE_DIRECTION"]
    counts: dict[str, int] = {}
    for r in bad:
        want = str(r.get("truth_side") or "")
        ep = by_id.get(r.get("episode_id")) or {}
        i0 = _idx(as_of, int(ep.get("start_ms") or r.get("t_l3_observed") or 0))
        i1 = _idx(as_of, int(ep.get("end_ms") or r.get("t_l3_observed") or 0))
        i_wrong = None
        if i0 is not None and i1 is not None:
            for i in range(i0, i1 + 1):
                sd = str(timeline["committed_side"][i])
                if sd in {"UP", "DOWN"} and sd != want:
                    i_wrong = i
                    break
        if i_wrong is None:
            i_wrong = _idx(as_of, r.get("t_l3_observed") or r.get("t_l3_committed"))
        src = first_wrong_source(timeline, i_wrong, want=want) if i_wrong is not None else "STALE_CARRY_FORWARD"
        counts[src] = counts.get(src, 0) + 1
    return {
        "question": "C_FALSE_DIRECTION_FIRST_SOURCE",
        "n": len(bad),
        "first_source_counts": counts,
        "window": "first_committed_opposite_L3_in_episode",
        "reconstructed_domains_only": True,
        "pressure_structure_phase": "NOT_IN_JQ2A_REPLAY",
        "retune_l3": False,
    }


def decompose_at_first_harmful(rows: list[dict[str, Any]], timeline: dict[str, np.ndarray]) -> dict[str, Any]:
    as_of = timeline["as_of_ms"]
    directional = [r for r in rows if r.get("truth_side") in {"UP", "DOWN"} and r.get("t_first_harmful_mr") is not None]
    known = 0
    unknown = 0
    agrees = 0
    against = 0
    weak = 0
    weak_agrees = 0
    for r in directional:
        i = _idx(as_of, r.get("t_first_harmful_mr"))
        if i is None:
            unknown += 1
            continue
        d = domain_at(timeline, i, want=str(r.get("truth_side")))
        if d["any_usable_direction_evidence"]:
            known += 1
            if d["usable_evidence_agrees_with_truth"]:
                agrees += 1
            else:
                against += 1
        elif d.get("weak_bias_present"):
            weak += 1
            if d.get("weak_bias_agrees_with_truth"):
                weak_agrees += 1
        else:
            unknown += 1
    n = len(directional)
    return {
        "question": "B_DOMAINS_AT_FIRST_HARMFUL_MR",
        "n": n,
        "l3_grade_flow_aligned": known,
        "l3_grade_flow_agrees_with_truth": agrees,
        "l3_grade_flow_against_truth": against,
        "weak_bias_only": weak,
        "weak_bias_agrees_with_truth": weak_agrees,
        "no_aligned_flow": unknown + weak,
        "no_even_biased_flow": unknown,
        "no_usable_combo_evidence": unknown,
        "pressure_structure_phase": "NOT_IN_JQ2A_REPLAY",
        "combo_l3_cannot_save_first_trade_if_no_aligned_flow": (unknown + weak) / n if n else None,
        "usable_means": "FLOW status ALIGNED only; BIASED is weak and is not L3-grade",
        "domains_at_t_first_harmful_mr": {
            "Macro压力": {
                "side": "UNKNOWN", "valid": False, "occurrence_time": None,
                "against_truth": None, "status": "NOT_IN_JQ2A_REPLAY",
            },
            "市场流": {
                "aligned_n": known,
                "aligned_agrees_with_truth": agrees,
                "aligned_against_truth": against,
                "biased_only_n": weak,
                "biased_agrees_with_truth": weak_agrees,
                "status_rule": "ALIGNED=L3-grade; BIASED=weak",
            },
            "结构": {
                "side": "UNKNOWN", "valid": False, "occurrence_time": None,
                "against_truth": None, "status": "NOT_IN_JQ2A_REPLAY",
            },
            "阶段": {
                "side": "UNKNOWN", "valid": False, "occurrence_time": None,
                "against_truth": None, "status": "NOT_IN_JQ2A_REPLAY",
            },
        },
        "retune_l3": False,
    }


def decompose_mixed_release(rows: list[dict[str, Any]], timeline: dict[str, np.ndarray],
                            manifest_eps: list[dict[str, Any]]) -> dict[str, Any]:
    as_of = timeline["as_of_ms"]
    by_id = {e.get("episode_id"): e for e in manifest_eps}
    mixed = [r for r in rows if r.get("truth_side") == "MIXED" and r.get("t_l3_committed") is not None]
    flow_gone = []
    obs_down = []
    cmt_down = []
    hyst = []
    stale_hold = 0
    for r in mixed:
        ep = by_id.get(r.get("episode_id")) or {}
        start = int(ep.get("start_ms") or r.get("t_l3_committed") or 0)
        end = int(ep.get("end_ms") or 0)
        i0 = _idx(as_of, r.get("t_l3_committed"))
        i1 = _idx(as_of, end) if end else None
        if i0 is None or i1 is None or i1 <= i0:
            continue
        side = str(timeline["committed_side"][i0])
        t_cmt_on = int(timeline["as_of_ms"][i0])
        t_flow_off = None
        t_obs_off = None
        t_cmt_off = None
        for i in range(i0, i1 + 1):
            if t_flow_off is None:
                fs = str(timeline["flow_side"][i])
                st = str(timeline["flow_status"][i])
                if not (st in {"ALIGNED", "BIASED"} and fs == side):
                    t_flow_off = int(timeline["as_of_ms"][i])
            if t_obs_off is None and not _l3p(str(timeline["observed_level"][i])):
                t_obs_off = int(timeline["as_of_ms"][i])
            if t_cmt_off is None and not _l3p(str(timeline["committed_level"][i])):
                t_cmt_off = int(timeline["as_of_ms"][i])
            if str(timeline["flow_status"][i]) == "STALE" and _l3p(str(timeline["committed_level"][i])):
                stale_hold += 1
                break
        if t_flow_off:
            flow_gone.append((t_flow_off - t_cmt_on) / 60_000.0)
        if t_obs_off:
            obs_down.append((t_obs_off - t_cmt_on) / 60_000.0)
        if t_cmt_off:
            cmt_down.append((t_cmt_off - t_cmt_on) / 60_000.0)
        if t_obs_off and t_cmt_off:
            hyst.append((t_cmt_off - t_obs_off) / 60_000.0)
    return {
        "question": "D_MIXED_RELEASE",
        "n_false_guard": len(mixed),
        "median_minutes_until_positive_flow_gone": median(flow_gone) if flow_gone else None,
        "median_minutes_until_observed_downgrade": median(obs_down) if obs_down else None,
        "median_minutes_until_committed_downgrade": median(cmt_down) if cmt_down else None,
        "median_hysteresis_added_minutes": median(hyst) if hyst else None,
        "stale_carry_forward_episodes": stale_hold,
        "retune_l3": False,
    }


def jq2r_from_frozen(rows: list[dict[str, Any]]) -> dict[str, Any]:
    seal = load_seal()
    a = decompose_observed_committed(rows)
    return {
        "jq_step": "JQ2R_L3_FAILURE_DECOMPOSITION",
        "jq2a_verdict_frozen": seal["jq2a_verdict"],
        "j1_l3_classifier": seal["j1_l3_classifier"],
        "threshold_tuning": "PROHIBITED",
        "jq3": "HOLD",
        "j1_live_promotion": "DENIED",
        "p0_live_authority": "RETAIN",
        "A": a,
        "B": "REQUIRES_TIMELINE",
        "C": "REQUIRES_TIMELINE",
        "D": "REQUIRES_TIMELINE",
        "mr_premise_validity_gate": "HOLD_PENDING_JQ2R_B",
        "grants_entry_permission": False,
    }
