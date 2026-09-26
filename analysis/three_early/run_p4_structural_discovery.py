"""P4: structural early-event discovery. No scores, Arm, leverage, or PnL."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p36_data import ASSUMED_DELAY_MS, aggregate_15m, load_symbol_3m
from engine.three_early_shadow.p4_acceptance import decide, pack_side
from engine.three_early_shadow.p4_clocks import assemble_clocks
from engine.three_early_shadow.p4_events import scan_structural_events
from engine.three_early_shadow.p4_htf import htf_background, snapshot_at
from engine.three_early_shadow.pressure import REPLAY_DELAY_ASSUMPTION, TimedBar

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "analysis" / "three_early_p4_20260911"
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p4_preregistration.json"
P38D_DIFF = ROOT / "analysis" / "three_early_p38d_20260911" / "p38d_macro_contract_diff.json"
P39_PER = ROOT / "analysis" / "three_early_p39_20260911" / "p39_per_macro.json"
P37_COV = ROOT / "analysis" / "three_early_p37_20260911" / "p37_macro_feature_coverage.json"
P310_PATHS = ROOT / "analysis" / "three_early_p310_20260911" / "p310_trend_probe_paths.json"
WARMUP_MS = 14 * 24 * 60 * 60 * 1000


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _frozen_macros() -> list[dict]:
    p38d = json.loads(P38D_DIFF.read_text(encoding="utf-8"))
    p37 = {r["macro_regime_id"]: r for r in json.loads(P37_COV.read_text(encoding="utf-8"))}
    p39 = json.loads(P39_PER.read_text(encoding="utf-8"))
    p39_by = {r["macro_regime_id"]: r for r in p39["S_COMPOSITE__P_CKPT"]}
    p310 = {r["macro_regime_id"]: r for r in json.loads(P310_PATHS.read_text(encoding="utf-8"))}
    rows = []
    for d in p38d:
        mid = d["macro_regime_id"]
        legacy = p37.get(mid) or {}
        split_row = p39_by.get(mid) or {}
        path = p310.get(mid) or {}
        rows.append({
            "macro_regime_id": mid,
            "side": d["side"],
            "as_of_ms": d.get("as_of_ms"),
            "start_ms": legacy.get("start_ms") or d.get("as_of_ms"),
            "end_ms": legacy.get("end_ms") or d.get("as_of_ms"),
            "split": split_row.get("split"),
            "breakout_ms": path.get("breakout_ms"),
        })
    return rows


def _to_timed(frame) -> list[TimedBar]:
    rows = []
    for row in frame.itertuples(index=False):
        rows.append(
            TimedBar(
                open_time_ms=int(row.timestamp),
                close_time_ms=int(row.close_time),
                arrival_time_ms=int(row.close_time) + ASSUMED_DELAY_MS,
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
                volume=float(row.volume),
                arrival_mode=REPLAY_DELAY_ASSUMPTION,
            )
        )
    return rows


def _slice_15m(bars: list[dict], start_ms: int, end_ms: int) -> list[dict]:
    return [b for b in bars if int(b["end_ms"]) >= start_ms and int(b["available_at_ms"]) <= end_ms]


def main() -> None:
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    frozen = _frozen_macros()
    print(f"frozen_macros={len(frozen)}", flush=True)
    span_start = min(int(r["start_ms"]) for r in frozen) - WARMUP_MS
    span_end = max(int(r["end_ms"]) for r in frozen)
    frame = load_symbol_3m("BTCUSDT", span_start, span_end)
    bars15 = aggregate_15m(frame)
    timed = _to_timed(frame)
    print(f"btc_15m={len(bars15)} timed_3m={len(timed)}", flush=True)

    rows = []
    for i, row in enumerate(frozen, 1):
        start = int(row["start_ms"])
        end = int(row["end_ms"])
        visible = _slice_15m(bars15, start - WARMUP_MS, end)
        events = [e for e in scan_structural_events(visible) if start <= int(e["confirm_ms"]) <= end]
        clocks = assemble_clocks(events, side=str(row["side"]), breakout_ms=row.get("breakout_ms"))
        watch_snap = snapshot_at(timed, clocks["WATCH_TIME"])
        det_snap = snapshot_at(timed, clocks["DETERMINATION_TIME"])
        watch_htf = htf_background(watch_snap, row["side"]) if watch_snap else None
        det_htf = htf_background(det_snap, row["side"]) if det_snap else None
        packed = {
            **row,
            **clocks,
            "n_raw_events": len(events),
            "events": [
                {
                    "family": e["family"],
                    "side": e["side"],
                    "confirm_ms": e["confirm_ms"],
                    "confirm_utc": _iso(e["confirm_ms"]),
                    "invalidation_level": e.get("invalidation_level"),
                }
                for e in events
                if e.get("side") == row["side"]
            ],
            "htf_at_watch": watch_htf,
            "htf_at_determination": det_htf,
            "watch_utc": _iso(clocks["WATCH_TIME"]),
            "determination_utc": _iso(clocks["DETERMINATION_TIME"]),
            "entry_utc": _iso(clocks["ENTRY_TIME"]),
            "breakout_utc": _iso(row.get("breakout_ms")),
        }
        rows.append(packed)
        print(
            f"{i}/{len(frozen)} {row['macro_regime_id']} watch={clocks['watch_status']} "
            f"det={clocks['determination_status']} entry={clocks['entry_status']}",
            flush=True,
        )

    all_by = {s: pack_side(rows, s) for s in ("UP", "DOWN")}
    val_rows = [r for r in rows if r.get("split") == "DEV_VAL_P39"]
    train_rows = [r for r in rows if r.get("split") == "DEV_TRAIN_P39"]
    val_by = {s: pack_side(val_rows, s) for s in ("UP", "DOWN")}
    train_by = {s: pack_side(train_rows, s) for s in ("UP", "DOWN")}
    decision = decide(all_by, val_by)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "p4_preregistration.json").write_text(json.dumps(prereg, indent=2), encoding="utf-8")
    (OUT / "p4_per_macro.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
    summary = {
        "n_macros": len(rows),
        "all": all_by,
        "train": train_by,
        "val": val_by,
        "decision": decision,
        "htf_cannot_trigger_entry": True,
        "score_family": "RETIRED_FAILED_BASELINE",
        "phase1_forbidden": prereg["phase1_forbidden"],
    }
    (OUT / "p4_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(decision, indent=2), flush=True)
    print(f"wrote {OUT}", flush=True)


if __name__ == "__main__":
    main()
