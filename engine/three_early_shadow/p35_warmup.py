"""P3.5 warmup / history completeness at an event clock."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.three_early_shadow.p3_diagnostic import aggregate_complete
from engine.three_early_shadow.pressure import TF_1D, TF_4H, TimedBar, _aggregate, pressure_snapshot


@dataclass(frozen=True)
class WarmupReport:
    as_of_ms: int
    confirmed_4h_bars_available: int
    confirmed_1d_bars_available: int
    confirmed_15m_bars_available: int
    developing_features_available: bool
    cross_symbols_visible: int
    cross_lookback_ms: int
    cross_market_history_complete: bool
    warmup_complete: bool
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def warmup_at(
    *,
    as_of_ms: int,
    pressure_rows,
    grouped: dict,
    params: dict[str, Any],
    arrival_assumption_ms: int = 1000,
) -> WarmupReport:
    cut = tuple(
        row for row in pressure_rows
        if as_of_ms - 10 * 24 * 60 * 60 * 1000 <= row.arrival_time_ms <= as_of_ms
    )
    snap = pressure_snapshot(cut, as_of_ms=as_of_ms, arrival_assumption_ms=arrival_assumption_ms)
    rows = [row if isinstance(row, TimedBar) else TimedBar.from_dict(row) for row in cut]
    n4 = sum(1 for bar in _aggregate(rows, TF_4H) if bar.complete and bar.available_at_ms <= as_of_ms)
    n1 = sum(1 for bar in _aggregate(rows, TF_1D) if bar.complete and bar.available_at_ms <= as_of_ms)
    btc = grouped.get("BTCUSDT", ())
    bars15 = aggregate_complete(btc, as_of_ms=as_of_ms, width_ms=15 * 60 * 1000)
    developing = snap.four_hour.developing_bar is not None or snap.daily.developing_bar is not None
    lookback = int(params["min_cross_lookback_ms"])
    symbols = 0
    for rows_sym in grouped.values():
        window = [
            r for r in rows_sym
            if as_of_ms - lookback <= r.arrival_time_ms <= as_of_ms
        ]
        if window:
            symbols += 1
    notes: list[str] = []
    if n4 < int(params["min_confirmed_4h_bars"]):
        notes.append("insufficient_confirmed_4h")
    if n1 < 1:
        notes.append("insufficient_confirmed_1d")
    if len(bars15) < int(params["min_confirmed_15m_bars"]):
        notes.append("insufficient_confirmed_15m")
    if symbols < int(params["min_cross_symbols"]):
        notes.append("cross_market_history_incomplete")
    complete = (
        n4 >= int(params["min_confirmed_4h_bars"])
        and len(bars15) >= int(params["min_confirmed_15m_bars"])
        and symbols >= int(params["min_cross_symbols"])
    )
    return WarmupReport(
        as_of_ms=as_of_ms,
        confirmed_4h_bars_available=n4,
        confirmed_1d_bars_available=n1,
        confirmed_15m_bars_available=len(bars15),
        developing_features_available=developing,
        cross_symbols_visible=symbols,
        cross_lookback_ms=lookback,
        cross_market_history_complete=symbols >= int(params["min_cross_symbols"]),
        warmup_complete=complete,
        notes=tuple(notes),
    )
