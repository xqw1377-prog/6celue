"""Overlap detection: one observation interval, one authoritative event."""
from __future__ import annotations

from collections import defaultdict

from engine.three_early_shadow.p36_schema import CanonicalEvent


def intervals_overlap(a: CanonicalEvent, b: CanonicalEvent) -> bool:
    return a.observation_start_ms < b.observation_end_ms and b.observation_start_ms < a.observation_end_ms


def assign_overlap_groups(events: list[CanonicalEvent]) -> list[CanonicalEvent]:
    groups: dict[int, list[int]] = defaultdict(list)
    parent = list(range(len(events)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    for i, left in enumerate(events):
        for j in range(i + 1, len(events)):
            if intervals_overlap(left, events[j]):
                union(i, j)
    for i in range(len(events)):
        groups[find(i)].append(i)
    out: list[CanonicalEvent] = []
    for root, members in groups.items():
        if len(members) == 1:
            ev = events[members[0]]
            out.append(ev)
            continue
        ordered = sorted(members, key=lambda i: (events[i].breakout_time_ms or events[i].observation_start_ms, events[i].event_id))
        group_id = f"overlap_{events[ordered[0]].event_id}"
        for rank, idx in enumerate(ordered):
            ev = events[idx]
            usage = "DEV" if rank == 0 and ev.model_usage == "DEV" else "EXCLUDED_DEV_OVERLAP"
            label = ev.event_label if rank == 0 else "LABEL_CONFLICTED"
            notes = ev.notes
            if rank != 0:
                notes = notes + ("observation_window_overlaps_earlier_authority",)
            out.append(
                CanonicalEvent(
                    event_id=ev.event_id,
                    observation_start_ms=ev.observation_start_ms,
                    observation_end_ms=ev.observation_end_ms,
                    warmup_start_ms=ev.warmup_start_ms,
                    operational_side=ev.operational_side,
                    registered_level=ev.registered_level,
                    breakout_time_ms=ev.breakout_time_ms,
                    invalidation_time_ms=ev.invalidation_time_ms,
                    evaluation_end_ms=ev.evaluation_end_ms,
                    event_label=label,
                    source_hash=ev.source_hash,
                    overlap_group=group_id,
                    model_usage="EXCLUDED_DEV_OVERLAP" if label == "LABEL_CONFLICTED" else usage,
                    notes=notes,
                    parent_market_move_id=ev.parent_market_move_id,
                    event_cluster_id=ev.event_cluster_id,
                    overlap_with_evaluation_window=ev.overlap_with_evaluation_window,
                    embargo_end_ms=ev.embargo_end_ms,
                    split=ev.split,
                )
            )
    return out
