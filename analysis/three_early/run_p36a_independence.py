"""P3.6A independence audit: cluster, split, resample. No model changes."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p2_replay import sha256_file
from engine.three_early_shadow.p32_replay import load_p32_preregistration
from engine.three_early_shadow.p36_clocks import replay_event_contract
from engine.three_early_shadow.p36_corpus import scan_corpus
from engine.three_early_shadow.p36_coverage import coverage_counts, coverage_status
from engine.three_early_shadow.p36_data import load_symbol_3m, to_cross_bars
from engine.three_early_shadow.p36_schema import CanonicalEvent
from engine.three_early_shadow.p36a_coverage import independence_coverage_status
from engine.three_early_shadow.p36a_independence import (
    cluster_events,
    cluster_representative,
    group_clusters,
    independence_report,
    signed_bucket,
)
from engine.three_early_shadow.p36a_sample import sample_clusters
from engine.three_early_shadow.p36a_split import (
    assign_cluster_splits,
    cross_split_leakage,
    split_cut_ms,
    split_summary,
)
from engine.three_early_shadow.pressure import TimedBar

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p36a_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p36a_preregistration.json"
WARMUP_PAD_MS = 10 * 24 * 60 * 60 * 1000
MS_PER_DAY = 24 * 60 * 60 * 1000


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _slice_cross(frames: dict, start_ms: int, end_ms: int):
    rows = []
    for symbol, frame in frames.items():
        cut = frame[(frame["timestamp"] >= start_ms) & (frame["close_time"] <= end_ms)]
        rows.extend(to_cross_bars(symbol, cut))
    return tuple(rows)


def _btc_pressure(frame, start_ms: int, end_ms: int) -> tuple[TimedBar, ...]:
    cut = frame[(frame["timestamp"] >= start_ms) & (frame["close_time"] <= end_ms)]
    out = []
    for row in cut.itertuples(index=False):
        out.append(
            TimedBar(
                open_time_ms=int(row.timestamp),
                close_time_ms=int(row.close_time),
                arrival_time_ms=int(row.close_time) + 1000,
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
                volume=float(row.volume),
            )
        )
    return tuple(out)


def replay_selected(events: list[CanonicalEvent], p32: dict, *, span_ms: int) -> dict:
    frames = {symbol: load_symbol_3m(symbol, 0, 10**15) for symbol in DEFAULT_SYMBOLS_ORDER}
    btc = frames["BTCUSDT"]
    side_stage = defaultdict(lambda: Counter())
    bucket_stage = defaultdict(lambda: Counter())
    silence = Counter()
    leak_buckets = Counter()
    cand_true = 0
    first_block = Counter()
    clocks = []
    confirmed_to_entry = {"EARLY_CONFIRMED": 0, "EARLY_ENTRY": 0}
    for ev in events:
        start = max(0, ev.warmup_start_ms)
        end = ev.evaluation_end_ms
        cross = _slice_cross(frames, start, end)
        pressure = _btc_pressure(btc, start - WARMUP_PAD_MS, end)
        checkpoints, clock = replay_event_contract(ev, cross=cross, pressure=pressure, prereg_p32=p32)
        clocks.append(clock)
        bucket = signed_bucket(ev) or "OTHER"
        reached = {"BUILDING": 0, "EARLY_CONFIRMED": 0, "PREARMED": 0, "ARMED": 0, "CANDIDATE": 0, "EARLY_ENTRY": 0}
        for cp in checkpoints:
            if cp.strength in {"BUILDING", "EARLY_CONFIRMED", "CLEAR", "STRONG"}:
                reached["BUILDING"] = 1
            if cp.strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"}:
                reached["EARLY_CONFIRMED"] = 1
            if cp.arm_after in {"PREARMED", "ARMED", "CONSUMED"}:
                reached["PREARMED"] = 1
            if cp.arm_after in {"ARMED", "CONSUMED"}:
                reached["ARMED"] = 1
            if cp.candidate.status == "ENTRY_CANDIDATE":
                reached["CANDIDATE"] = 1
            if cp.candidate.status == "ENTRY_CANDIDATE" and cp.candidate.candidate_action == "EARLY_ENTRY":
                reached["EARLY_ENTRY"] = 1
            if cp.candidate.block_reasons:
                first_block[cp.candidate.block_reasons[0]] += 1
        for key, val in reached.items():
            side_stage[ev.operational_side][key] += val
            bucket_stage[bucket][key] += val
        if reached["EARLY_CONFIRMED"]:
            confirmed_to_entry["EARLY_CONFIRMED"] += 1
            if reached["EARLY_ENTRY"]:
                confirmed_to_entry["EARLY_ENTRY"] += 1
        same_side_cand = any(
            c.candidate.status == "ENTRY_CANDIDATE" and c.side == ev.operational_side
            for c in checkpoints
        )
        if ev.event_label in {"CHOP", "FALSE_BREAK", "SIPHON"}:
            if same_side_cand:
                silence["leaked"] += 1
                leak_buckets[bucket] += 1
            else:
                silence["correct"] += 1
        elif reached["CANDIDATE"]:
            cand_true += 1
        print(
            f"{ev.event_id} cluster={ev.event_cluster_id} bucket={bucket} "
            f"early={clock['early_confirmed_first_ms']} cand={clock['candidate_actions']}",
            flush=True,
        )
    span_days = max(span_ms / MS_PER_DAY, 1e-9)
    rates = {
        side: {k: v / max(sum(1 for e in events if e.operational_side == side), 1) for k, v in stages.items()}
        for side, stages in side_stage.items()
    }
    return {
        "replayed": len(events),
        "unit": "independent_event_cluster_representative",
        "stage_rates_by_side": rates,
        "stage_counts_by_bucket": {k: dict(v) for k, v in bucket_stage.items()},
        "block_reason_counts": dict(first_block),
        "early_confirmed_reachable": any(c["early_confirmed_first_ms"] for c in clocks),
        "candidate_actions": [a for c in clocks for a in c["candidate_actions"]],
        "silence_clusters": dict(silence),
        "candidate_precision": (
            cand_true / (cand_true + silence["leaked"]) if (cand_true + silence["leaked"]) else None
        ),
        "false_candidate_clusters": silence["leaked"],
        "false_candidate_rate_per_day": silence["leaked"] / span_days,
        "false_break_activation_clusters": leak_buckets.get("FALSE_BREAK_UP", 0) + leak_buckets.get("FALSE_BREAK_DOWN", 0),
        "chop_activation_clusters": leak_buckets.get("CHOP", 0),
        "early_confirmed_to_early_entry": {
            **confirmed_to_entry,
            "conversion": (
                confirmed_to_entry["EARLY_ENTRY"] / confirmed_to_entry["EARLY_CONFIRMED"]
                if confirmed_to_entry["EARLY_CONFIRMED"]
                else None
            ),
        },
        "descriptive_only": True,
        "not_model_selection": True,
    }


def cluster_table(events: list[CanonicalEvent]) -> list[dict]:
    rows = []
    for cid, members in sorted(group_clusters(events).items()):
        rep = cluster_representative(members)
        rows.append({
            "event_cluster_id": cid,
            "parent_market_move_id": rep.parent_market_move_id,
            "size": len(members),
            "bucket": signed_bucket(rep),
            "label": rep.event_label,
            "side": rep.operational_side,
            "split": rep.split,
            "embargo_end_ms": rep.embargo_end_ms,
            "observation_start_ms": min(e.observation_start_ms for e in members),
            "evaluation_end_ms": max(e.evaluation_end_ms for e in members),
            "representative_event_id": rep.event_id,
        })
    return rows


def main() -> None:
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    scanned = scan_corpus()
    clustered = cluster_events(scanned["events"])
    split_events = assign_cluster_splits(
        clustered,
        span_start_ms=scanned["span_start_ms"],
        span_end_ms=scanned["span_end_ms"],
        train_fraction=float(prereg["split"]["train_fraction"]),
        max_evaluation_window_ms=int(prereg["split"]["max_evaluation_window_ms"]),
    )
    report = independence_report(split_events)
    raw_cov = coverage_status(coverage_counts(split_events))
    ind_cov = independence_coverage_status(report)
    leak = cross_split_leakage(split_events)
    splits = split_summary(split_events)
    sampled = sample_clusters(split_events)
    replay = {"status": "SKIPPED_NO_SAMPLE"}
    if sampled["events"]:
        replay = replay_selected(
            sampled["events"],
            load_p32_preregistration(),
            span_ms=scanned["span_end_ms"] - scanned["span_start_ms"],
        )
    ruling = {
        "P36_LABEL_CONTRACT": "PASS",
        "P36_RAW_CORPUS_COVERAGE": raw_cov["status"],
        "P36_INDEPENDENCE_CLAIM": "NOT_YET_VALIDATED" if ind_cov["status"] != "PASS" else "PASS",
        "P36A_LEAKAGE_REPAIR": ind_cov["status"],
        "ARM_LIFECYCLE_FIX": "RETAIN",
        "STRENGTH_PERSISTENCE": "HOLD_UNTIL_P36A",
        "EXTENSION": "HOLD",
        "FORMAL_OOS": "HOLD",
        "PAPER": "HOLD",
        "LIVE": "DENIED",
        "HOLD_OOS": "RETIRED_TO_EXCLUDED_DEV_OVERLAP",
    }
    result = {
        "run_status": "P36A_INDEPENDENCE_COMPLETE",
        "p36a_version": prereg["diagnostic_version"],
        "parameter_changes": "HOLD",
        "span_start_utc": _iso(scanned["span_start_ms"]),
        "span_end_utc": _iso(scanned["span_end_ms"]),
        "split_cut_utc": _iso(split_cut_ms(
            scanned["span_start_ms"], scanned["span_end_ms"], float(prereg["split"]["train_fraction"]),
        )),
        "raw_coverage": raw_cov,
        "independence": report,
        "independence_coverage": ind_cov,
        "split": splits,
        "cross_split_leakage": leak,
        "sample": {k: v for k, v in sampled.items() if k != "events"},
        "sample_events": [
            {
                **e.to_dict(),
                "bucket": signed_bucket(e),
                "observation_start_utc": _iso(e.observation_start_ms),
                "breakout_utc": _iso(e.breakout_time_ms),
            }
            for e in sampled["events"]
        ],
        "contract_replay": replay,
        "preregistration_sha256": sha256_file(PREREG),
        "ruling": ruling,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p36a_independence_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    (OUT / "p36a_cluster_table.json").write_text(
        json.dumps(cluster_table(split_events), ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "raw_coverage": raw_cov["status"],
        "independence_coverage": ind_cov,
        "independence_counts": report["independence_gate_counts"],
        "raw_event_count": report["raw_event_count"],
        "independent_cluster_count": report["independent_cluster_count"],
        "effective_sample_count": report["effective_sample_count"],
        "median_events_per_cluster": report["median_events_per_cluster"],
        "largest_cluster_size": report["largest_cluster_size"],
        "cross_split_leakage": leak["cross_split_leakage"],
        "sample_n": sampled["n_selected"],
        "sample_per_bucket": sampled["per_bucket"],
        "ruling": ruling,
        "replay_descriptive": {
            "false_candidate_clusters": replay.get("false_candidate_clusters"),
            "false_candidate_rate_per_day": replay.get("false_candidate_rate_per_day"),
            "early_confirmed_to_early_entry": replay.get("early_confirmed_to_early_entry"),
            "stage_rates_by_side": replay.get("stage_rates_by_side"),
        },
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
