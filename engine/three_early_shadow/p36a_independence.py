"""P3.6A independence: cluster by observation, evaluation, level lineage, parent move.

Keep every raw event. Coverage, sampling, and split use event_cluster_id.
Does not change labels, Build, Persistence, Arm, or Extension.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from statistics import median
from typing import Any

from engine.three_early_shadow.p36_schema import CanonicalEvent, replace_event

FOUR_H_MS = 4 * 60 * 60 * 1000
LEVEL_REL_TOL = 0.001
USABLE_LABELS = {
    "TREND",
    "FALSE_BREAK",
    "CHOP",
    "UNTRIGGERED",
    "SIPHON",
    "PULLBACK_CONTINUATION",
}
SIGNED_BUCKETS = (
    "TREND_UP",
    "TREND_DOWN",
    "FALSE_BREAK_UP",
    "FALSE_BREAK_DOWN",
    "PULLBACK_CONTINUATION_UP",
    "PULLBACK_CONTINUATION_DOWN",
    "CHOP",
    "SIPHON",
)


def evaluation_interval(event: CanonicalEvent) -> tuple[int, int]:
    start = int(event.breakout_time_ms or event.observation_end_ms)
    end = max(int(event.evaluation_end_ms), start)
    return start, end


def observation_overlap(a: CanonicalEvent, b: CanonicalEvent) -> bool:
    return a.observation_start_ms < b.observation_end_ms and b.observation_start_ms < a.observation_end_ms


def interval_overlap(a0: int, a1: int, b0: int, b1: int) -> bool:
    return a0 < b1 and b0 < a1


def observation_in_evaluation(a: CanonicalEvent, b: CanonicalEvent) -> bool:
    eval_s, eval_e = evaluation_interval(b)
    return interval_overlap(a.observation_start_ms, a.observation_end_ms, eval_s, eval_e)


def evaluation_share_path(a: CanonicalEvent, b: CanonicalEvent) -> bool:
    a_s, a_e = evaluation_interval(a)
    b_s, b_e = evaluation_interval(b)
    if a_e <= a_s or b_e <= b_s:
        return False
    return interval_overlap(a_s, a_e, b_s, b_e)


def same_level_lineage(a: CanonicalEvent, b: CanonicalEvent, rel_tol: float = LEVEL_REL_TOL) -> bool:
    if a.registered_level is None or b.registered_level is None:
        return False
    if a.operational_side != b.operational_side or a.operational_side == "NONE":
        return False
    denom = max(abs(float(a.registered_level)), abs(float(b.registered_level)), 1e-9)
    return abs(float(a.registered_level) - float(b.registered_level)) / denom <= rel_tol


def signed_bucket(event: CanonicalEvent) -> str | None:
    label = event.event_label
    side = event.operational_side
    if label == "TREND" and side == "UP":
        return "TREND_UP"
    if label == "TREND" and side == "DOWN":
        return "TREND_DOWN"
    if label == "FALSE_BREAK" and side == "UP":
        return "FALSE_BREAK_UP"
    if label == "FALSE_BREAK" and side == "DOWN":
        return "FALSE_BREAK_DOWN"
    if label == "PULLBACK_CONTINUATION" and side == "UP":
        return "PULLBACK_CONTINUATION_UP"
    if label == "PULLBACK_CONTINUATION" and side == "DOWN":
        return "PULLBACK_CONTINUATION_DOWN"
    if label in {"CHOP", "UNTRIGGERED"}:
        return "CHOP"
    if label == "SIPHON":
        return "SIPHON"
    return None


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, i: int, j: int) -> None:
        ri, rj = self.find(i), self.find(j)
        if ri != rj:
            self.parent[rj] = ri


def _reset_between(a: CanonicalEvent, b: CanonicalEvent, resets: list[CanonicalEvent]) -> bool:
    t0 = min(a.observation_end_ms, b.observation_end_ms)
    t1 = max(a.observation_start_ms, b.observation_start_ms)
    if t1 <= t0:
        return False
    for ev in resets:
        if ev.event_id in {a.event_id, b.event_id}:
            continue
        if t0 < ev.observation_end_ms and ev.observation_start_ms < t1:
            return True
    return False


def _reset_events(events: list[CanonicalEvent], side: str) -> list[CanonicalEvent]:
    out = []
    for ev in events:
        if ev.event_label in {"CHOP", "UNTRIGGERED"}:
            out.append(ev)
        elif ev.operational_side not in {side, "NONE", ""} and ev.event_label in USABLE_LABELS:
            out.append(ev)
    return out


def _level_bucket(level: float, rel_tol: float) -> int:
    step = max(abs(float(level)) * rel_tol, 1e-12)
    return int(round(float(level) / step))


def cluster_events(events: list[CanonicalEvent], *, rel_tol: float = LEVEL_REL_TOL) -> list[CanonicalEvent]:
    n = len(events)
    if n == 0:
        return []
    cluster_uf = _UnionFind(n)
    parent_uf = _UnionFind(n)
    eval_hit = [False] * n
    resets_by_side = {
        "UP": _reset_events(events, "UP"),
        "DOWN": _reset_events(events, "DOWN"),
    }
    order = sorted(range(n), key=lambda i: events[i].observation_start_ms)
    for pos, i in enumerate(order):
        left = events[i]
        _, left_eval_e = evaluation_interval(left)
        left_break = int(left.breakout_time_ms or left.observation_end_ms)
        limit = max(left.observation_end_ms, left_eval_e, left_break + FOUR_H_MS)
        for nxt in range(pos + 1, n):
            j = order[nxt]
            right = events[j]
            if right.observation_start_ms >= limit:
                break
            left_in_right_eval = observation_in_evaluation(left, right)
            right_in_left_eval = observation_in_evaluation(right, left)
            if left_in_right_eval or right_in_left_eval:
                eval_hit[i] = True
                eval_hit[j] = True
            obs = observation_overlap(left, right)
            eval_overlap = evaluation_share_path(left, right)
            if obs or left_in_right_eval or right_in_left_eval or eval_overlap:
                cluster_uf.union(i, j)
                parent_uf.union(i, j)
                continue
            same_side = (
                left.operational_side == right.operational_side
                and left.operational_side in {"UP", "DOWN"}
            )
            if not same_side:
                continue
            tb = int(right.breakout_time_ms or right.observation_end_ms)
            if abs(left_break - tb) <= FOUR_H_MS:
                if not _reset_between(left, right, resets_by_side[left.operational_side]):
                    parent_uf.union(i, j)
                    cluster_uf.union(i, j)

    buckets: dict[tuple[str, int], list[int]] = defaultdict(list)
    for i, ev in enumerate(events):
        if ev.registered_level is None or ev.operational_side not in {"UP", "DOWN"}:
            continue
        buckets[(ev.operational_side, _level_bucket(float(ev.registered_level), rel_tol))].append(i)
    for idxs in buckets.values():
        idxs.sort(key=lambda i: events[i].observation_start_ms)
        for a, b in zip(idxs, idxs[1:]):
            left, right = events[a], events[b]
            if not same_level_lineage(left, right, rel_tol=rel_tol):
                continue
            if _reset_between(left, right, resets_by_side[left.operational_side]):
                continue
            cluster_uf.union(a, b)
            parent_uf.union(a, b)

    cluster_members: dict[int, list[int]] = defaultdict(list)
    parent_members: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        cluster_members[cluster_uf.find(i)].append(i)
        parent_members[parent_uf.find(i)].append(i)

    cluster_id_by_root: dict[int, str] = {}
    parent_id_by_root: dict[int, str] = {}
    for root, members in cluster_members.items():
        authority = min(
            members,
            key=lambda i: (events[i].breakout_time_ms or events[i].observation_start_ms, events[i].event_id),
        )
        cluster_id_by_root[root] = f"cluster_{events[authority].event_id}"
    for root, members in parent_members.items():
        authority = min(
            members,
            key=lambda i: (events[i].breakout_time_ms or events[i].observation_start_ms, events[i].event_id),
        )
        parent_id_by_root[root] = f"parent_{events[authority].event_id}"

    embargo_by_cluster: dict[str, int] = {}
    for root, members in cluster_members.items():
        cid = cluster_id_by_root[root]
        embargo_by_cluster[cid] = max(events[i].evaluation_end_ms for i in members)

    out: list[CanonicalEvent] = []
    for i, ev in enumerate(events):
        cid = cluster_id_by_root[cluster_uf.find(i)]
        pid = parent_id_by_root[parent_uf.find(i)]
        notes = ev.notes
        if eval_hit[i] and "observation_intersects_other_evaluation" not in notes:
            notes = notes + ("observation_intersects_other_evaluation",)
        out.append(
            replace_event(
                ev,
                event_cluster_id=cid,
                parent_market_move_id=pid,
                overlap_with_evaluation_window=bool(eval_hit[i]),
                embargo_end_ms=embargo_by_cluster[cid],
            )
        )
    return out


def cluster_representative(members: list[CanonicalEvent]) -> CanonicalEvent:
    usable = [e for e in members if e.event_label in USABLE_LABELS]
    pool = usable or members
    return min(pool, key=lambda e: (e.breakout_time_ms or e.observation_start_ms, e.event_id))


def group_clusters(events: list[CanonicalEvent]) -> dict[str, list[CanonicalEvent]]:
    groups: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for ev in events:
        cid = ev.event_cluster_id or ev.event_id
        groups[cid].append(ev)
    return dict(groups)


def independence_report(events: list[CanonicalEvent]) -> dict[str, Any]:
    groups = group_clusters(events)
    sizes = [len(v) for v in groups.values()]
    reps = {cid: cluster_representative(members) for cid, members in groups.items()}
    raw_by_bucket: Counter[str] = Counter()
    cluster_by_bucket: Counter[str] = Counter()
    raw_by_side: Counter[str] = Counter()
    cluster_by_side: Counter[str] = Counter()
    for ev in events:
        raw_by_side[ev.operational_side] += 1
        bucket = signed_bucket(ev)
        if bucket:
            raw_by_bucket[bucket] += 1
    for ev in reps.values():
        cluster_by_side[ev.operational_side] += 1
        bucket = signed_bucket(ev)
        if bucket:
            cluster_by_bucket[bucket] += 1
    gate_counts = {
        "TREND_UP": cluster_by_bucket.get("TREND_UP", 0),
        "TREND_DOWN": cluster_by_bucket.get("TREND_DOWN", 0),
        "FALSE_BREAK": cluster_by_bucket.get("FALSE_BREAK_UP", 0) + cluster_by_bucket.get("FALSE_BREAK_DOWN", 0),
        "CHOP_OR_UNTRIGGERED": cluster_by_bucket.get("CHOP", 0),
        "SIPHON": cluster_by_bucket.get("SIPHON", 0),
        "PULLBACK_CONTINUATION_UP": cluster_by_bucket.get("PULLBACK_CONTINUATION_UP", 0),
        "PULLBACK_CONTINUATION_DOWN": cluster_by_bucket.get("PULLBACK_CONTINUATION_DOWN", 0),
    }
    return {
        "raw_event_count": len(events),
        "independent_cluster_count": len(groups),
        "parent_market_move_count": len({e.parent_market_move_id for e in events}),
        "effective_sample_count": sum(1 for ev in reps.values() if signed_bucket(ev)),
        "median_events_per_cluster": float(median(sizes)) if sizes else 0.0,
        "largest_cluster_size": max(sizes) if sizes else 0,
        "raw_by_signed_bucket": {k: raw_by_bucket.get(k, 0) for k in SIGNED_BUCKETS},
        "cluster_by_signed_bucket": {k: cluster_by_bucket.get(k, 0) for k in SIGNED_BUCKETS},
        "raw_by_side": dict(raw_by_side),
        "cluster_by_side": dict(cluster_by_side),
        "independence_gate_counts": gate_counts,
        "overlap_with_evaluation_window_count": sum(1 for e in events if e.overlap_with_evaluation_window),
    }
