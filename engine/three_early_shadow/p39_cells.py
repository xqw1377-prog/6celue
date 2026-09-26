"""P3.9 factorial cells — isolate strength from persistence."""
from __future__ import annotations

from engine.three_early_shadow.p37_versions import VersionSpec

STRENGTH_AXES = ("S_COMPOSITE", "S_PERSIST_70", "S_PERSIST_CAL")
PERSISTENCE_MODES = ("P_CKPT", "P_MINUTES", "P_HTF")

STRENGTH_ISOLATION_PERSISTENCE = "P_CKPT"
PERSISTENCE_ISOLATION_STRENGTH = "S_PERSIST_70"
BASELINE_STRENGTH_CELL = "S_COMPOSITE__P_CKPT"
BASELINE_PERSISTENCE_CELL = "S_PERSIST_70__P_CKPT"

# Old V0–V3 mapped onto the grid. V2/V3 change two factors.
LEGACY_V0 = "S_COMPOSITE__P_CKPT"
LEGACY_V1 = "S_PERSIST_70__P_CKPT"
LEGACY_V2 = "S_PERSIST_CAL__P_MINUTES"
LEGACY_V3 = "S_PERSIST_CAL__P_HTF"


def cell_id(strength_axis: str, persistence_mode: str) -> str:
    return f"{strength_axis}__{persistence_mode}"


def parse_cell_id(cid: str) -> tuple[str, str]:
    strength, persist = cid.split("__", 1)
    return strength, persist


def all_cell_ids() -> tuple[str, ...]:
    return tuple(cell_id(s, p) for s in STRENGTH_AXES for p in PERSISTENCE_MODES)


def strength_isolation_cells() -> tuple[str, ...]:
    return tuple(cell_id(s, STRENGTH_ISOLATION_PERSISTENCE) for s in STRENGTH_AXES)


def persistence_isolation_cells() -> tuple[str, ...]:
    return tuple(cell_id(PERSISTENCE_ISOLATION_STRENGTH, p) for p in PERSISTENCE_MODES)


def combination_report_cells() -> tuple[str, ...]:
    isolated = set(strength_isolation_cells()) | set(persistence_isolation_cells())
    return tuple(cid for cid in all_cell_ids() if cid not in isolated)


def make_spec(strength_axis: str, persistence_mode: str, calibrated_threshold: float) -> VersionSpec:
    if strength_axis == "S_COMPOSITE":
        axis = "composite_legacy"
        threshold = 70.0
    elif strength_axis == "S_PERSIST_70":
        axis = "persistence_axis_legacy_70"
        threshold = 70.0
    elif strength_axis == "S_PERSIST_CAL":
        axis = "persistence_axis_recalibrated"
        threshold = float(calibrated_threshold)
    else:
        raise ValueError(f"unknown strength axis {strength_axis}")

    if persistence_mode == "P_CKPT":
        return VersionSpec(
            cell_id(strength_axis, persistence_mode),
            axis, "checkpoint_15m", threshold, 2, 30, 0.0, 0,
        )
    if persistence_mode == "P_MINUTES":
        return VersionSpec(
            cell_id(strength_axis, persistence_mode),
            axis, "actual_minutes", threshold, 0, 30, 0.0, 0,
        )
    if persistence_mode == "P_HTF":
        return VersionSpec(
            cell_id(strength_axis, persistence_mode),
            axis, "htf_accumulation_short_confirm", threshold, 1, 15, 0.40, 60,
        )
    raise ValueError(f"unknown persistence mode {persistence_mode}")


def build_grid(calibrated_threshold: float) -> dict[str, VersionSpec]:
    return {
        cid: make_spec(*parse_cell_id(cid), calibrated_threshold)
        for cid in all_cell_ids()
    }
