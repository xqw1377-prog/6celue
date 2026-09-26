"""P3.1 root-cause offline diagnosis for Arm, score, and path failures."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p2_replay import load_market_dataset
from engine.three_early_shadow.p3_diagnostic import raw_diagnostic
from engine.three_early_shadow.p3_replay import (
    checkpoint_range,
    group_cross_market,
    load_cross_market,
    load_preregistration,
    parse_utc_ms,
    run_timeline,
    sha256_file,
)
from engine.three_early_shadow.p31_arm_diagnosis import diagnose_arm_at_checkpoint
from engine.three_early_shadow.p31_experiments import run_all_experiments
from engine.three_early_shadow.p31_path_diagnosis import path_snapshot
from engine.three_early_shadow.p31_score_attribution import attribute_score, compare_scores
from engine.three_early_shadow.pressure import pressure_snapshot

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "analysis" / "three_early_p31_20260911"
ARCHIVE = ROOT / "analysis" / "three_early_p3_20260911" / "p3_archive_manifest.json"
OLD_FAST_PROBE_MS = 1_789_044_844_466
INCIDENT_SYMBOLS = ("BTCUSDT", "RENDERUSDT", "LTCUSDT", "OPUSDT")

# UTC+8 20:30 – 21:15
ARM_WINDOW_MS = (
    int(datetime(2026, 9, 10, 12, 30, tzinfo=timezone.utc).timestamp() * 1000),
    int(datetime(2026, 9, 10, 13, 15, tzinfo=timezone.utc).timestamp() * 1000),
)
T_2045 = int(datetime(2026, 9, 10, 12, 45, tzinfo=timezone.utc).timestamp() * 1000)
T_2054 = OLD_FAST_PROBE_MS
T_2115 = int(datetime(2026, 9, 10, 13, 15, tzinfo=timezone.utc).timestamp() * 1000)


def iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _enrich_raw(raw: dict, grouped: dict, as_of_ms: int) -> dict:
    """Attach breadth intermediates for attribution without changing P3 scores."""
    from engine.three_early_shadow.p3_diagnostic import _returns_by_symbol

    out = dict(raw)
    r15 = _returns_by_symbol(grouped, as_of_ms=as_of_ms, lookback_ms=15 * 60 * 1000)
    r15_prior = _returns_by_symbol(
        grouped, as_of_ms=as_of_ms - 15 * 60 * 1000, lookback_ms=15 * 60 * 1000,
    )
    universe = [v for s, v in r15.items() if s != "BTCUSDT"]
    prior_u = [v for s, v in r15_prior.items() if s != "BTCUSDT"]
    out["breadth_down"] = sum(v < 0 for v in universe) / len(universe) if universe else 0.0
    out["breadth_up"] = sum(v > 0 for v in universe) / len(universe) if universe else 0.0
    out["breadth_down_accel"] = out["breadth_down"] - (
        sum(v < 0 for v in prior_u) / len(prior_u) if prior_u else 0.0
    )
    out["breadth_up_accel"] = out["breadth_up"] - (
        sum(v > 0 for v in prior_u) / len(prior_u) if prior_u else 0.0
    )
    core = [r15[s] for s in ("ETHUSDT", "SOLUSDT", "BNBUSDT") if s in r15]
    out["core_down"] = max(-min(core, default=0.0), 0.0) if core else 0.0
    out["core_up"] = max(max(core, default=0.0), 0.0) if core else 0.0
    return out


def main() -> None:
    prereg = load_preregistration()
    params = dict(prereg["diagnostic_thresholds"])
    cross = load_cross_market()
    grouped = group_cross_market(cross)
    pressure_rows = load_market_dataset()
    arm_points = checkpoint_range(ARM_WINDOW_MS[0], ARM_WINDOW_MS[1], 15)
    arm_points.append(T_2054)
    timeline = run_timeline(
        name="P31_ARM_WINDOW",
        checkpoints_ms=arm_points,
        cross_rows=cross,
        pressure_rows=pressure_rows,
        prereg=prereg,
    )

    arm_diagnoses = []
    score_attrs: dict[int, dict] = {}
    for cp in timeline.checkpoints:
        score = cp.build_down.score if cp.side == "DOWN" else cp.build_up.score
        arm_diagnoses.append(
            diagnose_arm_at_checkpoint(
                as_of_ms=cp.as_of_ms,
                arm_before=cp.arm_before,
                side=cp.side,
                score=score,
                evidence_complete=cp.evidence_complete,
                evidence_persistence=cp.evidence_persistence,
                params=params,
                registered_support=cp.registered_support,
                registered_resistance=cp.registered_resistance,
                actual_arm_after=cp.arm_after,
            ).to_dict()
        )
        pressure_cut = tuple(
            row for row in pressure_rows
            if cp.as_of_ms - 10 * 24 * 60 * 60 * 1000 <= row.arrival_time_ms <= cp.as_of_ms
        )
        pressure = pressure_snapshot(
            pressure_cut,
            as_of_ms=cp.as_of_ms,
            arrival_assumption_ms=int(prereg["data"]["assumed_arrival_delay_ms"]),
        )
        raw = _enrich_raw(
            raw_diagnostic(
                as_of_ms=cp.as_of_ms,
                pressure=pressure,
                rows_by_symbol=grouped,
                params=params,
                previous_scores=[],
                prior_breakout=None,
            ),
            grouped,
            cp.as_of_ms,
        )
        if cp.side in {"UP", "DOWN"}:
            score_attrs[cp.as_of_ms] = attribute_score(
                as_of_ms=cp.as_of_ms, side=cp.side, raw=raw,
            ).to_dict()

    score_delta_45_54 = None
    if T_2045 in score_attrs and T_2054 in score_attrs:
        from engine.three_early_shadow.p31_score_attribution import ScoreAttribution, ScoreAxes, PropagationDecomposition

        def _load_attr(d: dict) -> ScoreAttribution:
            return ScoreAttribution(
                as_of_ms=d["as_of_ms"],
                side=d["side"],
                axes=ScoreAxes(**d["axes"]),
                propagation=PropagationDecomposition(**d["propagation"]),
                component_contributions=d["component_contributions"],
                evidence_families=d["evidence_families"],
            )

        cp45 = next(c for c in timeline.checkpoints if c.as_of_ms == T_2045)
        cp54 = next(c for c in timeline.checkpoints if c.as_of_ms == T_2054)
        score_delta_45_54 = compare_scores(
            from_attr=_load_attr(score_attrs[T_2045]),
            to_attr=_load_attr(score_attrs[T_2054]),
            strength_from=cp45.strength,
            strength_to=cp54.strength,
        ).to_dict()

    path_points = [T_2045, T_2054, T_2115]
    path_diag: dict[str, list] = {sym: [] for sym in INCIDENT_SYMBOLS}
    future_end = T_2115 + 60 * 60 * 1000
    for sym in INCIDENT_SYMBOLS:
        rows = grouped.get(sym, ())
        for pt in path_points:
            path_diag[sym].append(
                path_snapshot(
                    sym, rows, as_of_ms=pt, side="DOWN", params=params, future_end_ms=future_end,
                ).to_dict()
            )

    experiments = [e.to_dict() for e in run_all_experiments(
        arm_points, cross_rows=cross, pressure_rows=pressure_rows, prereg=prereg,
    )]

    archive = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    result = {
        "run_status": "P31_ROOT_CAUSE_DIAGNOSTIC_COMPLETE",
        "p31_version": "three-early-p31-root-cause-v1-20260911",
        "p3_baseline_archive": archive["archive_id"],
        "p3_result_sha256": archive["artifacts"]["diagnostic_result"]["sha256"],
        "sample_role": {
            "incident_20260910": "REGRESSION_ONLY",
            "formal_oos": "HOLD",
            "paper": "HOLD",
            "live": "DENIED",
        },
        "root_cause_summary": {
            "arm_artificial_one_step_at_2045": any(
                d["artificial_one_step_delay"] for d in arm_diagnoses if d["as_of_ms"] == T_2045
            ),
            "arm_call_frequency_dependent": any(d["call_frequency_dependent"] for d in arm_diagnoses),
            "score_downgrade_45_to_54_primary_driver": (
                score_delta_45_54["downgrade_drivers"][0]
                if score_delta_45_54 and score_delta_45_54["downgrade_drivers"]
                else None
            ),
            "breadth_decel_affects_evidence_not_persistence_axis": True,
            "btc_2054_phase": next(
                (p["phase_hint"] for p in path_diag["BTCUSDT"] if p["as_of_ms"] == T_2054), None,
            ),
        },
        "arm_diagnosis_window": arm_diagnoses,
        "score_attribution": {
            "by_checkpoint": score_attrs,
            "delta_2045_to_2054": score_delta_45_54,
            "delta_2054_to_2115_note": "21:15 propagation evidence fails; persistence axis still needs separate review",
        },
        "path_diagnosis": path_diag,
        "experiments": experiments,
        "evaluation_metrics_required_before_paper": [
            "earlier_candidate_lead_minutes",
            "false_positive_candidates_in_control_window",
            "wrong_candidate_cost_proxy",
            "missed_valid_trend_count",
            "blocked_but_continued_move_opportunity_loss",
        ],
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_path = OUT_DIR / "p31_root_cause_result.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["root_cause_summary"], ensure_ascii=False, indent=2))
    print(json.dumps(experiments, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
