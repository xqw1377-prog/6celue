"""L1 FAST_TREND search shadow permit (search only; entry is separate)."""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass
from typing import Any

from engine.orthogonal.constants import ENGINE_MR, ENGINE_NONE, ENGINE_TREND
from engine.orthogonal.directional_guard import (
    GUARD_DOWN,
    GUARD_LOCK,
    GUARD_OFF,
    GUARD_STALE,
    GUARD_UP,
    GuardSnapshot,
    last_directional_guard,
)


def _env_truthy(name: str, default: str = "0") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def fast_trend_search_shadow_enabled() -> bool:
    return _env_truthy("V5_FAST_TREND_SEARCH_SHADOW", "0")


def fast_trend_entry_enabled() -> bool:
    return _env_truthy("V5_FAST_TREND_ENTRY_ENABLE", "0")


def market_evidence_side(snap: GuardSnapshot) -> str:
    """Independent of legacy market_direction (often NONE under GUARD_OFF + BROKEN)."""
    gs = str(snap.guard_state or "").upper()
    if gs == GUARD_UP:
        return "UP"
    if gs == GUARD_DOWN:
        return "DOWN"
    lean = str(snap.mr_lean or "NONE").upper()
    if lean in {"UP", "DOWN"}:
        return lean
    for w in tuple(snap.mr_witnesses or ()):
        ws = str(w or "").upper()
        if "PROPAGATION_24H_UP" in ws or ws.endswith("_UP"):
            return "UP"
        if "PROPAGATION_24H_DOWN" in ws or "PROPAGATION_24H_DOWN" in ws:
            return "DOWN"
    return "NONE"


def _normalize_p0_state(snap: GuardSnapshot) -> str:
    gs = str(snap.guard_state or "").upper()
    if gs in {GUARD_OFF, GUARD_UP, GUARD_DOWN, GUARD_LOCK, GUARD_STALE}:
        return gs
    return "OFF"


@dataclass(frozen=True)
class FastTrendSearchPermit:
    market_evidence_side: str
    p0_guard_state: str
    mr_premise: str
    portfolio_engine: str
    grants_trend_search: bool
    grants_trend_entry: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def compute_fast_trend_search_permit(
    portfolio_decision: Any | None = None,
    *,
    guard: GuardSnapshot | None = None,
) -> FastTrendSearchPermit:
    snap = guard if guard is not None else last_directional_guard()
    pe = str(getattr(portfolio_decision, "portfolio_engine", "") or ENGINE_NONE).upper()
    if not pe:
        pe = ENGINE_NONE
    evidence = market_evidence_side(snap)
    prem = str(snap.mr_premise or "UNKNOWN").upper()
    min_ratio = _env_float("V5_FAST_TREND_SEARCH_MIN_DIRECTION_RATIO", 0.70)
    search = False
    if fast_trend_search_shadow_enabled():
        if evidence in {"UP", "DOWN"} and prem in {"BROKEN", "WEAK"}:
            if float(snap.direction_ratio or 0.0) >= min_ratio:
                search = True
    entry = False
    if fast_trend_entry_enabled() and pe == ENGINE_TREND:
        entry = True
    return FastTrendSearchPermit(
        market_evidence_side=evidence,
        p0_guard_state=_normalize_p0_state(snap),
        mr_premise=prem,
        portfolio_engine=pe if pe in {ENGINE_MR, ENGINE_TREND, ENGINE_NONE} else pe,
        grants_trend_search=bool(search),
        grants_trend_entry=bool(entry),
    )
