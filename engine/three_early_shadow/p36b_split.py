"""P3.6B split: macro regime and P3.6A cluster must not cross splits."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p36_schema import CanonicalEvent, replace_event
from engine.three_early_shadow.p36a_independence import FOUR_H_MS, evaluation_interval
from engine.three_early_shadow.p36a_split import (
    SPLIT_PURGED,
    SPLIT_TRAIN,
    SPLIT_VAL,
    split_cut_ms,
)


def _group_key(ev: CanonicalEvent) -> str:
    if ev.macro_regime_id:
        return f"macro:{ev.macro_regime_id}"
    return f"cluster:{ev.event_cluster_id or ev.event_id}"


def assign_macro_splits(
    events: list[CanonicalEvent],
    *,
    span_start_ms: int,
    span_end_ms: int,
    train_fraction: float = 0.70,
    max_evaluation_window_ms: int = FOUR_H_MS,
) -> list[CanonicalEvent]:
    cut = split_cut_ms(span_start_ms, span_end_ms, train_fraction)
    embargo_start = cut + int(max_evaluation_window_ms)
    groups: dict[str, list[CanonicalEvent]] = {}
    for ev in events:
        groups.setdefault(_group_key(ev), []).append(ev)
    split_by_key: dict[str, str] = {}
    for key, members in groups.items():
        start = min(e.observation_start_ms for e in members)
        embargo = max(int(e.embargo_end_ms or e.evaluation_end_ms) for e in members)
        if embargo <= cut:
            split_by_key[key] = SPLIT_TRAIN
        elif start >= embargo_start:
            split_by_key[key] = SPLIT_VAL
        else:
            split_by_key[key] = SPLIT_PURGED
    return [replace_event(ev, split=split_by_key[_group_key(ev)]) for ev in events]


def macro_cross_split_leakage(events: list[CanonicalEvent]) -> dict[str, Any]:
    groups: dict[str, list[CanonicalEvent]] = {}
    for ev in events:
        groups.setdefault(_group_key(ev), []).append(ev)
    mixed = sum(1 for members in groups.values() if len({e.split for e in members}) > 1)
    train = [e for e in events if e.split == SPLIT_TRAIN]
    val = [e for e in events if e.split == SPLIT_VAL]
    path_leak = 0
    for t in train:
        t_s, t_e = evaluation_interval(t)
        for v in val:
            if t_s < v.observation_end_ms and v.observation_start_ms < t_e:
                path_leak += 1
                break
    macro_train = {e.macro_regime_id for e in train if e.macro_regime_id}
    macro_val = {e.macro_regime_id for e in val if e.macro_regime_id}
    shared_macro = macro_train & macro_val
    cluster_train = {e.event_cluster_id for e in train}
    cluster_val = {e.event_cluster_id for e in val}
    shared_cluster = cluster_train & cluster_val
    return {
        "mixed_group_splits": mixed,
        "shared_macro_regime_ids": len(shared_macro),
        "shared_event_cluster_ids": len(shared_cluster),
        "train_eval_overlaps_val_observation": path_leak,
        "cross_split_leakage": mixed + len(shared_macro) + len(shared_cluster) + path_leak,
    }
