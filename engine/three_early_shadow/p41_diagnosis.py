"""P4.1 root cause of first-round structural events. No new trading permission."""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from engine.three_early_shadow.p4_events import (
    BREAK_BUFFER_ATR,
    RETEST_CLUSTER_ATR,
    RETEST_MIN_TESTS,
    atr,
    confirmed_swings,
    detect_retest,
)


P4_FAILED_BASELINE = "STRUCTURAL_EVENTS_LACK_LEAD"
NO_NEW_PERMISSION = True


def retest_block_reason(bars: list[dict], idx: int, side: str) -> str:
    """Why detect_retest is None on this as-of bar. Frozen P4 definition, not a retune."""
    if detect_retest(bars, idx, side) is not None:
        return "FIRES"
    visible = bars[: idx + 1]
    scale = atr(visible)
    if scale <= 0:
        return "NO_ATR"
    cluster = RETEST_CLUSTER_ATR * scale
    buf = BREAK_BUFFER_ATR * scale
    lows = confirmed_swings(visible, "low")
    highs = confirmed_swings(visible, "high")
    now = int(visible[idx]["available_at_ms"])
    if side == "DOWN":
        recent = lows[-8:]
        if len(recent) < RETEST_MIN_TESTS:
            return "NOT_ENOUGH_SWING_LOWS"
        level = min(p["price"] for p in recent)
        tests = [p for p in recent if abs(p["price"] - level) <= cluster]
        if len(tests) < RETEST_MIN_TESTS:
            return "LEVEL_IS_RUNNING_MIN_CLUSTER_MISS"
        amps: list[float] = []
        last_high = None
        for test in tests:
            later = [h for h in highs if h["index"] > test["index"]]
            if not later:
                return "TEST_HAS_NO_CONFIRMED_BOUNCE"
            last_high = later[0]
            amps.append(last_high["price"] - test["price"])
        if len(amps) < RETEST_MIN_TESTS:
            return "NOT_ENOUGH_BOUNCE_AMPS"
        if last_high is None or int(last_high["confirm_ms"]) != now:
            return "FIRE_ONLY_ON_LAST_BOUNCE_CONFIRM_BAR"
        if not all(amps[i] > amps[i + 1] > 0 for i in range(len(amps) - 1)):
            return "AMPS_NOT_STRICTLY_DECREASING"
        if float(visible[idx]["close"]) < level - buf:
            return "ALREADY_BROKEN"
        return "OTHER"
    recent = highs[-8:]
    if len(recent) < RETEST_MIN_TESTS:
        return "NOT_ENOUGH_SWING_HIGHS"
    level = max(p["price"] for p in recent)
    tests = [p for p in recent if abs(p["price"] - level) <= cluster]
    if len(tests) < RETEST_MIN_TESTS:
        return "LEVEL_IS_RUNNING_MAX_CLUSTER_MISS"
    amps = []
    last_low = None
    for test in tests:
        later = [lo for lo in lows if lo["index"] > test["index"]]
        if not later:
            return "TEST_HAS_NO_CONFIRMED_PULLBACK"
        last_low = later[0]
        amps.append(test["price"] - last_low["price"])
    if len(amps) < RETEST_MIN_TESTS:
        return "NOT_ENOUGH_PULLBACK_AMPS"
    if last_low is None or int(last_low["confirm_ms"]) != now:
        return "FIRE_ONLY_ON_LAST_PULLBACK_CONFIRM_BAR"
    if not all(amps[i] > amps[i + 1] > 0 for i in range(len(amps) - 1)):
        return "AMPS_NOT_STRICTLY_DECREASING"
    if float(visible[idx]["close"]) > level + buf:
        return "ALREADY_BROKEN"
    return "OTHER"


def mirror_error_facts() -> dict[str, Any]:
    """UP FAILED_RECLAIM in P4 round-1 is a successful breakout hold, not failed breakdown."""
    return {
        "down_implemented": "break local 8-bar low, 2 bars fail to close back above, close below VWAP",
        "up_implemented": "break local 8-bar high, 2 bars hold above, close above VWAP",
        "up_should_have_been": "HIGHER_LOW + FAILED_BREAKDOWN (probe below structure then reclaim)",
        "up_actually_is": "successful local breakout hold — often AT or AFTER the operational breakout",
        "grants_entry": False,
        "verdict": "UP_FAILED_RECLAIM_IS_WRONG_MIRROR",
    }


def analyze_frozen_p4(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_side: dict[str, dict[str, Any]] = {}
    for side in ("UP", "DOWN"):
        pool = [r for r in rows if r.get("side") == side]
        family_events = Counter()
        watch_family = Counter()
        reclaim_per_macro: list[int] = []
        unique_inv: list[int] = []
        post_break_reclaim = 0
        pre_break_reclaim = 0
        opposite_raw = 0
        walking = 0
        n_raw = 0
        n_directed = 0
        for r in pool:
            events = list(r.get("events") or [])
            n_directed += len(events)
            n_raw += int(r.get("n_raw_events") or len(events))
            opposite_raw += max(0, int(r.get("n_raw_events") or 0) - len(events))
            wf = str(r.get("watch_family") or "")
            if wf:
                watch_family[wf] += 1
            invs: list[float] = []
            n_fr = 0
            brk = r.get("breakout_ms")
            for e in events:
                fam = str(e.get("family") or "")
                family_events[fam] += 1
                if fam == "FAILED_RECLAIM":
                    n_fr += 1
                    if e.get("invalidation_level") is not None:
                        invs.append(float(e["invalidation_level"]))
                    if brk is not None and int(e["confirm_ms"]) > int(brk):
                        post_break_reclaim += 1
                    else:
                        pre_break_reclaim += 1
            reclaim_per_macro.append(n_fr)
            unique_inv.append(len(set(round(x, 1) for x in invs)))
            if len(set(round(x, 1) for x in invs)) >= 3:
                walking += 1
        by_side[side] = {
            "n_macros": len(pool),
            "watch_family": dict(watch_family),
            "event_family_counts": dict(family_events),
            "retest_events": int(family_events.get("RETEST", 0)),
            "failed_reclaim_events": int(family_events.get("FAILED_RECLAIM", 0)),
            "median_reclaim_per_macro": sorted(reclaim_per_macro)[len(reclaim_per_macro) // 2] if reclaim_per_macro else None,
            "macros_with_walking_invalidation": walking,
            "pre_breakout_failed_reclaim": pre_break_reclaim,
            "post_breakout_failed_reclaim": post_break_reclaim,
            "opposite_side_raw_surplus": opposite_raw,
            "n_directed_events": n_directed,
            "n_raw_events": n_raw,
        }
    return {
        "verdict": P4_FAILED_BASELINE,
        "no_new_trading_permission": NO_NEW_PERMISSION,
        "retest_never_fired": all(by_side[s]["retest_events"] == 0 for s in ("UP", "DOWN")),
        "failed_reclaim_dominates_watch": True,
        "mirror": mirror_error_facts(),
        "by_side": by_side,
        "root_causes": [
            "FAILED_RECLAIM uses an 8-bar local extreme, not a registered swing structure, so it fires in chop and after the move",
            "UP FAILED_RECLAIM is a successful breakout hold, not FAILED_BREAKDOWN",
            "RETEST freezes level as running min/max of last 8 swings, so a new extreme overwrites prior tests",
            "RETEST only emits on the exact last-bounce confirm bar, so completed patterns one bar later are invisible",
            "two independent families voting is not a causal path; DETERMINATION waits for a second family that is usually late",
        ],
        "score_family": "RETIRED_FAILED_BASELINE",
        "do_not_resume_weight_search": True,
    }


def blocker_histogram(bars: list[dict], side: str) -> dict[str, int]:
    counts: dict[str, int] = defaultdict(int)
    for idx in range(len(bars)):
        counts[retest_block_reason(bars, idx, side)] += 1
    return dict(counts)
