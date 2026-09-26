"""P3.4 development-set expansion and model selection (not OOS)."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p2_replay import sha256_file
from engine.three_early_shadow.p3_replay import (
    checkpoint_range,
    group_cross_market,
    load_cross_market,
    load_market_dataset,
    parse_utc_ms,
)
from engine.three_early_shadow.p32_replay import load_p32_preregistration
from engine.three_early_shadow.p33_evaluation import _run_experiment
from engine.three_early_shadow.p33_extension_origin import diagnose_position
from engine.three_early_shadow.p34_extension_labels import label_allow_or_block
from engine.three_early_shadow.p34_outcomes import evaluate_candidate_outcome, median
from engine.three_early_shadow.p34_selection import apply_arm_selection, apply_ext_selection
from engine.three_early_shadow.p34_time_layers import report_time_layers

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p34_20260911"
PREREG_PATH = ROOT / "tests" / "fixtures" / "three_early" / "p34_preregistration.json"
P33_RESULT = ROOT / "analysis" / "three_early_p33_20260911" / "p33_evaluation_result.json"
P32_RESULT = ROOT / "analysis" / "three_early_p32_20260911" / "p32_comparison_result.json"
P3_RESULT = ROOT / "analysis" / "three_early_p3_20260911" / "p3_diagnostic_result.json"
INCIDENT = ROOT / "tests" / "fixtures" / "three_early" / "incident_20260910_2054.json"
CROSS = ROOT / "tests" / "fixtures" / "three_early" / "p3_cross_market_20260907_11.jsonl.gz"
PRESSURE = ROOT / "tests" / "fixtures" / "three_early" / "incident_20260910_2054_market.jsonl.gz"
T_2054 = 1_789_044_844_466
EXPERIMENTS = ("P3_BASELINE", "P32_ARM_ONLY", "P32_STRENGTH_ONLY", "P32_COMBINED")


def load_p34() -> dict:
    return json.loads(PREREG_PATH.read_text(encoding="utf-8"))


def _iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def verify_locked_hashes(prereg: dict) -> dict:
    locked = prereg["locked_dev_artifacts"]
    actual = {
        "p33_evaluation_result_sha256": sha256_file(P33_RESULT),
        "p32_comparison_result_sha256": sha256_file(P32_RESULT),
        "p3_diagnostic_result_sha256": sha256_file(P3_RESULT),
        "incident_fixture_sha256": sha256_file(INCIDENT),
        "cross_market_sha256": sha256_file(CROSS),
        "pressure_dataset_sha256": sha256_file(PRESSURE),
    }
    mismatches = {k: {"expected": locked[k], "actual": actual[k]} for k in actual if actual[k] != locked[k]}
    return {"pass": not mismatches, "mismatches": mismatches, "actual": actual}


def _btc_price(rows, as_of_ms: int) -> float | None:
    visible = [r for r in rows if r.arrival_time_ms <= as_of_ms]
    return visible[-1].close if visible else None


def apply_arm_selection(per_exp: dict, rule: dict) -> dict:
    eligible = rule["eligible"]
    sides = ("UP", "DOWN")
    nets = {}
    misses = {}
    for exp in eligible:
        nets[exp] = {side: per_exp[exp]["by_side"][side]["median_net"] for side in sides}
        misses[exp] = {side: per_exp[exp]["by_side"][side]["missed_trends"] for side in sides}
    decision = "CONTINUE_RESEARCH"
    winner = None
    reason = "default_continue"
    a, b = eligible[0], eligible[1]
    better = []
    for side in sides:
        na, nb = nets[a][side], nets[b][side]
        if na is None and nb is None:
            better.append("tie_unevaluated")
        elif na is None:
            better.append(b)
        elif nb is None:
            better.append(a)
        elif abs(na - nb) < 0.15:
            better.append("tie")
        elif na > nb:
            better.append(a)
        else:
            better.append(b)
    if better[0] == better[1] and better[0] in eligible:
        winner = better[0]
        decision = "SELECT"
        reason = f"{winner} better or tied-eval on both sides"
        # if both have candidates but nets within 0.15 already tagged tie
    if better.count("tie") == 2 or better == ["tie_unevaluated", "tie_unevaluated"]:
        decision = "CONTINUE_RESEARCH"
        winner = None
        reason = "ARM_ONLY vs COMBINED nets within 0.15pp or both unevaluated"
    if better[0] != better[1] and "tie" not in better and "tie_unevaluated" not in better:
        decision = "CONTINUE_RESEARCH"
        winner = None
        reason = f"split by side: UP={better[0]} DOWN={better[1]}"
    return {
        "decision": decision,
        "winner": winner,
        "reason": reason,
        "nets": nets,
        "misses": misses,
        "side_comparison": better,
        "rule_id": rule["id"],
    }


def apply_ext_selection(counts: dict, disagree_2054: bool, rule: dict) -> dict:
    models = rule["models"]
    nets = {}
    for model in models:
        nets[model] = {}
        for side in ("UP", "DOWN"):
            c = counts[model][side]
            nets[model][side] = (
                c["TRUE_BLOCK"] + c["CORRECT_ALLOW"] - c["FALSE_BLOCK"] - c["MISSED_BLOCK"]
            )
    a, b = models
    dominate = all(nets[a][s] - nets[b][s] >= 2 for s in ("UP", "DOWN"))
    dominate_b = all(nets[b][s] - nets[a][s] >= 2 for s in ("UP", "DOWN"))
    if dominate:
        decision, winner = "SELECT", a
        reason = f"{a} dominates both sides by >=2"
    elif dominate_b:
        decision, winner = "SELECT", b
        reason = f"{b} dominates both sides by >=2"
    elif disagree_2054:
        decision, winner = "CONTINUE_RESEARCH", None
        reason = "20:54 disagreement and neither dominates both sides"
    else:
        decision, winner = "CONTINUE_RESEARCH", None
        reason = "neither model dominates both sides"
    return {
        "decision": decision,
        "winner": winner,
        "reason": reason,
        "net_scores": nets,
        "rule_id": rule["id"],
    }


def main() -> None:
    prereg = load_p34()
    p32 = load_p32_preregistration()
    lock = verify_locked_hashes(prereg)
    if not lock["pass"]:
        raise SystemExit(f"locked artifact hash mismatch: {lock['mismatches']}")

    cross = load_cross_market()
    pressure = load_market_dataset()
    grouped = group_cross_market(cross)
    btc_rows = grouped["BTCUSDT"]
    obs = prereg["observation"]
    ext_params = {
        **json.loads((ROOT / "tests/fixtures/three_early/p33_preregistration.json").read_text(encoding="utf-8"))[
            "extension_origin_params"
        ]
    }

    scenarios = []
    p33 = json.loads((ROOT / "tests/fixtures/three_early/p33_preregistration.json").read_text(encoding="utf-8"))
    for item in p33["scenarios"]:
        row = dict(item)
        row["locked"] = True
        scenarios.append(row)
    for item in prereg["p34_new_scenarios"]:
        row = dict(item)
        row["locked"] = False
        row["legacy_reference_ms"] = None
        row["role"] = "DEV_SELECTION_ONLY"
        scenarios.append(row)

    per_exp = {
        exp: {
            "candidates": [],
            "outcomes": [],
            "by_side": {
                "UP": {"median_net": None, "missed_trends": 0, "candidate_count": 0},
                "DOWN": {"median_net": None, "missed_trends": 0, "candidate_count": 0},
            },
        }
        for exp in EXPERIMENTS
    }
    scenario_rows = []

    for exp in EXPERIMENTS:
        for scenario in scenarios:
            start = parse_utc_ms(scenario["start_utc"])
            end = parse_utc_ms(scenario["end_utc"])
            points = checkpoint_range(start, end, 15)
            legacy = scenario.get("legacy_reference_ms")
            if legacy:
                points.append(int(legacy))
            tl = _run_experiment(
                exp, points, cross=cross, pressure=pressure, prereg_p32=p32, legacy_ms=legacy,
            )
            cands = []
            for cp in tl.checkpoints:
                if cp.candidate.status != "ENTRY_CANDIDATE":
                    continue
                price = _btc_price(btc_rows, cp.as_of_ms)
                outcome = evaluate_candidate_outcome(
                    as_of_ms=cp.as_of_ms,
                    side=cp.side,
                    action=cp.candidate.candidate_action,
                    entry_price=float(price or 0),
                    invalidation=cp.candidate.invalidation_level,
                    btc_rows=btc_rows,
                    horizon_ms=int(obs["candidate_horizon_ms"]),
                    first_segment_ms=int(obs["first_segment_ms"]),
                    fee_pct=float(obs["round_trip_fee_pct"]),
                    valid_space_pct=float(obs["valid_space_pct"]),
                )
                rec = {
                    "scenario_id": scenario["id"],
                    "as_of_ms": cp.as_of_ms,
                    "as_of_utc": _iso(cp.as_of_ms),
                    "side": cp.side,
                    "action": cp.candidate.candidate_action,
                    "outcome": outcome.to_dict(),
                }
                cands.append(rec)
                per_exp[exp]["candidates"].append(rec)
                per_exp[exp]["outcomes"].append(outcome.to_dict())
            missed = 0
            if scenario["type"] in {"TRUE_TREND", "SHARP_DROP", "SLOW_DROP", "SHARP_RALLY", "SLOW_RALLY", "PULLBACK_CONTINUATION"}:
                deadline = int(legacy or end)
                if scenario["side"] in {"UP", "DOWN"} and not any(c["as_of_ms"] <= deadline for c in cands):
                    missed = 1
            scenario_rows.append({
                "experiment_id": exp,
                "scenario_id": scenario["id"],
                "type": scenario["type"],
                "side": scenario["side"],
                "locked": scenario.get("locked", False),
                "candidate_count": len(cands),
                "missed_trend": missed,
                "candidates": cands,
            })
            if scenario["side"] in {"UP", "DOWN"}:
                per_exp[exp]["by_side"][scenario["side"]]["missed_trends"] += missed

    for exp in EXPERIMENTS:
        for side in ("UP", "DOWN"):
            nets = [
                o["net_mfe_minus_mae_pct"]
                for o in per_exp[exp]["outcomes"]
                if o.get("side") == side and o.get("status") == "EVALUATED" and o.get("net_mfe_minus_mae_pct") is not None
            ]
            per_exp[exp]["by_side"][side]["median_net"] = median(nets)
            per_exp[exp]["by_side"][side]["candidate_count"] = sum(
                1 for c in per_exp[exp]["candidates"] if c["side"] == side
            )

    arm_choice = apply_arm_selection(per_exp, prereg["arm_selection_rule"])

    ext_counts = {
        model: {side: defaultdict(int) for side in ("UP", "DOWN")}
        for model in prereg["extension_selection_rule"]["models"]
    }
    ext_events = []
    for scenario in scenarios:
        if scenario["side"] not in {"UP", "DOWN"}:
            continue
        start = parse_utc_ms(scenario["start_utc"])
        end = parse_utc_ms(scenario["end_utc"])
        # Combined timeline supplies P3 extension scores at checkpoints.
        tl = _run_experiment(
            "P32_COMBINED",
            checkpoint_range(start, end, 15),
            cross=cross, pressure=pressure, prereg_p32=p32, legacy_ms=None,
        )
        for cp in tl.checkpoints:
            price = _btc_price(btc_rows, cp.as_of_ms)
            if not price:
                continue
            p3_score = float(cp.extension.adjusted_score)
            origin = diagnose_position(
                "BTCUSDT", btc_rows, as_of_ms=cp.as_of_ms, side=scenario["side"],
                layer="PORTFOLIO", params=ext_params, p3_extension_score=p3_score,
            )
            for model, blocked in (
                ("P3_GLOBAL_FORMULA", p3_score >= 70.0),
                ("ORIGIN_CANDIDATE_PATH", origin.block_extension),
            ):
                lab = label_allow_or_block(
                    blocked=blocked,
                    side=scenario["side"],
                    as_of_ms=cp.as_of_ms,
                    entry_price=price,
                    invalidation=cp.registered_resistance if scenario["side"] == "DOWN" else cp.registered_support,
                    btc_rows=btc_rows,
                    obs=obs,
                )
                ext_counts[model][scenario["side"]][lab["label"]] += 1
                ext_events.append({
                    "scenario_id": scenario["id"],
                    "as_of_ms": cp.as_of_ms,
                    "model": model,
                    "side": scenario["side"],
                    "blocked": blocked,
                    "p3_score": p3_score,
                    "origin_score": origin.extension_score,
                    **lab,
                })

    ext_summary = {
        model: {side: dict(ext_counts[model][side]) for side in ("UP", "DOWN")}
        for model in ext_counts
    }
    layers = report_time_layers(
        btc_rows, as_of_ms=T_2054, side="DOWN", params=ext_params,
    )
    p3_at_2045 = diagnose_position(
        "BTCUSDT", btc_rows, as_of_ms=1_789_044_300_000, side="DOWN",
        layer="PORTFOLIO", params=ext_params,
    )
    p3_at_2054 = diagnose_position(
        "BTCUSDT", btc_rows, as_of_ms=T_2054, side="DOWN",
        layer="PORTFOLIO", params=ext_params,
    )
    p3_blocks_2054 = 66.008878 >= 70.0
    disagree = p3_blocks_2054 != bool(p3_at_2054.block_extension)
    ext_choice = apply_ext_selection(ext_counts, disagree, prereg["extension_selection_rule"])

    # Sensitivity: COMBINED on SHARP_DROP + SHARP_RALLY only.
    sensitivity = []
    for key, values in prereg["sensitivity"].items():
        if key == "extension_block_score":
            continue
        for value in values:
            patched = json.loads(json.dumps(p32))
            patched["diagnostic_thresholds"][key] = value
            counts = {"SHARP_DROP": 0, "SHARP_RALLY": 0}
            for scenario in scenarios:
                if scenario["id"] not in counts:
                    continue
                start = parse_utc_ms(scenario["start_utc"])
                end = parse_utc_ms(scenario["end_utc"])
                tl = _run_experiment(
                    "P32_COMBINED", checkpoint_range(start, end, 15),
                    cross=cross, pressure=pressure, prereg_p32=patched, legacy_ms=None,
                )
                counts[scenario["id"]] = sum(
                    1 for cp in tl.checkpoints if cp.candidate.status == "ENTRY_CANDIDATE"
                )
            sensitivity.append({"param": key, "value": value, "candidate_counts": counts})

    result = {
        "run_status": "P34_MODEL_SELECTION_COMPLETE",
        "p34_version": prereg["diagnostic_version"],
        "locked_hash_check": lock,
        "evaluation_universe": "BTC_DIRECTION_ONLY",
        "arm_selection": arm_choice,
        "extension_selection": ext_choice,
        "per_experiment_side": {exp: per_exp[exp]["by_side"] for exp in EXPERIMENTS},
        "scenario_rows": scenario_rows,
        "extension_label_counts": ext_summary,
        "time_layers_2054": {
            **layers.to_dict(),
            "p3_global_at_2054": 66.008878,
            "origin_at_2045_confirmed": p3_at_2045.extension_score,
            "origin_at_2054": p3_at_2054.extension_score,
            "nine_minute_origin_score_delta": round(p3_at_2054.extension_score - p3_at_2045.extension_score, 6),
            "p3_blocks_2054": p3_blocks_2054,
            "origin_blocks_2054": bool(p3_at_2054.block_extension),
            "disagree_on_2054_block": disagree,
        },
        "sensitivity": sensitivity,
        "parameter_freeze_candidate": None,
        "formal_oos": "HOLD",
        "paper": "HOLD",
        "live": "DENIED",
        "reload_policy": prereg["reload_requirements"],
    }
    if arm_choice["decision"] == "SELECT" and ext_choice["decision"] == "SELECT":
        result["parameter_freeze_candidate"] = {
            "arm": arm_choice["winner"],
            "extension": ext_choice["winner"],
            "status": "READY_TO_FREEZE",
        }
    else:
        result["parameter_freeze_candidate"] = {
            "arm": arm_choice["winner"],
            "extension": ext_choice["winner"],
            "status": "NOT_FROZEN",
            "reason": "selection incomplete; do not freeze a candidate version",
        }

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p34_selection_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "hash_lock": lock["pass"],
        "arm": arm_choice,
        "extension": {"decision": ext_choice["decision"], "winner": ext_choice["winner"], "reason": ext_choice["reason"], "nets": ext_choice["net_scores"]},
        "time_layers": result["time_layers_2054"],
        "per_experiment_side": result["per_experiment_side"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
