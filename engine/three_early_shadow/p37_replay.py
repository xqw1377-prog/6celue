"""P3.7 macro regime replay — fixed Arm lifecycle, Extension observation only."""
from __future__ import annotations

from typing import Any

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p3_diagnostic import P3Diagnostic
from engine.three_early_shadow.p3_replay import checkpoint_range
from engine.three_early_shadow.p32_replay import P32Flags, load_p32_preregistration, run_timeline_p32
from engine.three_early_shadow.p36_data import load_symbol_3m, to_cross_bars
from engine.three_early_shadow.p36_schema import CanonicalEvent
from engine.three_early_shadow.pressure import TimedBar

WARMUP_PAD_MS = 10 * 24 * 60 * 60 * 1000
ASSUMED_DELAY_MS = 1000


def _slice_cross(frames: dict, start_ms: int, end_ms: int):
    rows = []
    for symbol, frame in frames.items():
        cut = frame[(frame["timestamp"] >= start_ms) & (frame["close_time"] <= end_ms)]
        rows.extend(to_cross_bars(symbol, cut))
    return tuple(rows)


def _btc_pressure(frame, start_ms: int, end_ms: int) -> tuple[TimedBar, ...]:
    cut = frame[(frame["timestamp"] >= start_ms) & (frame["close_time"] <= end_ms)]
    out = []
    for row in cut.itertuples(index=False):
        out.append(
            TimedBar(
                open_time_ms=int(row.timestamp),
                close_time_ms=int(row.close_time),
                arrival_time_ms=int(row.close_time) + ASSUMED_DELAY_MS,
                open=float(row.open),
                high=float(row.high),
                low=float(row.low),
                close=float(row.close),
                volume=float(row.volume),
            )
        )
    return tuple(out)


def macro_replay_checkpoints(
    macro_id: str,
    members: list[CanonicalEvent],
    *,
    frames: dict | None = None,
    prereg_p32: dict | None = None,
) -> tuple[P3Diagnostic, ...]:
    trends = [e for e in members if e.event_label == "TREND"]
    if not trends:
        return ()
    rep = min(trends, key=lambda e: (e.observation_start_ms, e.event_id))
    start = max(0, rep.warmup_start_ms)
    end = max(e.evaluation_end_ms for e in members)
    if frames is None:
        frames = {symbol: load_symbol_3m(symbol, 0, 10**15) for symbol in DEFAULT_SYMBOLS_ORDER}
    btc = frames["BTCUSDT"]
    cross = _slice_cross(frames, start, end)
    pressure = _btc_pressure(btc, start - WARMUP_PAD_MS, end)
    points = checkpoint_range(rep.observation_start_ms, end, 15)
    if rep.breakout_time_ms:
        points.append(int(rep.breakout_time_ms))
    tl = run_timeline_p32(
        name=macro_id,
        checkpoints_ms=sorted(set(points)),
        flags=P32Flags.combined(),
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=prereg_p32 or load_p32_preregistration(),
    )
    return tl.checkpoints


def load_replay_frames(span_end_ms: int | None = None) -> dict:
    end = span_end_ms or 10**15
    return {symbol: load_symbol_3m(symbol, 0, end) for symbol in DEFAULT_SYMBOLS_ORDER}
