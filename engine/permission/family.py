"""Candidate identity → family. Never an OPEN grant."""
from __future__ import annotations

from engine.permission.types import (
    FAMILY_ALIGNED_PULLBACK,
    FAMILY_FAST_PROBE,
    FAMILY_MR_EDGE,
    FAMILY_TREND_CONTINUATION,
)

_TREND_ALIASES = frozenset({
    "TREND",
    "MAJOR_TREND",
    "TREND_ENGINE",
    "TREND_CONTINUATION",
})
_FAST_ALIASES = frozenset({
    "FAST_PROBE",
    "FASTPROBE",
})
ALIGNED_MODE = "P0_ALIGNED_MR"


def _norm(raw: str) -> str:
    return str(raw or "").upper().strip().replace("-", "_")


def classify_open_family(*, engine_source: str = "", entry_mode: str = "") -> str:
    """Identity only. FAST_PROBE is a candidate family, not MR, not a grant."""
    src = _norm(engine_source)
    mode = _norm(entry_mode)
    if src in _FAST_ALIASES or mode in _FAST_ALIASES:
        return FAMILY_FAST_PROBE
    if mode == ALIGNED_MODE:
        return FAMILY_ALIGNED_PULLBACK
    if src in _TREND_ALIASES or mode in _TREND_ALIASES:
        return FAMILY_TREND_CONTINUATION
    return FAMILY_MR_EDGE
