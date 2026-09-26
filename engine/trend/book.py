"""TREND_BOOK: one row per event, independent of MR trades.jsonl."""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from engine.trend.capital import TrendLeg
from engine.trend.mandate import TrendMandate


@dataclass
class TrendBookEvent:
    trend_event_id: str
    direction: str
    initial_level: str
    level_history: list[str] = field(default_factory=list)
    selected_symbols: list[str] = field(default_factory=list)
    rank_score: dict[str, float] = field(default_factory=dict)
    capital_stage: str = ""
    stages_done: list[str] = field(default_factory=list)
    intents: list[str] = field(default_factory=list)
    protection_status: dict[str, str] = field(default_factory=dict)
    add_history: list[str] = field(default_factory=list)
    lifecycle: str = "ARMED"
    exit_reason: str = ""
    realized_pnl: float = 0.0
    evidence_snapshot: dict[str, Any] = field(default_factory=dict)
    opened_at: float = 0.0
    closed_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "TrendBookEvent":
        d = d or {}
        return cls(
            trend_event_id=str(d.get("trend_event_id") or ""),
            direction=str(d.get("direction") or ""),
            initial_level=str(d.get("initial_level") or ""),
            level_history=list(d.get("level_history") or []),
            selected_symbols=list(d.get("selected_symbols") or []),
            rank_score={str(k): float(v) for k, v in (d.get("rank_score") or {}).items()},
            capital_stage=str(d.get("capital_stage") or ""),
            stages_done=list(d.get("stages_done") or []),
            intents=list(d.get("intents") or []),
            protection_status=dict(d.get("protection_status") or {}),
            add_history=list(d.get("add_history") or []),
            lifecycle=str(d.get("lifecycle") or "ARMED"),
            exit_reason=str(d.get("exit_reason") or ""),
            realized_pnl=float(d.get("realized_pnl") or 0.0),
            evidence_snapshot=dict(d.get("evidence_snapshot") or {}),
            opened_at=float(d.get("opened_at") or 0.0),
            closed_at=float(d.get("closed_at") or 0.0),
        )


class TrendPerformanceBook:
    def __init__(self) -> None:
        self.events: dict[str, TrendBookEvent] = {}

    def open_event(self, mandate: TrendMandate) -> TrendBookEvent:
        eid = mandate.trend_event_id
        cur = self.events.get(eid)
        if cur is not None:
            return cur
        row = TrendBookEvent(
            trend_event_id=eid,
            direction=mandate.direction,
            initial_level=mandate.trend_level,
            level_history=[mandate.trend_level],
            evidence_snapshot=dict(mandate.evidence_snapshot or {}),
            opened_at=time.time(),
            lifecycle="ARMED",
        )
        self.events[eid] = row
        return row

    def get(self, event_id: str) -> TrendBookEvent | None:
        return self.events.get(str(event_id or ""))

    def mark_stage(self, event_id: str, stage: str, legs: list[TrendLeg]) -> None:
        row = self.events.get(event_id)
        if row is None:
            return
        if stage not in row.stages_done:
            row.stages_done.append(stage)
        row.capital_stage = stage
        for lg in legs:
            if lg.symbol not in row.selected_symbols:
                row.selected_symbols.append(lg.symbol)
            row.rank_score[lg.symbol] = lg.score

    def mark_intent(self, event_id: str, signal_id: str) -> None:
        row = self.events.get(event_id)
        if row is None:
            return
        if signal_id not in row.intents:
            row.intents.append(signal_id)

    def already_intent(self, event_id: str, signal_id: str) -> bool:
        row = self.events.get(event_id)
        return bool(row and signal_id in row.intents)

    def stage_done(self, event_id: str, stage: str) -> bool:
        row = self.events.get(event_id)
        return bool(row and stage in row.stages_done)

    def set_lifecycle(self, event_id: str, state: str, *, exit_reason: str = "") -> None:
        row = self.events.get(event_id)
        if row is None:
            return
        row.lifecycle = state
        if exit_reason:
            row.exit_reason = exit_reason
        if state == "CLOSED":
            row.closed_at = time.time()

    def to_persist(self) -> dict[str, Any]:
        return {k: v.to_dict() for k, v in self.events.items()}

    def load_persist(self, d: dict[str, Any] | None) -> None:
        self.events = {
            str(k): TrendBookEvent.from_dict(v) for k, v in (d or {}).items()
        }

    def append_jsonl(self, state_dir: Path | None, event_id: str) -> None:
        if state_dir is None:
            return
        row = self.events.get(event_id)
        if row is None:
            return
        path = Path(state_dir) / "trend_book.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row.to_dict(), ensure_ascii=False) + "\n")
