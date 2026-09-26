"""P3.6 canonical event corpus: events and labels only, no model changes."""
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
from engine.three_early_shadow.p36_legacy_p35 import p35_status_overlay
from engine.three_early_shadow.p36_schema import CanonicalEvent
from engine.three_early_shadow.p36_strength_trace import close_2045_strength
from engine.three_early_shadow.pressure import TimedBar

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p36_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p36_preregistration.json"
P35_RESULT = ROOT / "analysis" / "three_early_p35_20260911" / "p35_reachability_result.json"
WARMUP_PAD_MS = 10 * 24 * 60 * 60 * 1000
REPLAY_LABELS = {
    "TREND", "FALSE_BREAK", "SIPHON", "PULLBACK_CONTINUATION", "CHOP",
}


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def overlay_p35() -> list[dict]:
    raw = json.loads(P35_RESULT.read_text(encoding="utf-8"))
    rows = []
    for event in raw["events"]:
        rows.append({
            "scenario_id": event["scenario_id"],
            **p35_status_overlay(event["scenario_id"], event["classification"]["class"]),
        })
    return rows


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


def replay_dev(events: list[CanonicalEvent], p32: dict) -> dict:
    frames = {symbol: load_symbol_3m(symbol, 0, 10**15) for symbol in DEFAULT_SYMBOLS_ORDER}
    btc = frames["BTCUSDT"]
    by_label = defaultdict(list)
    for ev in events:
        if ev.model_usage != "DEV" or ev.event_label not in REPLAY_LABELS:
            continue
        by_label[ev.event_label].append(ev)
    selected: list[CanonicalEvent] = []
    for label, group in by_label.items():
        cap = 12
        selected.extend(group[:cap])
    funnel = Counter()
    side_stage = defaultdict(lambda: Counter())
    clocks = []
    silence = Counter()
    for ev in selected:
        start = max(0, ev.warmup_start_ms)
        end = ev.evaluation_end_ms
        cross = _slice_cross(frames, start, end)
        pressure = _btc_pressure(btc, start - WARMUP_PAD_MS, end)
        checkpoints, clock = replay_event_contract(ev, cross=cross, pressure=pressure, prereg_p32=p32)
        clocks.append(clock)
        labeled = ev.operational_side
        reached = {"BUILDING": 0, "EARLY_CONFIRMED": 0, "PREARMED": 0, "ARMED": 0, "CANDIDATE": 0}
        first_block = Counter()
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
            if cp.candidate.block_reasons:
                first_block[cp.candidate.block_reasons[0]] += 1
        for key, val in reached.items():
            side_stage[labeled][key] += val
        funnel.update(first_block)
        same_side_cand = any(
            c.candidate.status == "ENTRY_CANDIDATE" and c.side == labeled
            for c in checkpoints
        )
        if ev.event_label in {"CHOP", "FALSE_BREAK", "SIPHON"} and not same_side_cand:
            silence["correct"] += 1
        elif ev.event_label in {"CHOP", "FALSE_BREAK", "SIPHON"}:
            silence["leaked"] += 1
        print(f"{ev.event_id}: early={clock['early_confirmed_first_ms']} cand={clock['candidate_actions']}", flush=True)
    n = max(len(selected), 1)
    rates = {
        side: {k: v / max(sum(1 for e in selected if e.operational_side == side), 1) for k, v in stages.items()}
        for side, stages in side_stage.items()
    }
    return {
        "replayed": len(selected),
        "stage_rates": rates,
        "block_reason_counts": dict(funnel),
        "early_confirmed_reachable": any(c["early_confirmed_first_ms"] for c in clocks),
        "candidate_actions": [a for c in clocks for a in c["candidate_actions"]],
        "silence": dict(silence),
        "persistence_clocks": clocks,
    }


def main() -> None:
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    strength = close_2045_strength()
    p35_overlay = overlay_p35()
    scanned = scan_corpus()
    events = scanned["events"]
    counts = coverage_counts(events)
    cov = coverage_status(counts)
    replay = {"status": "SKIPPED_UNTIL_CONTRACT_RUN"}
    if events:
        replay = replay_dev(events, load_p32_preregistration())
    result = {
        "run_status": "P36_CANONICAL_CORPUS_COMPLETE",
        "p36_version": prereg["diagnostic_version"],
        "parameter_changes": "HOLD",
        "arm_selection": "HOLD",
        "extension_selection": "HOLD",
        "strength_2045": strength,
        "p35_label_overlay": p35_overlay,
        "span_start_utc": _iso(scanned["span_start_ms"]),
        "span_end_utc": _iso(scanned["span_end_ms"]),
        "btc_15m_bars": scanned["btc_15m_bars"],
        "event_count": len(events),
        "coverage": cov,
        "events_dev": [
            {**e.to_dict(), "observation_start_utc": _iso(e.observation_start_ms),
             "breakout_utc": _iso(e.breakout_time_ms)}
            for e in events if e.model_usage == "DEV"
        ],
        "event_count_by_usage": {
            "DEV": sum(1 for e in events if e.model_usage == "DEV"),
            "EXCLUDED_DEV_OVERLAP": sum(1 for e in events if e.model_usage == "EXCLUDED_DEV_OVERLAP"),
            "HOLD_OOS_retired": sum(1 for e in events if e.model_usage == "HOLD_OOS"),
        },
        "contract_replay": replay,
        "preregistration_sha256": sha256_file(PREREG),
        "formal_oos": "HOLD",
        "paper": "HOLD",
        "live": "DENIED",
        "ruling": {
            "P35_REACHABILITY_DIAGNOSIS": "PASS",
            "CURRENT_DEV_LABEL_QUALITY": "FAIL",
            "ARM_SELECTION": "HOLD",
            "EXTENSION_SELECTION": "HOLD",
            "PARAMETER_CHANGES": "HOLD",
            "P36_CANONICAL_CORPUS": cov["status"],
            "FORMAL_OOS": "HOLD",
            "PAPER": "HOLD",
            "LIVE": "DENIED",
        },
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p36_corpus_result.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )
    print(json.dumps({
        "strength_2045": strength["status"],
        "conclusion_2045": strength["conclusion_2045"],
        "p35_overlay_counts": Counter(r["status"] for r in p35_overlay),
        "coverage": cov,
        "event_count": len(events),
        "early_confirmed_reachable": replay.get("early_confirmed_reachable"),
        "replayed": replay.get("replayed"),
        "stage_rates": replay.get("stage_rates"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
