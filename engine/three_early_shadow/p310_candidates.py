"""P3.10 extract frozen P32_COMBINED candidates — no new signals."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p3_diagnostic import ENTRY_CANDIDATE, P3Diagnostic
from engine.three_early_shadow.p38a_timing import confirmation_lead_minutes

CONFIRMED = frozenset({"EARLY_CONFIRMED", "CLEAR", "STRONG"})
LATER_ENTRY_PHASES = frozenset({"RELEASE", "EXPANSION", "TRIGGER_READY", "ACCUMULATING", "RELOAD"})


def extract_emitted(checkpoints: tuple[P3Diagnostic, ...]) -> list[dict[str, Any]]:
    out = []
    for cp in checkpoints:
        if cp.candidate.status != ENTRY_CANDIDATE:
            continue
        out.append({
            "as_of_ms": cp.as_of_ms,
            "action": cp.candidate.candidate_action or "",
            "strength": cp.strength,
            "side": cp.side,
            "phase": cp.phase,
            "invalidation_level": cp.candidate.invalidation_level,
            "arm_before": cp.arm_before,
            "arm_after": cp.arm_after,
            "extension_adjusted": float(cp.extension.adjusted_score),
            "shadow_intent_id": cp.candidate.shadow_intent_id,
        })
    return out


def first_probe(emitted: list[dict[str, Any]]) -> dict[str, Any] | None:
    for row in emitted:
        if row.get("action") == "PROBE":
            return row
    return None


def breakout_ms(checkpoints: tuple[P3Diagnostic, ...], side: str, fallback: int | None) -> int | None:
    hit = next((c.as_of_ms for c in checkpoints if c.operational_breakout == side), None)
    if hit is not None:
        return hit
    if fallback:
        return int(fallback)
    for c in checkpoints:
        if c.operational_breakout in {"UP", "DOWN"}:
            return c.as_of_ms
    return None


def lead_status(lead: float | None, *, has_probe: bool) -> str:
    if not has_probe:
        return "MISS_NO_PROBE"
    if lead is None:
        return "PROBE_NO_BREAKOUT_TIME"
    if lead > 0:
        return "EARLY_BEFORE_BREAKOUT"
    if lead < 0:
        return "LATE_AFTER_BREAKOUT"
    return "AT_BREAKOUT"


def confirmation_after(
    checkpoints: tuple[P3Diagnostic, ...],
    *,
    after_ms: int,
    side: str,
) -> dict[str, Any]:
    """Confirmation information is recorded even if Arm is already CONSUMED."""
    for cp in checkpoints:
        if cp.as_of_ms < after_ms:
            continue
        if cp.side == side and cp.strength in CONFIRMED:
            return {
                "arrived": True,
                "confirm_ms": cp.as_of_ms,
                "strength": cp.strength,
                "arm_after": cp.arm_after,
                "arm_was_consumed": cp.arm_after == "CONSUMED" or cp.arm_before == "CONSUMED",
            }
    return {"arrived": False, "confirm_ms": None, "strength": None, "arm_after": None, "arm_was_consumed": None}


def later_better_opportunity(
    checkpoints: tuple[P3Diagnostic, ...],
    *,
    after_ms: int,
    side: str,
    extension_floor: float,
) -> dict[str, Any]:
    hits = []
    for cp in checkpoints:
        if cp.as_of_ms <= after_ms:
            continue
        if cp.side != side:
            continue
        if cp.strength not in CONFIRMED:
            continue
        if not cp.evidence_complete:
            continue
        if float(cp.extension.adjusted_score) >= extension_floor:
            continue
        if cp.phase not in LATER_ENTRY_PHASES:
            continue
        hits.append({
            "as_of_ms": cp.as_of_ms,
            "strength": cp.strength,
            "phase": cp.phase,
            "arm_after": cp.arm_after,
        })
    return {
        "would_have_qualified_after_probe": bool(hits),
        "n": len(hits),
        "first": hits[0] if hits else None,
        "consumed_blocked_later_confirm_entry": bool(hits),
    }


def evaluate_macro_probe(
    row: dict[str, Any],
    checkpoints: tuple[P3Diagnostic, ...],
    *,
    extension_floor: float,
) -> dict[str, Any]:
    side = str(row["side"])
    emitted = extract_emitted(checkpoints)
    probe = first_probe(emitted)
    other_actions = sorted({e["action"] for e in emitted if e.get("action") and e.get("action") != "PROBE"})
    brk = breakout_ms(checkpoints, side, row.get("breakout_time_ms"))
    has_probe = probe is not None
    lead = confirmation_lead_minutes(brk, probe["as_of_ms"] if probe else None)
    confirm = confirmation_after(checkpoints, after_ms=probe["as_of_ms"], side=side) if probe else {
        "arrived": False, "confirm_ms": None, "strength": None, "arm_after": None, "arm_was_consumed": None,
    }
    later = later_better_opportunity(
        checkpoints, after_ms=probe["as_of_ms"], side=side, extension_floor=extension_floor,
    ) if probe else {"would_have_qualified_after_probe": False, "n": 0, "first": None, "consumed_blocked_later_confirm_entry": False}
    return {
        "macro_regime_id": row["macro_regime_id"],
        "side": side,
        "split": row.get("split"),
        "tercile": row.get("tercile"),
        "breakout_ms": brk,
        "n_emitted": len(emitted),
        "emitted_actions": sorted({e["action"] for e in emitted if e.get("action")}),
        "non_probe_actions": other_actions,
        "has_probe": has_probe,
        "probe_miss": not has_probe,
        "probe": probe,
        "probe_lead_minutes": lead,
        "lead_status": lead_status(lead, has_probe=has_probe),
        "confirmation_after_probe": confirm,
        "later_better_opportunity": later,
    }
