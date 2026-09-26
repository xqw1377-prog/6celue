"""Frozen one-per-cluster stratified sample. Development evidence only."""
from __future__ import annotations

import hashlib
import json
from random import Random
from typing import Any

from engine.three_early_shadow.p36_schema import CanonicalEvent
from engine.three_early_shadow.p36a_independence import (
    SIGNED_BUCKETS,
    cluster_representative,
    group_clusters,
    signed_bucket,
)

SAMPLE_ALGORITHM = "stratified_one_per_cluster_v1"
SAMPLE_SEED = 20260911
BUCKET_CAPS = {
    "TREND_UP": 8,
    "TREND_DOWN": 8,
    "FALSE_BREAK_UP": 8,
    "FALSE_BREAK_DOWN": 8,
    "PULLBACK_CONTINUATION_UP": 8,
    "PULLBACK_CONTINUATION_DOWN": 8,
    "CHOP": 8,
    "SIPHON": 5,
}


def _input_hash(cluster_ids: list[str], *, seed: int, algorithm: str) -> str:
    payload = {"algorithm": algorithm, "seed": seed, "cluster_ids": sorted(cluster_ids)}
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def sample_clusters(
    events: list[CanonicalEvent],
    *,
    seed: int = SAMPLE_SEED,
    algorithm: str = SAMPLE_ALGORITHM,
    caps: dict[str, int] | None = None,
    allowed_splits: tuple[str, ...] = ("DEV_TRAIN", "DEV_VAL"),
) -> dict[str, Any]:
    caps = dict(caps or BUCKET_CAPS)
    groups = group_clusters(events)
    by_bucket: dict[str, list[tuple[str, CanonicalEvent]]] = {k: [] for k in SIGNED_BUCKETS}
    for cid, members in groups.items():
        rep = cluster_representative(members)
        if allowed_splits and rep.split not in allowed_splits:
            continue
        bucket = signed_bucket(rep)
        if not bucket:
            continue
        by_bucket[bucket].append((cid, rep))
    rng = Random(seed)
    selected: list[CanonicalEvent] = []
    taken_clusters: set[str] = set()
    for bucket in SIGNED_BUCKETS:
        pool = list(by_bucket[bucket])
        pool.sort(key=lambda item: (item[1].source_hash, item[0]))
        rng.shuffle(pool)
        cap = int(caps.get(bucket, 0))
        for cid, rep in pool[:cap]:
            if cid in taken_clusters:
                continue
            taken_clusters.add(cid)
            selected.append(rep)
    selected.sort(key=lambda e: (e.observation_start_ms, e.event_id))
    return {
        "algorithm": algorithm,
        "seed": seed,
        "bucket_caps": caps,
        "input_hash": _input_hash(list(groups.keys()), seed=seed, algorithm=algorithm),
        "sample_event_ids": [e.event_id for e in selected],
        "sample_cluster_ids": [e.event_cluster_id for e in selected],
        "n_selected": len(selected),
        "per_bucket": {
            bucket: sum(1 for e in selected if signed_bucket(e) == bucket)
            for bucket in SIGNED_BUCKETS
        },
        "max_one_per_cluster": len(selected) == len(set(e.event_cluster_id for e in selected)),
        "events": selected,
    }
