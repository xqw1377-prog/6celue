"""P3.6B macro regime and entry episode layering on top of P3.6A clusters.

Macro Trend Regime: directional process (daily/4H). Entry Episode: release within macro.
Does not change labels, Build, Persistence, Arm, or Extension.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from engine.three_early_shadow.p36_schema import (
    ENTRY_RESET_EVENTS,
    CanonicalEvent,
    replace_event,
)
from engine.three_early_shadow.p36a_independence import LEVEL_REL_TOL, USABLE_LABELS

MS_PER_DAY = 24 * 60 * 60 * 1000
FOUR_H_MS = 4 * 60 * 60 * 1000
COMPRESSION_MAX_MS = 4 * 60 * 60 * 1000
TREND_PATH_LABELS = {"TREND", "PULLBACK_CONTINUATION"}
MACRO_END_LABELS = USABLE_LABELS


def _level_changed(a: CanonicalEvent, b: CanonicalEvent, rel_tol: float = LEVEL_REL_TOL) -> bool:
    if a.registered_level is None or b.registered_level is None:
        return False
    if a.operational_side != b.operational_side:
        return False
    denom = max(abs(float(a.registered_level)), abs(float(b.registered_level)), 1e-9)
    return abs(float(a.registered_level) - float(b.registered_level)) / denom > rel_tol


def classify_entry_reset(ev: CanonicalEvent) -> str | None:
    if ev.event_label == "PULLBACK_CONTINUATION":
        return "confirmed_pullback"
    if ev.event_label in {"CHOP", "UNTRIGGERED"}:
        dur = int(ev.observation_end_ms) - int(ev.observation_start_ms)
        if dur <= COMPRESSION_MAX_MS:
            return "confirmed_compression"
        return "confirmed_chop"
    return None


def is_macro_ending(ev: CanonicalEvent, side: str) -> bool:
    if ev.operational_side in {"UP", "DOWN"} and ev.operational_side != side:
        return ev.event_label in MACRO_END_LABELS
    return False


def events_between(
    events: list[CanonicalEvent],
    t0: int,
    t1: int,
) -> list[CanonicalEvent]:
    if t1 <= t0:
        return []
    return [
        ev for ev in events
        if t0 < ev.observation_end_ms and ev.observation_start_ms < t1
    ]


def macro_merge_reason(
    left: CanonicalEvent,
    right: CanonicalEvent,
    between: list[CanonicalEvent],
) -> str | None:
    side = left.operational_side
    for ev in between:
        if is_macro_ending(ev, side):
            return None
    for ev in between:
        reset = classify_entry_reset(ev)
        if reset:
            continue
        if (
            ev.event_label in TREND_PATH_LABELS
            and ev.operational_side == side
            and _level_changed(left, ev)
        ):
            continue
    if any(is_macro_ending(ev, side) for ev in between):
        return None
    if left.operational_side != right.operational_side:
        return None
    return "same_directional_process_no_macro_end"


def entry_reset_between(
    prev: CanonicalEvent,
    nxt: CanonicalEvent,
    between: list[CanonicalEvent],
) -> tuple[str | None, int | None]:
    for ev in between:
        reset = classify_entry_reset(ev)
        if reset:
            return reset, int(ev.observation_end_ms)
    if prev.event_label != "PULLBACK_CONTINUATION" and _level_changed(prev, nxt):
        return "new_registered_structure", int(nxt.observation_start_ms)
    return None, None


def _trend_path(events: list[CanonicalEvent]) -> list[CanonicalEvent]:
    return sorted(
        [
            ev for ev in events
            if ev.event_label in TREND_PATH_LABELS and ev.operational_side in {"UP", "DOWN"}
        ],
        key=lambda e: (e.observation_start_ms, e.event_id),
    )


def assign_hierarchy(events: list[CanonicalEvent]) -> tuple[list[CanonicalEvent], list[dict[str, Any]]]:
    if not events:
        return [], []
    ordered = sorted(events, key=lambda e: (e.observation_start_ms, e.event_id))
    trend_path = _trend_path(ordered)
    merge_edges: list[dict[str, Any]] = []
    macro_groups: list[list[CanonicalEvent]] = []
    if trend_path:
        current = [trend_path[0]]
        for nxt in trend_path[1:]:
            prev = current[-1]
            between = events_between(ordered, prev.observation_end_ms, nxt.observation_start_ms)
            reason = macro_merge_reason(prev, nxt, between)
            if reason:
                merge_edges.append({
                    "from_event_id": prev.event_id,
                    "to_event_id": nxt.event_id,
                    "reason": reason,
                    "between_event_ids": [ev.event_id for ev in between],
                })
                current.append(nxt)
            else:
                macro_groups.append(current)
                current = [nxt]
        macro_groups.append(current)

    macro_by_event: dict[str, str] = {}
    episode_by_event: dict[str, str] = {}
    reset_by_event: dict[str, tuple[str | None, int | None]] = {}
    macro_diagnostics: list[dict[str, Any]] = []

    for macro_idx, members in enumerate(macro_groups):
        rep = members[0]
        side = rep.operational_side
        macro_id = f"macro_{side}_{rep.event_id}"
        start_ms = min(e.observation_start_ms for e in members)
        end_ms = max(e.evaluation_end_ms for e in members)
        episodes: list[list[CanonicalEvent]] = []
        ep_edges: list[dict[str, Any]] = []
        if members:
            ep_current = [members[0]]
            for nxt in members[1:]:
                prev = ep_current[-1]
                between = events_between(ordered, prev.observation_end_ms, nxt.observation_start_ms)
                reset = classify_entry_reset(nxt)
                reset_at = int(nxt.observation_end_ms) if reset else None
                if not reset:
                    reset, reset_at = entry_reset_between(prev, nxt, between)
                if reset:
                    ep_edges.append({
                        "from_event_id": prev.event_id,
                        "to_event_id": nxt.event_id,
                        "reason": reset,
                        "reset_observed_at": reset_at,
                        "between_event_ids": [ev.event_id for ev in between],
                    })
                    episodes.append(ep_current)
                    ep_current = [nxt]
                    reset_by_event[nxt.event_id] = (reset, reset_at)
                else:
                    ep_current.append(nxt)
            episodes.append(ep_current)

        flags = Counter()
        candidate_splits = []
        for edge in ep_edges:
            flags[edge["reason"]] += 1
            candidate_splits.append({
                "reset_event": edge["reason"],
                "reset_observed_at": edge["reset_observed_at"],
                "from_event_id": edge["from_event_id"],
                "to_event_id": edge["to_event_id"],
            })
        between_all = events_between(ordered, start_ms, end_ms)
        for ev in between_all:
            reset = classify_entry_reset(ev)
            if reset:
                flags[reset] += 1

        four_h_bands = set()
        for ev in members:
            t = int(ev.breakout_time_ms or ev.observation_start_ms)
            four_h_bands.add(t // FOUR_H_MS)

        macro_edges = [e for e in merge_edges if e["to_event_id"] in {m.event_id for m in members}]
        macro_diagnostics.append({
            "macro_regime_id": macro_id,
            "side": side,
            "start_ms": start_ms,
            "end_ms": end_ms,
            "duration_days": round((end_ms - start_ms) / MS_PER_DAY, 2),
            "raw_trend_path_event_count": len(members),
            "entry_episode_count": len(episodes),
            "merge_edges": macro_edges,
            "episode_split_edges": ep_edges,
            "had_confirmed_pullback": bool(flags["confirmed_pullback"]),
            "had_confirmed_compression": bool(flags["confirmed_compression"]),
            "had_confirmed_chop": bool(flags["confirmed_chop"]),
            "had_new_registered_structure": bool(flags["new_registered_structure"]),
            "candidate_episode_splits": candidate_splits,
            "four_h_band_count": len(four_h_bands),
            "spans_multiple_4h_bands": len(four_h_bands) > 1,
            "spans_multiple_weeks": (end_ms - start_ms) > 7 * MS_PER_DAY,
        })

        for ep_idx, ep_members in enumerate(episodes):
            ep_rep = ep_members[0]
            episode_id = f"episode_{macro_id}_{ep_rep.event_id}"
            for ev in ep_members:
                macro_by_event[ev.event_id] = macro_id
                episode_by_event[ev.event_id] = episode_id
            for ev in between_all:
                if ev.observation_start_ms >= ep_members[0].observation_start_ms and (
                    ep_idx + 1 >= len(episodes)
                    or ev.observation_end_ms <= episodes[ep_idx + 1][0].observation_start_ms
                ):
                    macro_by_event.setdefault(ev.event_id, macro_id)
                    episode_by_event.setdefault(ev.event_id, episode_id)

    out: list[CanonicalEvent] = []
    for ev in ordered:
        mid = macro_by_event.get(ev.event_id)
        eid = episode_by_event.get(ev.event_id)
        reset, reset_at = reset_by_event.get(ev.event_id, (None, None))
        out.append(
            replace_event(
                ev,
                macro_regime_id=mid,
                entry_episode_id=eid,
                episode_parent_regime_id=mid if eid else None,
                reset_event=reset,
                reset_observed_at=reset_at,
            )
        )
    return out, macro_diagnostics


def macro_regime_report(events: list[CanonicalEvent]) -> dict[str, Any]:
    macros: dict[str, list[CanonicalEvent]] = defaultdict(list)
    episodes: dict[str, list[CanonicalEvent]] = defaultdict(list)
    for ev in events:
        if ev.macro_regime_id:
            macros[ev.macro_regime_id].append(ev)
        if ev.entry_episode_id:
            episodes[ev.entry_episode_id].append(ev)

    def _rep(members: list[CanonicalEvent]) -> CanonicalEvent:
        trends = [e for e in members if e.event_label == "TREND"]
        pool = trends or members
        return min(pool, key=lambda e: (e.observation_start_ms, e.event_id))

    macro_up = macro_down = 0
    for members in macros.values():
        rep = _rep(members)
        if rep.event_label == "TREND" and rep.operational_side == "UP":
            macro_up += 1
        elif rep.event_label == "TREND" and rep.operational_side == "DOWN":
            macro_down += 1

    episode_up = episode_down = 0
    for members in episodes.values():
        rep = _rep(members)
        if rep.operational_side == "UP":
            episode_up += 1
        elif rep.operational_side == "DOWN":
            episode_down += 1

    return {
        "macro_regime_count": len(macros),
        "entry_episode_count": len(episodes),
        "macro_trend_up": macro_up,
        "macro_trend_down": macro_down,
        "entry_episode_up": episode_up,
        "entry_episode_down": episode_down,
        "raw_trend_up": sum(1 for e in events if e.event_label == "TREND" and e.operational_side == "UP"),
        "raw_trend_down": sum(1 for e in events if e.event_label == "TREND" and e.operational_side == "DOWN"),
    }
