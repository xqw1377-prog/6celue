"""P3.9 negative-control cluster replay windows."""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from engine.three_early_shadow.p3_replay import checkpoint_range
from engine.three_early_shadow.p32_replay import P32Flags, load_p32_preregistration, run_timeline_p32
from engine.three_early_shadow.p36_schema import CanonicalEvent
from engine.three_early_shadow.p37_replay import WARMUP_PAD_MS, _btc_pressure, _slice_cross

NEG_LABELS = frozenset({"FALSE_BREAK", "CHOP", "SIPHON"})
DEFAULT_MAX_WINDOW_MS = 14_400_000


def group_negative_clusters(events: list[CanonicalEvent]) -> list[dict[str, Any]]:
    groups: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for ev in events:
        if ev.event_label in NEG_LABELS:
            groups[str(ev.event_cluster_id or ev.event_id)].append(ev)
    rows = []
    for cid, members in sorted(groups.items()):
        labels = sorted({e.event_label for e in members})
        label = labels[0] if len(labels) == 1 else "MIXED"
        rows.append({
            "cluster_id": cid,
            "label": label,
            "labels": labels,
            "n_events": len(members),
            "observation_start_ms": min(e.observation_start_ms for e in members),
            "evaluation_end_ms": max(e.evaluation_end_ms for e in members),
            "warmup_start_ms": min(e.warmup_start_ms for e in members),
            "members": members,
        })
    return rows


def replay_cluster(
    row: dict[str, Any],
    *,
    frames: dict,
    prereg_p32: dict | None = None,
    max_window_ms: int = DEFAULT_MAX_WINDOW_MS,
):
    start = max(0, int(row["warmup_start_ms"]))
    obs = int(row["observation_start_ms"])
    end = min(int(row["evaluation_end_ms"]), obs + int(max_window_ms))
    btc = frames["BTCUSDT"]
    cross = _slice_cross(frames, start, end)
    pressure = _btc_pressure(btc, start - WARMUP_PAD_MS, end)
    points = checkpoint_range(int(row["observation_start_ms"]), end, 15)
    tl = run_timeline_p32(
        name=str(row["cluster_id"]),
        checkpoints_ms=sorted(set(points)),
        flags=P32Flags.combined(),
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=prereg_p32 or load_p32_preregistration(),
    )
    return tl.checkpoints
