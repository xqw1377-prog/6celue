"""Canonical P3.6 event identity. Labels only; no engine parameter changes."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

MODEL_USAGE = ("DEV", "REGRESSION", "EXCLUDED_DEV_OVERLAP")
# HOLD_OOS is retired: those windows were scanned and identified as conflicts.
HOLD_OOS_RETIRED = "HOLD_OOS"
EXCLUDED_DEV_OVERLAP = "EXCLUDED_DEV_OVERLAP"
SIDES = ("UP", "DOWN", "NONE")
EVENT_LABELS = (
    "TREND",
    "FALSE_BREAK",
    "CHOP",
    "UNTRIGGERED",
    "SIPHON",
    "PULLBACK_CONTINUATION",
    "LABEL_QUALITY_FAIL",
    "LABEL_CONFLICTED",
)
LABEL_ORDER = (
    "register_structure",
    "same_side_runtime_breakout",
    "future_window_continuation_or_false_break",
)


@dataclass(frozen=True)
class CanonicalEvent:
    event_id: str
    observation_start_ms: int
    observation_end_ms: int
    warmup_start_ms: int
    operational_side: str
    registered_level: float | None
    breakout_time_ms: int | None
    invalidation_time_ms: int | None
    evaluation_end_ms: int
    event_label: str
    source_hash: str
    overlap_group: str | None
    model_usage: str
    notes: tuple[str, ...] = ()
    parent_market_move_id: str | None = None
    event_cluster_id: str | None = None
    overlap_with_evaluation_window: bool = False
    embargo_end_ms: int | None = None
    split: str = ""
    macro_regime_id: str | None = None
    entry_episode_id: str | None = None
    episode_parent_regime_id: str | None = None
    reset_event: str | None = None
    reset_observed_at: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


ENTRY_RESET_EVENTS = (
    "confirmed_pullback",
    "confirmed_compression",
    "confirmed_chop",
    "new_registered_structure",
)

MACRO_COVERAGE_GATES = {
    "TREND_UP": 10,
    "TREND_DOWN": 10,
}


def replace_event(event: CanonicalEvent, **kwargs: Any) -> CanonicalEvent:
    data = event.to_dict()
    data.update(kwargs)
    return CanonicalEvent(**data)


COVERAGE_GATES = {
    "TREND_UP": 10,
    "TREND_DOWN": 10,
    "FALSE_BREAK": 10,
    "CHOP_OR_UNTRIGGERED": 10,
    "SIPHON": 5,
    "PULLBACK_CONTINUATION_UP": 5,
    "PULLBACK_CONTINUATION_DOWN": 5,
}

LEGACY_P35_OVERLAP_GROUPS = {
    "SEP09_AM": ("UNTRIGGERED_FLAT", "SLOW_RALLY", "FALSE_BREAKOUT_UP"),
    "SEP08_AM": ("TRUE_TREND_UP_WINDOW", "SLOW_DROP"),
    "SEP08_EARLY_AFTERNOON": ("SHARP_RALLY", "BTC_SIPHON", "PULLBACK_CONTINUATION_DOWN"),
    "SEP07_NOON": ("CHOP", "FALSE_BREAK_DOWN"),
}

LEGACY_LABEL_QUALITY_FAIL = (
    "TRUE_TREND_UP_WINDOW",
    "SHARP_RALLY",
    "PULLBACK_CONTINUATION_DOWN",
)
