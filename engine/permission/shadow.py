"""B2-A shadow reconcile. Never grants live opens. Never mutates event_state."""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

from engine.permission.producer import produce_open_permission
from engine.permission.snapshot import (
    build_policy_context,
    market_snapshot_from_guard,
    open_candidate_from_event,
)
from engine.permission.types import (
    FAMILY_ALIGNED_PULLBACK,
    FAMILY_FAST_PROBE,
    FAMILY_MR_EDGE,
    FAMILY_TREND_CONTINUATION,
    STATE_ALLOW,
    STATE_DENY,
    STATE_HOLD,
    OpenPermission,
)

logger = logging.getLogger("engine.permission.shadow")

SHADOW_FILE = "open_permission_shadow.jsonl"
GRANTS_ENTRY_PERMISSION = False
AUTHORITY_CUTOVER = False

DIFF_MATCH = "MATCH"
DIFF_EXPECTED_TREND_HOLD = "EXPECTED_TREND_HOLD"
DIFF_EXPECTED_FAMILY_RECLASS = "EXPECTED_FAMILY_RECLASS"
DIFF_UNEXPLAINED = "UNEXPLAINED"
LEGAL_CLASSIFICATIONS = frozenset({
    DIFF_MATCH,
    DIFF_EXPECTED_FAMILY_RECLASS,
    DIFF_EXPECTED_TREND_HOLD,
    DIFF_UNEXPLAINED,
})
# Not a classification. Flag on UNEXPLAINED when producer widens vs legacy DENY.
AUTHORITY_WIDENING = "AUTHORITY-WIDENING"

_QUALITY_CODES = frozenset({"QUALITY_CONSTRAINT"})
_POSITION_CODES = frozenset({"CAPACITY_CONSTRAINT", "BLOCKED_SIDE"})
_PORTFOLIO_CODES = frozenset({"PORTFOLIO_CONSTRAINT"})
_RUNTIME_CODES = frozenset({"EVENT_FREEZE", "DISABLE_NEW_OPENS", "GUARD_STALE", "GUARD_LOCK"})


def classify_shadow_diff(
    perm: OpenPermission,
    *,
    legacy_ok: bool,
    legacy_why: str = "",
) -> str:
    """Only MATCH / EXPECTED_FAMILY_RECLASS / EXPECTED_TREND_HOLD / UNEXPLAINED.

    MR: legacy ALLOW + producer DENY/HOLD is UNEXPLAINED, not a safe conservative pocket.
    TREND/FAST_PROBE: producer HOLD + legacy DENY is EXPECTED_TREND_HOLD.
    TREND/FAST_PROBE: producer HOLD + legacy ALLOW is UNEXPLAINED (must not swallow).
    legacy DENY + producer ALLOW is UNEXPLAINED (authority-widening).
    """
    legacy_state = STATE_ALLOW if bool(legacy_ok) else STATE_DENY
    if perm.family in {FAMILY_TREND_CONTINUATION, FAMILY_FAST_PROBE} and perm.state == STATE_HOLD:
        if legacy_state == STATE_DENY:
            return DIFF_EXPECTED_TREND_HOLD
        return DIFF_UNEXPLAINED
    if perm.family == FAMILY_ALIGNED_PULLBACK and perm.state == legacy_state:
        return DIFF_EXPECTED_FAMILY_RECLASS
    if perm.family == FAMILY_MR_EDGE and perm.state == legacy_state:
        return DIFF_MATCH
    return DIFF_UNEXPLAINED


def constraint_flags_from_legacy_why(why: str) -> dict[str, Any]:
    """Map a live-chain reject reason onto producer snapshot constraint flags."""
    u = str(why or "").upper()
    out: dict[str, Any] = {}
    if any(tok in u for tok in ("OPENQUALITY", "TRENDOPENQUALITY", "QUALITY_CONSTRAINT")):
        out["quality_ok"] = False
        out["quality_reason"] = str(why or "")
    if any(
        tok in u
        for tok in (
            "MAXTOTAL",
            "MAXSAMEDIRECTION",
            "ROTATION",
            "OPENPERMIT",
            "MRCLUSTER",
            "PROTECTION",
            "STOP_CAPACITY",
            "WEAKBIAS",
            "POSITIONS_UNKNOWN",
            "MARGINPOOL",
            "CAPACITY_CONSTRAINT",
        )
    ):
        out["capacity_ok"] = False
        out["capacity_reason"] = str(why or "")
    if any(
        tok in u
        for tok in (
            "REGIME",
            "KILLSWITCH",
            "DAILYLOSS",
            "ORTHOGONAL",
            "PORTFOLIO_CONSTRAINT",
        )
    ):
        out["portfolio_ok"] = False
        out["portfolio_reason"] = str(why or "")
    return out


def is_authority_widening(*, producer_state: str, legacy_state: str) -> bool:
    return str(legacy_state or "") == STATE_DENY and str(producer_state or "") == STATE_ALLOW


def _codes(reasons: tuple[str, ...] | list[str], wanted: frozenset[str]) -> list[str]:
    return [str(r) for r in reasons if str(r) in wanted]


def _append(state_dir: Path | str, row: dict[str, Any]) -> None:
    d = Path(state_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / SHADOW_FILE
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def record_open_permission_shadow(
    *,
    symbol: str,
    evt: Any,
    side: str,
    legacy_ok: bool,
    legacy_why: str,
    state_dir: Path | str,
    guard: Any = None,
    event_mode: str = "NORMAL",
    disable_new_opens: bool = False,
    quality_ok: bool = True,
    quality_reason: str = "",
    capacity_ok: bool = True,
    capacity_reason: str = "",
    portfolio_ok: bool = True,
    portfolio_reason: str = "",
    max_notional: float = 0.0,
    max_leverage: float = 0.0,
    size_multiplier: float = 1.0,
    position_slots: int = 0,
) -> dict[str, Any] | None:
    """Compare producer vs the final live _pre_open_checks verdict. Fail-open."""
    if guard is None:
        from engine.orthogonal.directional_guard import last_directional_guard

        guard = last_directional_guard()
    candidate = open_candidate_from_event(evt, symbol=symbol, side=side)
    snapshot = market_snapshot_from_guard(
        guard,
        event_mode=event_mode,
        disable_new_opens=disable_new_opens,
        quality_ok=quality_ok,
        quality_reason=quality_reason,
        capacity_ok=capacity_ok,
        capacity_reason=capacity_reason,
        portfolio_ok=portfolio_ok,
        portfolio_reason=portfolio_reason,
        max_notional=max_notional,
        max_leverage=max_leverage,
        size_multiplier=size_multiplier,
        position_slots=position_slots,
    )
    policy = build_policy_context()
    perm = produce_open_permission(snapshot, candidate, policy)
    classification = classify_shadow_diff(perm, legacy_ok=legacy_ok, legacy_why=legacy_why)
    legacy_state = STATE_ALLOW if legacy_ok else STATE_DENY
    reasons = tuple(perm.reasons)
    widening = is_authority_widening(producer_state=perm.state, legacy_state=legacy_state)
    now = time.time()
    row = {
        "timestamp": now,
        "ts": now,
        "generation_mode": "OPEN_PERMISSION_SHADOW",
        "grants_entry_permission": GRANTS_ENTRY_PERMISSION,
        "authority_cutover": AUTHORITY_CUTOVER,
        "symbol": str(symbol or "").upper(),
        "candidate_id": perm.evidence.candidate_id,
        "snapshot_id": perm.evidence.snapshot_id,
        "producer_revision": perm.evidence.producer_revision,
        "config_revision": perm.evidence.config_revision,
        "permission_id": perm.permission_id,
        "has_integrity_checksum": perm.has_integrity_checksum(),
        "has_producer_proof": perm.has_integrity_checksum(),
        "family": perm.family,
        "side": str(perm.side or ""),
        "legacy_decision": legacy_state,
        "legacy_state": legacy_state,
        "legacy_reason": str(legacy_why or "")[:500],
        "legacy_why": str(legacy_why or "")[:500],
        "producer_state": perm.state,
        "producer_reasons": list(reasons),
        "quality_constraints": _codes(reasons, _QUALITY_CODES),
        "position_constraints": _codes(reasons, _POSITION_CODES),
        "portfolio_constraints": _codes(reasons, _PORTFOLIO_CODES),
        "runtime_constraints": _codes(reasons, _RUNTIME_CODES),
        "classification": classification,
        "diff_class": classification,
        "authority_widening": widening,
        "engine_source": str(getattr(evt, "engine_source", "") or ""),
        "entry_mode": str(getattr(evt, "entry_mode", "") or ""),
    }
    if classification not in LEGAL_CLASSIFICATIONS:
        row["classification"] = DIFF_UNEXPLAINED
        row["diff_class"] = DIFF_UNEXPLAINED
        classification = DIFF_UNEXPLAINED
    try:
        _append(state_dir, row)
    except Exception as exc:
        logger.warning("open_permission shadow write failed: %s", exc)
    if classification == DIFF_UNEXPLAINED:
        tag = AUTHORITY_WIDENING if widening else DIFF_UNEXPLAINED
        logger.warning(
            "[%s] OPEN_PERMISSION_SHADOW %s producer=%s legacy=%s why=%s",
            symbol, tag, perm.state, legacy_state, legacy_why,
        )
    return row


def summarize_open_permission_shadow(state_dir: Path | str | None = None, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """B2-B gate is UNEXPLAINED=0 plus scenario coverage. Not a MATCH percentage."""
    if rows is None:
        path = Path(state_dir or "") / SHADOW_FILE
        rows = []
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
    unexplained = [
        r for r in rows
        if str(r.get("classification") or r.get("diff_class") or "") == DIFF_UNEXPLAINED
    ]
    widening = [r for r in unexplained if bool(r.get("authority_widening"))]
    def _hit(pred) -> bool:
        return any(pred(r) for r in rows)

    coverage = {
        "mr_edge_long_allow": _hit(lambda r: r.get("family") == FAMILY_MR_EDGE and str(r.get("side") or "").upper() == "LONG" and r.get("producer_state") == STATE_ALLOW and str(r.get("legacy_decision") or r.get("legacy_state") or "") == STATE_ALLOW),
        "mr_edge_short_allow": _hit(lambda r: r.get("family") == FAMILY_MR_EDGE and str(r.get("side") or "").upper() == "SHORT" and r.get("producer_state") == STATE_ALLOW and str(r.get("legacy_decision") or r.get("legacy_state") or "") == STATE_ALLOW),
        "mr_edge_deny": _hit(lambda r: r.get("family") == FAMILY_MR_EDGE and r.get("producer_state") == STATE_DENY and str(r.get("legacy_decision") or r.get("legacy_state") or "") == STATE_DENY),
        "quality_deny": _hit(lambda r: r.get("family") == FAMILY_MR_EDGE and "QUALITY_CONSTRAINT" in list(r.get("quality_constraints") or r.get("producer_reasons") or [])),
        "position_deny": _hit(lambda r: r.get("family") == FAMILY_MR_EDGE and bool(r.get("position_constraints"))),
        "direction_deny": _hit(lambda r: r.get("family") == FAMILY_MR_EDGE and r.get("producer_state") == STATE_DENY and any(x in list(r.get("producer_reasons") or []) for x in ("BLOCKED_SIDE", "MR_SIDE_UNSUPPORTED", "GUARD_STALE", "GUARD_LOCK"))),
        "runtime_freeze": _hit(lambda r: bool(r.get("runtime_constraints"))),
        "aligned_reclass": _hit(lambda r: r.get("family") == FAMILY_ALIGNED_PULLBACK and str(r.get("classification") or r.get("diff_class") or "") == DIFF_EXPECTED_FAMILY_RECLASS),
        "trend_hold": _hit(lambda r: r.get("family") == FAMILY_TREND_CONTINUATION and r.get("producer_state") == STATE_HOLD),
        "fast_probe_hold": _hit(lambda r: r.get("family") == FAMILY_FAST_PROBE and r.get("producer_state") == STATE_HOLD),
    }
    mr_core = all(coverage[k] for k in ("mr_edge_long_allow", "mr_edge_short_allow", "mr_edge_deny"))
    chain_core = all(
        coverage[k]
        for k in ("quality_deny", "position_deny", "direction_deny", "runtime_freeze")
    )
    return {
        "n": len(rows),
        "unexplained": len(unexplained),
        "authority_widening": len(widening),
        "unexplained_rows": unexplained,
        "coverage": coverage,
        "mr_shadow_ready": bool(
            mr_core
            and chain_core
            and len(unexplained) == 0
            and len(widening) == 0
            and len(rows) > 0
        ),
        "trend_natural_seen": bool(coverage["trend_hold"] or coverage["fast_probe_hold"]),
        "cutover_allowed": False,
        "note": "UNEXPLAINED must be 0. Authority-widening is a hard blocker. TREND absence does not restore live TREND. mr_shadow_ready requires quality/capacity/direction/runtime deny coverage, not MATCH rate.",
    }
