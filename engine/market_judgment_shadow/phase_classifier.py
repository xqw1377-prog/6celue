"""Phase domain: UNKNOWN unless complete evidence. Never default FRESH."""
from __future__ import annotations

from typing import Any

PHASES = (
    "ACCUMULATING",
    "FRESH",
    "EXTENDED",
    "PULLBACK",
    "RELOAD",
    "EXHAUSTED",
    "UNKNOWN",
)


def classify_phase(inp: dict[str, Any]) -> dict[str, Any]:
    known = bool(inp.get("phase_known"))
    hint = str(inp.get("phase_hint") or "").upper()
    path_atr = _f(inp.get("path_travel_atr") or inp.get("atr_traveled"))
    dist_struct = _f(inp.get("distance_from_structure_atr") or inp.get("dist_structure_atr"))
    dist_vwap = _f(inp.get("distance_from_vwap_atr"))
    local_ext = bool(inp.get("local_extension"))
    macro_stretch = bool(inp.get("macro_stretch"))
    pullback = bool(inp.get("pullback_confirmed") or inp.get("pullback_complete"))
    compression = bool(inp.get("compression_confirmed"))
    climax = bool(inp.get("volume_climax"))
    impulse = inp.get("impulse_start")
    if not known and hint not in PHASES:
        if not any([path_atr, dist_struct, dist_vwap, impulse, local_ext, pullback, compression, climax]):
            return _out("UNKNOWN", supporting=(), contra=())
    if climax or local_ext or path_atr >= 2.5 or macro_stretch:
        return _out(
            "EXTENDED",
            supporting=("PATH_EXTENDED",) if path_atr >= 2.5 else (),
            contra=("VOLUME_CLIMAX",) if climax else (),
        )
    if pullback and compression:
        return _out("RELOAD", supporting=("PULLBACK_AND_COMPRESSION",), contra=())
    if pullback:
        return _out("PULLBACK", supporting=("PULLBACK_CONFIRMED",), contra=())
    if compression and path_atr < 1.2:
        return _out("ACCUMULATING", supporting=("COMPRESSION_CONFIRMED",), contra=())
    if impulse and path_atr < 1.2:
        return _out("FRESH", supporting=("IMPULSE_FRESH",), contra=())
    if hint in PHASES and hint != "UNKNOWN":
        return _out(hint, supporting=(f"HINT_{hint}",), contra=())
    return _out("UNKNOWN", supporting=(), contra=())


def _f(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x:
        return default
    return x


def _out(phase: str, *, supporting: tuple[str, ...], contra: tuple[str, ...]) -> dict[str, Any]:
    return {
        "phase": phase,
        "supporting_facts": list(supporting),
        "contradictions": list(contra),
        "hard_veto": ["PULLBACK_INVALIDATION"] if phase == "EXHAUSTED" else [],
        "grants_entry_permission": False,
    }
