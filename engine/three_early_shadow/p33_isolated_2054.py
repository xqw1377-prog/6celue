"""P3.3 isolated 20:54 diagnostics — cold start and position-gate only."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from engine.three_early_shadow.p3_diagnostic import raw_diagnostic
from engine.three_early_shadow.p3_replay import group_cross_market, parse_utc_ms
from engine.three_early_shadow.p32_path_time import audit_path_times
from engine.three_early_shadow.p32_replay import P32Flags, ReplayState, run_timeline_p32
from engine.three_early_shadow.p33_extension_origin import diagnose_position
from engine.three_early_shadow.pressure import pressure_snapshot


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class GateResult:
    gate: str
    passed: bool
    actual: str
    required: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def cold_start_diagnosis_2054(
    *,
    as_of_ms: int,
    cross_rows,
    pressure_rows,
    prereg_p32,
    prereg_p33,
) -> dict[str, Any]:
    """Type 1: DISARMED cold start — reports missing historical conditions."""
    grouped = group_cross_market(cross_rows)
    params = prereg_p32["diagnostic_thresholds"]
    state = ReplayState(arm="DISARMED")
    tl = run_timeline_p32(
        name="COLD_START_2054",
        checkpoints_ms=[as_of_ms],
        flags=P32Flags.combined(),
        cross_rows=cross_rows,
        pressure_rows=pressure_rows,
        prereg=prereg_p32,
        initial_state=state,
    )
    cp = tl.checkpoints[0]
    missing = []
    if cp.evidence_persistence < int(params["evidence_persistence_checkpoints"]):
        missing.append(
            f"evidence_persistence={cp.evidence_persistence} need >={params['evidence_persistence_checkpoints']}",
        )
    if cp.arm_after != "ARMED":
        missing.append(f"arm={cp.arm_after} (cold start cannot inherit PREARMED/ARMED path)")
    gates = [
        GateResult("minimum_evidence", cp.evidence_complete, str(cp.evidence_complete), "true").to_dict(),
        GateResult("arm_armed", cp.arm_after == "ARMED", cp.arm_after, "ARMED").to_dict(),
        GateResult("persistence_count", cp.evidence_persistence >= 2, str(cp.evidence_persistence), ">=2").to_dict(),
    ]
    return {
        "diagnosis_type": "FULL_COLD_START",
        "as_of_utc": _iso(as_of_ms),
        "arm_start": "DISARMED",
        "arm_end": cp.arm_after,
        "strength": cp.strength,
        "phase": cp.phase,
        "candidate": cp.candidate.to_dict(),
        "missing_historical_conditions": missing,
        "gates": gates,
        "produces_candidate": cp.candidate.status == "ENTRY_CANDIDATE",
        "interpretation": "Evaluates startup behavior; arm/history gaps expected",
    }


def position_gate_diagnosis_2054(
    *,
    as_of_ms: int,
    cross_rows,
    pressure_rows,
    prereg_p32,
    prereg_p33,
) -> dict[str, Any]:
    """Type 2: preserve feature history; extension/position only; no arm, no candidates."""
    grouped = group_cross_market(cross_rows)
    params = prereg_p32["diagnostic_thresholds"]
    ext_params = prereg_p33["extension_origin_params"]
    # Build feature history up to as_of without arm consumption.
    warm_start = parse_utc_ms("2026-09-10T12:30:00Z")
    from engine.three_early_shadow.p3_replay import checkpoint_range
    hist_points = [p for p in checkpoint_range(warm_start, as_of_ms, 15) if p < as_of_ms]
    pressure_cut = tuple(
        row for row in pressure_rows
        if as_of_ms - 10 * 24 * 60 * 60 * 1000 <= row.arrival_time_ms <= as_of_ms
    )
    pressure = pressure_snapshot(
        pressure_cut,
        as_of_ms=as_of_ms,
        arrival_assumption_ms=int(prereg_p32["data"]["assumed_arrival_delay_ms"]),
    )
    raw = raw_diagnostic(
        as_of_ms=as_of_ms,
        pressure=pressure,
        rows_by_symbol=grouped,
        params=params,
        previous_scores=[],
        prior_breakout=None,
    )
    side = raw["side"]
    p3_ext = float(raw["extension"].adjusted_score)
    btc_rows = grouped.get("BTCUSDT", ())
    btc_pos = diagnose_position(
        "BTCUSDT", btc_rows, as_of_ms=as_of_ms, side=side, layer="PORTFOLIO",
        params=ext_params, p3_extension_score=p3_ext,
    )
    symbol_refs = {}
    for sym in ("RENDERUSDT", "LTCUSDT", "OPUSDT"):
        symbol_refs[sym] = diagnose_position(
            sym, grouped.get(sym, ()), as_of_ms=as_of_ms, side=side, layer="SYMBOL_REFERENCE_ONLY",
            params=ext_params, p3_extension_score=None,
        ).to_dict()
    gates = [
        GateResult(
            "p3_extension_high",
            p3_ext < float(params["extension_candidate_score"]),
            f"{p3_ext:.2f}",
            f"<{params['extension_candidate_score']}",
        ).to_dict(),
        GateResult(
            "origin_model_extension_high",
            btc_pos.extension_score < float(ext_params["extension_block_score"]),
            f"{btc_pos.extension_score:.2f}",
            f"<{ext_params['extension_block_score']}",
        ).to_dict(),
        GateResult(
            "btc_portfolio_phase",
            btc_pos.phase_hint in {"RELEASE", "EXPANSION", "PULLBACK"},
            btc_pos.phase_hint,
            "not EXTENDED for starter",
        ).to_dict(),
    ]
    time_audit = audit_path_times(
        "BTCUSDT", btc_rows, as_of_ms=as_of_ms, side=side, params=params,
    ).to_dict()
    return {
        "diagnosis_type": "POSITION_GATE_INDEPENDENT",
        "as_of_utc": _iso(as_of_ms),
        "side": side,
        "strength": "NOT_ARM_EVALUATED",
        "arm_state": "BYPASSED",
        "produces_candidate": False,
        "grants_entry_permission": False,
        "p3_extension_score": p3_ext,
        "origin_model_btc": btc_pos.to_dict(),
        "symbol_reference_positions": symbol_refs,
        "symbol_selection_note": prereg_p33.get("symbol_selection_for_entry"),
        "gates": gates,
        "path_time_audit": time_audit,
        "reload_policy": prereg_p33.get("reload_requirements"),
        "interpretation": "Extension/position only; arm consumption cannot mask result",
    }
