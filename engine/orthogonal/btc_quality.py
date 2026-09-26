"""BTC 3m observer quality: READY / STALE / UNKNOWN.

Validity is last COMPLETED 3m bar event time, never wall-clock receive
or process heartbeat. last_btc_ts==0 or stale => UNKNOWN (fail-closed).
After a bad period, a NEW completed 3m + quality check is required.
"""
from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from typing import Any

from engine.orthogonal.constants import (
    BTC_Q_READY,
    BTC_Q_STALE,
    BTC_Q_UNKNOWN,
    env_int,
)

BAR_3M_MS = 180_000

_LOCK = threading.Lock()


def _safe(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x:
        return default
    return x


def stale_ms() -> int:
    return max(BAR_3M_MS, env_int("V5_ORTHO_BTC_STALE_MS", 390_000))


def bar_event_ts_ms(ts_ms: int) -> int:
    """Completed-bar event time: open ts + 3m if ts looks like bar open."""
    ts = int(ts_ms or 0)
    if ts <= 0:
        return 0
    if ts % BAR_3M_MS == 0:
        return ts + BAR_3M_MS
    return ts


def ohlc_ok(*, open_: float, high: float, low: float, close: float) -> bool:
    o, h, lo, c = _safe(open_), _safe(high), _safe(low), _safe(close)
    if c <= 0 or h <= 0 or lo <= 0:
        return False
    if h < lo:
        return False
    if o > 0 and (max(o, c) > h + 1e-9 or min(o, c) < lo - 1e-9):
        return False
    return True


@dataclass
class BTCQualityState:
    quality: str = BTC_Q_UNKNOWN
    last_btc_ts: int = 0
    last_good_event_ts: int = 0
    pending_fresh: bool = False
    reason: str = "init"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "BTCQualityState":
        d = d or {}
        return cls(
            quality=str(d.get("quality") or BTC_Q_UNKNOWN),
            last_btc_ts=int(d.get("last_btc_ts") or 0),
            last_good_event_ts=int(d.get("last_good_event_ts") or 0),
            pending_fresh=bool(d.get("pending_fresh")),
            reason=str(d.get("reason") or ""),
        )


class BTCQualityObserver:
    def __init__(self, state: BTCQualityState | None = None) -> None:
        self.state = state or BTCQualityState()

    def snapshot(self, *, now_ms: int = 0, last_btc_ts: int | None = None) -> BTCQualityState:
        ts = self.state.last_btc_ts if last_btc_ts is None else int(last_btc_ts)
        return evaluate_btc_quality(
            last_btc_ts=ts,
            now_ms=int(now_ms or 0),
            pending_fresh=self.state.pending_fresh,
            last_good_event_ts=self.state.last_good_event_ts,
        )

    def on_completed_3m(
        self,
        *,
        ts_ms: int,
        open_: float = 0.0,
        high: float = 0.0,
        low: float = 0.0,
        close: float = 0.0,
        now_ms: int = 0,
    ) -> BTCQualityState:
        ev = bar_event_ts_ms(int(ts_ms or 0))
        if ev <= 0 or not ohlc_ok(open_=open_, high=high, low=low, close=close):
            self.state.pending_fresh = True
            self.state.quality = BTC_Q_UNKNOWN
            self.state.reason = "btc_quality_reject"
            if ev > 0:
                self.state.last_btc_ts = ev
            return self.snapshot(now_ms=now_ms)

        prev = int(self.state.last_btc_ts or 0)
        if ev < prev:
            self.state.pending_fresh = True
            self.state.quality = BTC_Q_UNKNOWN
            self.state.reason = "btc_event_time_rewind"
            return self.snapshot(now_ms=now_ms)

        was_bad = (
            self.state.pending_fresh
            or self.state.quality in {BTC_Q_STALE, BTC_Q_UNKNOWN}
            or prev <= 0
        )
        self.state.last_btc_ts = ev
        if was_bad and ev <= int(self.state.last_good_event_ts or 0):
            self.state.pending_fresh = True
            self.state.quality = BTC_Q_UNKNOWN
            self.state.reason = "await_new_completed_3m"
            return self.snapshot(now_ms=now_ms)

        self.state.last_good_event_ts = ev
        self.state.pending_fresh = False
        self.state.quality = BTC_Q_READY
        self.state.reason = "ready_completed_3m"
        return self.snapshot(now_ms=now_ms)

    def mark_stale_or_unknown(self, quality: str, reason: str = "") -> None:
        self.state.quality = quality
        self.state.pending_fresh = True
        if reason:
            self.state.reason = reason

    def to_persist(self) -> dict[str, Any]:
        return self.state.to_dict()

    def load_persist(self, d: dict[str, Any] | None) -> None:
        self.state = BTCQualityState.from_dict(d)


def evaluate_btc_quality(
    *,
    last_btc_ts: int,
    now_ms: int = 0,
    pending_fresh: bool = False,
    last_good_event_ts: int = 0,
) -> BTCQualityState:
    ts = int(last_btc_ts or 0)
    if ts <= 0:
        return BTCQualityState(
            quality=BTC_Q_UNKNOWN,
            last_btc_ts=0,
            last_good_event_ts=int(last_good_event_ts or 0),
            pending_fresh=True,
            reason="last_btc_ts=0",
        )
    if pending_fresh and ts <= int(last_good_event_ts or 0):
        return BTCQualityState(
            quality=BTC_Q_UNKNOWN,
            last_btc_ts=ts,
            last_good_event_ts=int(last_good_event_ts or 0),
            pending_fresh=True,
            reason="await_new_completed_3m",
        )
    now = int(now_ms or 0)
    if now > 0 and (now - ts) > stale_ms():
        return BTCQualityState(
            quality=BTC_Q_STALE,
            last_btc_ts=ts,
            last_good_event_ts=int(last_good_event_ts or 0),
            pending_fresh=True,
            reason=f"stale age_ms={now - ts}",
        )
    return BTCQualityState(
        quality=BTC_Q_READY,
        last_btc_ts=ts,
        last_good_event_ts=int(last_good_event_ts or ts),
        pending_fresh=False,
        reason="ready",
    )


_OBS: BTCQualityObserver | None = None


def get_btc_quality() -> BTCQualityObserver:
    global _OBS
    with _LOCK:
        if _OBS is None:
            _OBS = BTCQualityObserver()
        return _OBS


def reset_btc_quality_for_tests() -> None:
    global _OBS
    with _LOCK:
        _OBS = BTCQualityObserver()


def last_btc_ts() -> int:
    return int(get_btc_quality().state.last_btc_ts or 0)
