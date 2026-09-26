"""P2 causal daily/4H pressure ledger.

This module is diagnostic-only. It does not emit regime, entry permission,
risk tier, order intent, or CHASE_BLOCK. Historical files without observed
arrival timestamps must use ``DELAY_ASSUMPTION_REPLAY`` explicitly.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass
from typing import Any, Iterable

P2_VERSION = "three-early-pressure-p2-20260911"
PRESSURE_ALGO_VERSION = "diagnostic-pressure-v1-unregistered"
REPLAY_EXACT_ARRIVAL = "EXACT_ARRIVAL_REPLAY"
REPLAY_DELAY_ASSUMPTION = "DELAY_ASSUMPTION_REPLAY"

TF_4H = "4h"
TF_1D = "1d"
TF_MS = {TF_4H: 4 * 60 * 60 * 1000, TF_1D: 24 * 60 * 60 * 1000}
EXPECTED_3M_BARS = {TF_4H: 80, TF_1D: 480}
BAR_3M_MS = 3 * 60 * 1000


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _hash(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class TimedBar:
    """One source 3m bar with separate market and observation clocks."""

    open_time_ms: int
    close_time_ms: int
    arrival_time_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    arrival_mode: str = REPLAY_DELAY_ASSUMPTION
    source: str = "BINANCE_UM_BTCUSDT_3M"

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> "TimedBar":
        return cls(
            open_time_ms=int(row.get("open_time_ms") or row.get("timestamp") or 0),
            close_time_ms=int(row.get("close_time_ms") or row.get("close_time") or 0),
            arrival_time_ms=int(row.get("arrival_time_ms") or 0),
            open=_finite(row.get("open")),
            high=_finite(row.get("high")),
            low=_finite(row.get("low")),
            close=_finite(row.get("close")),
            volume=max(0.0, _finite(row.get("volume"))),
            arrival_mode=str(row.get("arrival_mode") or REPLAY_DELAY_ASSUMPTION),
            source=str(row.get("source") or "BINANCE_UM_BTCUSDT_3M"),
        )

    def identity(self) -> tuple[int, int, int, float, float, float, float, float]:
        return (
            self.open_time_ms, self.close_time_ms, self.arrival_time_ms,
            self.open, self.high, self.low, self.close, self.volume,
        )


@dataclass(frozen=True)
class AggregateBar:
    timeframe: str
    bucket_start_ms: int
    bucket_end_ms: int
    last_event_time_ms: int
    available_at_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    source_count: int
    complete: bool
    input_hash: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DirectionPressure:
    up_level: float
    down_level: float
    up_velocity: float
    down_velocity: float
    dominant_side: str
    duration_windows: int
    duration_ms: int
    counter_evidence: tuple[str, ...]
    components: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["counter_evidence"] = list(self.counter_evidence)
        return out


@dataclass(frozen=True)
class TimeframePressure:
    timeframe: str
    as_of_ms: int
    market_event_time_ms: int
    observed_at_ms: int
    replay_mode: str
    arrival_assumption_ms: int | None
    confirmed_bar: AggregateBar | None
    developing_bar: AggregateBar | None
    confirmed: DirectionPressure
    developing: DirectionPressure | None
    accumulation_start_ms: int
    input_hash: str
    pressure_version: str = PRESSURE_ALGO_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "confirmed_bar": self.confirmed_bar.to_dict() if self.confirmed_bar else None,
            "developing_bar": self.developing_bar.to_dict() if self.developing_bar else None,
            "confirmed": self.confirmed.to_dict(),
            "developing": self.developing.to_dict() if self.developing else None,
        }


@dataclass(frozen=True)
class PressureSnapshot:
    as_of_ms: int
    daily: TimeframePressure
    four_hour: TimeframePressure
    input_hash: str
    p2_version: str = P2_VERSION
    grants_entry_permission: bool = False
    order_intent_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of_ms": self.as_of_ms,
            "daily": self.daily.to_dict(),
            "four_hour": self.four_hour.to_dict(),
            "input_hash": self.input_hash,
            "p2_version": self.p2_version,
            "grants_entry_permission": False,
            "order_intent_id": "",
        }


def _aggregate(rows: list[TimedBar], timeframe: str) -> list[AggregateBar]:
    width = TF_MS[timeframe]
    expected = EXPECTED_3M_BARS[timeframe]
    groups: dict[int, list[TimedBar]] = {}
    for row in rows:
        start = (row.open_time_ms // width) * width
        groups.setdefault(start, []).append(row)
    out: list[AggregateBar] = []
    for start in sorted(groups):
        chunk = sorted(groups[start], key=lambda x: (x.open_time_ms, x.arrival_time_ms))
        end = start + width
        full = (
            len(chunk) == expected
            and chunk[0].open_time_ms == start
            and chunk[-1].open_time_ms == end - BAR_3M_MS
        )
        payload = [r.identity() for r in chunk]
        out.append(
            AggregateBar(
                timeframe=timeframe,
                bucket_start_ms=start,
                bucket_end_ms=end,
                last_event_time_ms=max(r.close_time_ms for r in chunk),
                available_at_ms=max(r.arrival_time_ms for r in chunk),
                open=chunk[0].open,
                high=max(r.high for r in chunk),
                low=min(r.low for r in chunk),
                close=chunk[-1].close,
                volume=sum(r.volume for r in chunk),
                source_count=len(chunk),
                complete=full,
                input_hash=_hash(payload),
            )
        )
    return out


def _features(bars: list[AggregateBar], index: int) -> dict[str, float]:
    if index <= 0:
        return {"return": 0.0, "slope": 0.0, "structure": 0.0, "location": 0.0}
    cur = bars[index]
    prev = bars[index - 1]
    look = min(4, index)
    base = bars[index - look]
    recent = bars[max(0, index - 5): index + 1]
    tr = sum(max(b.high - b.low, abs(b.close - b.open)) for b in recent) / len(recent)
    scale = max(tr, abs(cur.close) * 0.0005, 1e-12)
    ret = math.tanh((cur.close - prev.close) / (2.0 * scale))
    slope = math.tanh((cur.close - base.close) / (2.0 * scale * math.sqrt(look)))
    if cur.high > prev.high and cur.low > prev.low:
        structure = 1.0
    elif cur.high < prev.high and cur.low < prev.low:
        structure = -1.0
    else:
        structure = 0.0
    hi = max(b.high for b in recent)
    lo = min(b.low for b in recent)
    location = 0.0 if hi <= lo else 2.0 * ((cur.close - lo) / (hi - lo)) - 1.0
    return {
        "return": round(ret, 8),
        "slope": round(slope, 8),
        "structure": structure,
        "location": round(max(-1.0, min(1.0, location)), 8),
    }


def _pressure_series(bars: list[AggregateBar], timeframe_ms: int) -> list[DirectionPressure]:
    weights = {"return": 0.30, "slope": 0.30, "structure": 0.25, "location": 0.15}
    output: list[DirectionPressure] = []
    dominant_history: list[str] = []
    for idx in range(len(bars)):
        comp = _features(bars, idx)
        up = 100.0 * sum(weights[k] * max(v, 0.0) for k, v in comp.items())
        down = 100.0 * sum(weights[k] * max(-v, 0.0) for k, v in comp.items())
        side = "UP" if up > down else "DOWN" if down > up else "NONE"
        dominant_history.append(side)
        duration = 0
        if side != "NONE":
            for prior in reversed(dominant_history):
                if prior != side:
                    break
                duration += 1
        previous = output[-1] if output else None
        counter: list[str] = []
        if side == "UP":
            counter = [name for name, value in comp.items() if value < 0]
        elif side == "DOWN":
            counter = [name for name, value in comp.items() if value > 0]
        output.append(
            DirectionPressure(
                up_level=round(up, 6),
                down_level=round(down, 6),
                up_velocity=round(up - (previous.up_level if previous else 0.0), 6),
                down_velocity=round(down - (previous.down_level if previous else 0.0), 6),
                dominant_side=side,
                duration_windows=duration,
                duration_ms=duration * timeframe_ms,
                counter_evidence=tuple(counter),
                components=comp,
            )
        )
    return output


def _empty_pressure() -> DirectionPressure:
    return DirectionPressure(0.0, 0.0, 0.0, 0.0, "NONE", 0, 0, (), {})


def _timeframe_snapshot(
    available: list[TimedBar],
    *,
    timeframe: str,
    as_of_ms: int,
    arrival_assumption_ms: int | None,
) -> TimeframePressure:
    aggregates = _aggregate(available, timeframe)
    closed = [bar for bar in aggregates if bar.complete and bar.bucket_end_ms <= as_of_ms]
    current_start = (as_of_ms // TF_MS[timeframe]) * TF_MS[timeframe]
    developing = next((bar for bar in aggregates if bar.bucket_start_ms == current_start), None)
    confirmed_series = _pressure_series(closed, TF_MS[timeframe])
    confirmed = confirmed_series[-1] if confirmed_series else _empty_pressure()
    developing_pressure = None
    if developing is not None and not developing.complete:
        developing_pressure = _pressure_series(closed + [developing], TF_MS[timeframe])[-1]
    confirmed_bar = closed[-1] if closed else None
    modes = {row.arrival_mode for row in available}
    replay_mode = REPLAY_EXACT_ARRIVAL if modes == {REPLAY_EXACT_ARRIVAL} else REPLAY_DELAY_ASSUMPTION
    observed = max((row.arrival_time_ms for row in available), default=0)
    market_event = max((row.close_time_ms for row in available), default=0)
    start_ms = 0
    if confirmed_bar and confirmed.duration_windows:
        start_ms = confirmed_bar.bucket_end_ms - confirmed.duration_ms
    consumed = [
        row.identity()
        for row in available
        if row.open_time_ms < ((as_of_ms // TF_MS[timeframe]) + 1) * TF_MS[timeframe]
    ]
    return TimeframePressure(
        timeframe=timeframe,
        as_of_ms=as_of_ms,
        market_event_time_ms=market_event,
        observed_at_ms=observed,
        replay_mode=replay_mode,
        arrival_assumption_ms=arrival_assumption_ms if replay_mode == REPLAY_DELAY_ASSUMPTION else None,
        confirmed_bar=confirmed_bar,
        developing_bar=developing if developing is not None and not developing.complete else None,
        confirmed=confirmed,
        developing=developing_pressure,
        accumulation_start_ms=start_ms,
        input_hash=_hash(consumed),
    )


def pressure_snapshot(
    bars: Iterable[TimedBar | dict[str, Any]],
    *,
    as_of_ms: int,
    arrival_assumption_ms: int | None = None,
) -> PressureSnapshot:
    """Build one causal snapshot using only bars observed by ``as_of_ms``."""
    rows = [row if isinstance(row, TimedBar) else TimedBar.from_dict(row) for row in bars]
    available = sorted(
        (row for row in rows if 0 < row.arrival_time_ms <= int(as_of_ms)),
        key=lambda row: (row.arrival_time_ms, row.open_time_ms),
    )
    daily = _timeframe_snapshot(
        available, timeframe=TF_1D, as_of_ms=int(as_of_ms),
        arrival_assumption_ms=arrival_assumption_ms,
    )
    four_hour = _timeframe_snapshot(
        available, timeframe=TF_4H, as_of_ms=int(as_of_ms),
        arrival_assumption_ms=arrival_assumption_ms,
    )
    return PressureSnapshot(
        as_of_ms=int(as_of_ms),
        daily=daily,
        four_hour=four_hour,
        input_hash=_hash([row.identity() for row in available]),
    )


def replay_checkpoints(
    bars: Iterable[TimedBar | dict[str, Any]],
    checkpoints_ms: Iterable[int],
    *,
    arrival_assumption_ms: int | None = None,
) -> tuple[PressureSnapshot, ...]:
    rows = tuple(bars)
    return tuple(
        pressure_snapshot(rows, as_of_ms=int(point), arrival_assumption_ms=arrival_assumption_ms)
        for point in sorted(set(int(x) for x in checkpoints_ms))
    )
