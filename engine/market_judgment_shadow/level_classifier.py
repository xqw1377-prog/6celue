"""L1–L5 shadow classifier from the evidence conflict matrix. Not live authority."""
from __future__ import annotations

from typing import Any

from engine.market_judgment_shadow.evidence_ledger import EvidenceLedger, build_evidence_ledger
from engine.market_judgment_shadow.phase_classifier import classify_phase

OPEN_PHASES = frozenset({"FRESH", "RELOAD"})


def classify_level(inp: dict[str, Any] | EvidenceLedger, *, as_of_ms: int = 0) -> dict[str, Any]:
    ledger = inp if isinstance(inp, EvidenceLedger) else build_evidence_ledger(inp, as_of_ms=as_of_ms)
    p, f, s = ledger.pressure, ledger.flow, ledger.structure
    phase = str((ledger.phase.facts or {}).get("phase") or classify_phase(
        inp if isinstance(inp, dict) else {}
    ).get("phase") or "UNKNOWN")
    veto = tuple(x for d in (p, f, s, ledger.phase) for x in d.hard_veto)
    if f.status == "STALE" or "STALE_OR_THIN_SAMPLE" in veto:
        return _out("NONE", "L1", "UNKNOWN", "STALE", "NONE", "BOTH", veto, "STALE_NONE")
    if "STRUCTURE_RECLAIMED" in s.hard_veto or "BTC_STRONG_REVERSE" in veto or "BREADTH_FAST_REVERSE" in veto:
        return _out("NONE", "L3", "EXHAUSTED", "TRANSITION", "NONE", "BOTH", veto, "TRANSITION_NONE")

    flow_side = f.side if f.side in {"UP", "DOWN"} else "NONE"
    macro = p.side if p.side in {"UP", "DOWN"} else "NONE"
    struct = s.side if s.status in {"ALIGNED", "BIASED"} and s.side in {"UP", "DOWN"} else "NONE"
    if s.status == "CONFLICT":
        struct = "CONFLICT"

    # Conflict matrix (DOWN shown; UP is the mirror, not a sign flip of path names).
    if flow_side == "NONE" and struct in {"NONE", "UNKNOWN"} and macro == "NONE":
        return _out("NONE", "L1", "UNKNOWN", "L1_RANGE", "MR", "BOTH", veto, "L1_RANGE")

    if flow_side in {"UP", "DOWN"} and f.status == "ALIGNED" and "BTC_STRONG_REVERSE" not in veto:
        side = flow_side
        blocked = "LONG" if side == "DOWN" else "SHORT"
        if macro in {"NONE", side} and struct == side and s.status != "CONFLICT":
            level = "L4"
            if f.status == "ALIGNED" and p.status == "ALIGNED" and "BREADTH_EXPANDING" in f.supporting_facts:
                level = "L5"
            if phase == "EXTENDED" or level in {"L4", "L5"} and phase == "EXTENDED":
                action = "NONE"
                reason = "CHASE_BLOCK" if level == "L5" else "L4_EXTENDED"
            else:
                action = "TREND" if phase in OPEN_PHASES or phase == "UNKNOWN" else "NONE"
            if macro != side and macro in {"UP", "DOWN"}:
                # 多 vs 空 flow: L3 cap, not L4
                return _out(side, "L3", phase, f"L3_DIRECTIONAL_{side}", "MR", blocked, veto, "L3_CAP_NOT_L4")
            state = f"L5_STRONG_{side}" if level == "L5" else f"L4_TREND_{side}"
            return _out(side, level, phase, state, action, blocked, veto, "L4_L5_CANDIDATE")
        return _out(side, "L3", phase, f"L3_DIRECTIONAL_{side}", "MR", blocked, veto, "L3_FLOW")

    if flow_side in {"UP", "DOWN"} or macro in {"UP", "DOWN"}:
        side = flow_side if flow_side != "NONE" else macro
        if flow_side in {"UP", "DOWN"} and macro in {"UP", "DOWN"} and flow_side != macro:
            return _out(side, "L2", "UNKNOWN", "TRANSITION", "NONE", "BOTH", veto, "L2_OR_TRANSITION")
        return _out(side, "L2", "ACCUMULATING", f"L2_BIASED_{side}", "MR", "NONE", veto, "L2_BIASED")
    return _out("NONE", "L1", "UNKNOWN", "L1_RANGE", "MR", "BOTH", veto, "L1_RANGE")


def _out(side: str, level: str, phase: str, state: str, action: str, blocked: str, veto: tuple[str, ...], matrix: str) -> dict[str, Any]:
    allowed = "BOTH" if blocked == "NONE" else ("NONE" if blocked == "BOTH" else ("SHORT" if blocked == "LONG" else "LONG"))
    if action == "NONE":
        allowed = "NONE"
        blocked = "BOTH"
    return {
        "hint_side": side,
        "hint_level": level,
        "hint_phase": phase,
        "hint_state": state,
        "suggested_entry_engine": action,
        "suggested_allowed_side": allowed,
        "suggested_blocked_side": blocked,
        "hard_veto": list(veto),
        "matrix_cell": matrix,
        "grants_entry_permission": False,
        "execution_order_id": "",
    }
