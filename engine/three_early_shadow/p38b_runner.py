"""P3.8B shared corpus gap-matrix computation (P3.8A semantics, no model changes)."""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from engine.three_early_shadow.p36a_independence import cluster_events
from engine.three_early_shadow.p36b_corpus import scan_corpus_extended
from engine.three_early_shadow.p36b_hierarchy import assign_hierarchy
from engine.three_early_shadow.p36b_split import assign_macro_splits
from engine.three_early_shadow.p36b_universe import load_symbol_metas
from engine.three_early_shadow.p37_replay import load_replay_frames, macro_replay_checkpoints
from engine.three_early_shadow.p32_replay import load_p32_preregistration
from engine.three_early_shadow.p38a_gap_matrix import build_gap_matrix_row_p38a

ROOT = Path(__file__).resolve().parents[2]
P36B_PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p36b_preregistration.json"


def _iso(ms: int | None) -> str | None:
    if not ms:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def compute_gap_matrix_corpus() -> tuple[list[dict], dict]:
    p36b = json.loads(P36B_PREREG.read_text(encoding="utf-8"))
    scanned = scan_corpus_extended(
        min_history_days=int(p36b["universe"]["min_history_days"]),
        liquidity_window_days=int(p36b["universe"]["liquidity_window_days"]),
        min_median_notional=float(p36b["universe"]["min_median_notional"]),
    )
    clustered = cluster_events(scanned["events"])
    hierarchical, _ = assign_hierarchy(clustered)
    split_events = assign_macro_splits(
        hierarchical,
        span_start_ms=scanned["span_start_ms"],
        span_end_ms=scanned["span_end_ms"],
        train_fraction=0.70,
        max_evaluation_window_ms=4 * 60 * 60 * 1000,
    )
    macro_members: dict[str, list] = defaultdict(list)
    for ev in split_events:
        if ev.macro_regime_id:
            macro_members[ev.macro_regime_id].append(ev)

    metas = load_symbol_metas()
    frames = load_replay_frames(scanned["span_end_ms"])
    p32 = load_p32_preregistration()
    gap_rows: list[dict] = []
    for macro_id, members in sorted(macro_members.items()):
        if not any(e.event_label == "TREND" for e in members):
            continue
        cps = macro_replay_checkpoints(macro_id, members, frames=frames, prereg_p32=p32)
        gap = build_gap_matrix_row_p38a(
            macro_id, members, cps, metas,
            min_history_days=int(p36b["universe"]["min_history_days"]),
            liquidity_window_days=int(p36b["universe"]["liquidity_window_days"]),
            min_median_notional=float(p36b["universe"]["min_median_notional"]),
        )
        gap["start_utc"] = _iso(gap.get("start_ms"))
        gap["as_of_utc"] = _iso(gap.get("as_of_ms"))
        gap_rows.append(gap)
    return gap_rows, scanned
