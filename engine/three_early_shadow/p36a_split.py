"""Group-level split with evaluation-window purge and embargo.

Same event_cluster_id may enter only one split. Formal OOS is not created here.
"""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p36_schema import CanonicalEvent, replace_event
from engine.three_early_shadow.p36a_independence import (
    FOUR_H_MS,
    cluster_representative,
    evaluation_interval,
    group_clusters,
)

SPLIT_TRAIN = "DEV_TRAIN"
SPLIT_VAL = "DEV_VAL"
SPLIT_PURGED = "DEV_PURGED"


def split_cut_ms(span_start_ms: int, span_end_ms: int, train_fraction: float) -> int:
    return int(span_start_ms + (span_end_ms - span_start_ms) * float(train_fraction))


def assign_cluster_splits(
    events: list[CanonicalEvent],
    *,
    span_start_ms: int,
    span_end_ms: int,
    train_fraction: float = 0.70,
    max_evaluation_window_ms: int = FOUR_H_MS,
) -> list[CanonicalEvent]:
    cut = split_cut_ms(span_start_ms, span_end_ms, train_fraction)
    embargo_start = cut + int(max_evaluation_window_ms)
    groups = group_clusters(events)
    split_by_cluster: dict[str, str] = {}
    for cid, members in groups.items():
        start = min(e.observation_start_ms for e in members)
        embargo = max(int(e.embargo_end_ms or e.evaluation_end_ms) for e in members)
        if embargo <= cut:
            split_by_cluster[cid] = SPLIT_TRAIN
        elif start >= embargo_start:
            split_by_cluster[cid] = SPLIT_VAL
        else:
            split_by_cluster[cid] = SPLIT_PURGED
    return [
        replace_event(ev, split=split_by_cluster[ev.event_cluster_id or ev.event_id])
        for ev in events
    ]


def cross_split_leakage(events: list[CanonicalEvent]) -> dict[str, Any]:
    groups = group_clusters(events)
    mixed = 0
    for members in groups.values():
        splits = {e.split for e in members}
        if len(splits) > 1:
            mixed += 1
    train = [e for e in events if e.split == SPLIT_TRAIN]
    val = [e for e in events if e.split == SPLIT_VAL]
    path_leak = 0
    for t in train:
        t_s, t_e = evaluation_interval(t)
        for v in val:
            if t_s < v.observation_end_ms and v.observation_start_ms < t_e:
                path_leak += 1
                break
    cluster_ids_train = {e.event_cluster_id for e in train}
    cluster_ids_val = {e.event_cluster_id for e in val}
    shared_ids = cluster_ids_train & cluster_ids_val
    return {
        "mixed_cluster_splits": mixed,
        "shared_cluster_ids": len(shared_ids),
        "train_eval_overlaps_val_observation": path_leak,
        "cross_split_leakage": mixed + len(shared_ids) + path_leak,
    }


def split_summary(events: list[CanonicalEvent]) -> dict[str, Any]:
    groups = group_clusters(events)
    by_split: dict[str, int] = {SPLIT_TRAIN: 0, SPLIT_VAL: 0, SPLIT_PURGED: 0}
    for members in groups.values():
        name = cluster_representative(members).split
        by_split[name] = by_split.get(name, 0) + 1
    return {
        "clusters_by_split": by_split,
        "events_by_split": {
            name: sum(1 for e in events if e.split == name)
            for name in (SPLIT_TRAIN, SPLIT_VAL, SPLIT_PURGED)
        },
    }
