"""BTCShock: NORMAL / UP_SHOCK / DOWN_SHOCK with internal lifecycle.

Completed 3m +/-2% OR 4-6x own vol + volume spike.
Index / typical price. Single-venue wick = data anomaly, not fast path.
SHOCK: PROTECT only + cancel-intent reason codes; never flatten/reverse.
Idempotent per shock event id.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any

from engine.orthogonal.constants import (
    CANCEL_DATA_ANOMALY,
    CANCEL_NO_CHASE,
    CANCEL_NO_REVERSE,
    CANCEL_PROTECT_NO_FLATTEN,
    CANCEL_UNFILLED_OPEN,
    PHASE_CONFIRMED,
    PHASE_FAST_TRANSITION,
    PHASE_NORMAL,
    PHASE_OBSERVING,
    PHASE_REJECTED,
    PHASE_SHOCK,
    RULE_VERSION,
    SHOCK_DOWN,
    SHOCK_NORMAL,
    SHOCK_UNKNOWN,
    SHOCK_UP,
    env_float,
    env_int,
    p1_enabled,
)


def _safe(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(x) or math.isinf(x):
        return default
    return x


def _shock_cancel_codes() -> list[str]:
    return [
        CANCEL_UNFILLED_OPEN,
        CANCEL_PROTECT_NO_FLATTEN,
        CANCEL_NO_REVERSE,
        CANCEL_NO_CHASE,
    ]


@dataclass
class BTCShockState:
    state: str = SHOCK_NORMAL
    phase: str = PHASE_NORMAL
    event_id: str = ""
    shock_ret: float = 0.0
    shock_ts_ms: int = 0
    observe_bars: int = 0
    applied_protect: bool = False
    applied_cancel: bool = False
    data_anomaly: bool = False
    cancel_intent_codes: list[str] = field(default_factory=list)
    reason: str = ""
    rule_version: str = RULE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "BTCShockState":
        d = d or {}
        codes = d.get("cancel_intent_codes") or []
        if isinstance(codes, str):
            codes = [c for c in codes.split(",") if c]
        return cls(
            state=str(d.get("state") or SHOCK_NORMAL),
            phase=str(d.get("phase") or PHASE_NORMAL),
            event_id=str(d.get("event_id") or ""),
            shock_ret=_safe(d.get("shock_ret")),
            shock_ts_ms=int(d.get("shock_ts_ms") or 0),
            observe_bars=int(d.get("observe_bars") or 0),
            applied_protect=bool(d.get("applied_protect")),
            applied_cancel=bool(d.get("applied_cancel")),
            data_anomaly=bool(d.get("data_anomaly")),
            cancel_intent_codes=[str(x) for x in codes],
            reason=str(d.get("reason") or ""),
            rule_version=str(d.get("rule_version") or RULE_VERSION),
        )


class BTCShockMachine:
    def __init__(self, state: BTCShockState | None = None) -> None:
        self.state = state or BTCShockState()
        self._rets: deque[float] = deque(maxlen=80)
        self._vols: deque[float] = deque(maxlen=80)
        self._seen_events: deque[str] = deque(maxlen=64)
        self._last_typical: float = 0.0
        self._last_index: float = 0.0
        self._last_bar_ts: int = 0

    def _wick_anomaly(
        self,
        *,
        open_: float,
        high: float,
        low: float,
        close: float,
        typical: float,
        index_close: float,
        index_ret: float,
        venue_ret: float,
        abs_thr: float,
    ) -> bool:
        o, h, lo, c = _safe(open_), _safe(high), _safe(low), _safe(close)
        px = typical if typical > 0 else c
        if px <= 0:
            return False
        rng = (h - lo) / px if h > 0 and lo > 0 else 0.0
        body = abs(c - o) / px if o > 0 and c > 0 else abs(venue_ret)
        idx = _safe(index_close)
        # Index disagrees with venue print: single-venue wick.
        if idx > 0 and o > 0:
            if abs(venue_ret) >= abs_thr and abs(index_ret) < abs_thr * 0.40:
                return True
            if rng >= (2.0 * abs_thr) and abs(index_ret) < (0.50 * abs_thr):
                return True
            if rng >= (1.6 * abs_thr) and body < (0.35 * rng) and abs(index_ret) < abs_thr:
                return True
        elif rng >= (2.5 * abs_thr) and body < (0.30 * rng):
            # No index: still treat huge wick vs tiny body as anomaly.
            return True
        return False

    def on_btc_3m(
        self,
        *,
        ts_ms: int,
        open_: float,
        high: float,
        low: float,
        close: float,
        volume: float = 0.0,
        index_close: float = 0.0,
        breadth_confirms: bool = False,
    ) -> BTCShockState:
        ts = int(ts_ms or 0)
        if ts and ts == self._last_bar_ts:
            return self.state
        prev_bar_ts = self._last_bar_ts
        self._last_bar_ts = ts

        h, lo, c = _safe(high), _safe(low), _safe(close)
        idx = _safe(index_close)
        typical = idx if idx > 0 else (
            (h + lo + c) / 3.0 if h > 0 and lo > 0 and c > 0 else c
        )
        prev_typ = self._last_typical
        prev_idx = self._last_index
        # Never turn a restart/backfill hole into a synthetic 3-minute shock.
        # A missing interval invalidates the return baseline; the next real bar
        # starts a fresh contiguous sequence.
        gap_reset = bool(
            ts > 0
            and prev_bar_ts > 0
            and ts - prev_bar_ts > env_int("V5_ORTHO_SHOCK_MAX_GAP_MS", 360_000)
        )
        if gap_reset:
            prev_typ = 0.0
            prev_idx = 0.0
            self._rets.clear()
            self._vols.clear()
        self._last_typical = typical
        if idx > 0:
            self._last_index = idx

        ret = 0.0
        if prev_typ > 0 and typical > 0:
            ret = typical / prev_typ - 1.0
        elif _safe(open_) > 0 and c > 0:
            ret = c / _safe(open_) - 1.0
        index_ret = 0.0
        if idx > 0 and prev_idx > 0:
            index_ret = idx / prev_idx - 1.0
        elif idx > 0 and _safe(open_) > 0:
            # After a restart/backfill gap the index baseline is unavailable.
            # Compare the index print with this completed bar's open; copying
            # the venue return here hides exactly the venue/index divergence
            # that identifies a bad wick.
            index_ret = idx / _safe(open_) - 1.0
        venue_ret = 0.0
        if _safe(open_) > 0 and c > 0:
            venue_ret = c / _safe(open_) - 1.0

        self._rets.append(ret)
        vol = _safe(volume)
        self._vols.append(vol)

        own_vol = 0.0
        if len(self._rets) >= 8:
            mu = sum(self._rets) / len(self._rets)
            var = sum((x - mu) ** 2 for x in self._rets) / len(self._rets)
            own_vol = math.sqrt(max(var, 0.0))
        vol_ma = (sum(self._vols) / len(self._vols)) if self._vols else 0.0
        vol_spike = vol_ma > 0 and vol >= env_float("V5_ORTHO_SHOCK_VOL_MULT", 1.8) * vol_ma

        abs_thr = env_float("V5_ORTHO_SHOCK_ABS", 0.02)
        z_lo = env_float("V5_ORTHO_SHOCK_Z_LO", 4.0)
        z_hi = env_float("V5_ORTHO_SHOCK_Z_HI", 6.0)
        z = abs(ret) / own_vol if own_vol > 1e-9 else 0.0
        dyn = vol_spike and z >= z_lo and z <= (z_hi + 8.0)
        hard = abs(ret) >= abs_thr
        triggered = hard or dyn

        wick = self._wick_anomaly(
            open_=_safe(open_), high=h, low=lo, close=c,
            typical=typical, index_close=idx,
            index_ret=index_ret, venue_ret=venue_ret, abs_thr=abs_thr,
        )
        if wick:
            triggered = False
            if self.state.phase == PHASE_NORMAL:
                st = BTCShockState(
                    state=SHOCK_NORMAL,
                    phase=PHASE_NORMAL,
                    event_id="",
                    data_anomaly=True,
                    cancel_intent_codes=[CANCEL_DATA_ANOMALY],
                    reason="data_anomaly_wick_not_fast_path",
                )
                self.state = st
                return st

        st = self.state
        event_id = f"{ts}:{1 if ret >= 0 else -1}"

        if st.phase == PHASE_NORMAL:
            if triggered and event_id not in self._seen_events:
                self._seen_events.append(event_id)
                st = BTCShockState(
                    state=SHOCK_UP if ret >= 0 else SHOCK_DOWN,
                    phase=PHASE_SHOCK,
                    event_id=event_id,
                    shock_ret=ret,
                    shock_ts_ms=ts,
                    observe_bars=0,
                    applied_protect=False,
                    applied_cancel=False,
                    cancel_intent_codes=_shock_cancel_codes(),
                    reason="shock_trigger" + (":abs" if hard else ":zvol"),
                )
            self.state = st
            return st

        if st.phase == PHASE_SHOCK:
            st = BTCShockState(
                **{**st.to_dict(), "phase": PHASE_OBSERVING, "observe_bars": 0,
                   "cancel_intent_codes": list(st.cancel_intent_codes or _shock_cancel_codes()),
                   "reason": "shock_to_observing"},
            )
            self.state = st
            return st

        if st.phase == PHASE_OBSERVING:
            obs = st.observe_bars + 1
            retrace_cap = env_float("V5_ORTHO_SHOCK_RETRACE", 0.35)
            giveback = 0.0
            if abs(st.shock_ret) > 1e-9:
                if st.state == SHOCK_UP and ret < 0:
                    giveback = abs(ret) / abs(st.shock_ret)
                elif st.state == SHOCK_DOWN and ret > 0:
                    giveback = abs(ret) / abs(st.shock_ret)
            window = env_int("V5_ORTHO_SHOCK_OBS_BARS", 3)
            if giveback >= retrace_cap:
                st = BTCShockState(
                    state=SHOCK_NORMAL, phase=PHASE_REJECTED, event_id=st.event_id,
                    shock_ret=st.shock_ret, shock_ts_ms=st.shock_ts_ms,
                    observe_bars=obs, applied_protect=st.applied_protect,
                    applied_cancel=st.applied_cancel,
                    cancel_intent_codes=list(st.cancel_intent_codes or []),
                    reason="rejected_retrace",
                )
            elif p1_enabled() and breadth_confirms:
                st = BTCShockState(
                    state=st.state, phase=PHASE_FAST_TRANSITION, event_id=st.event_id,
                    shock_ret=st.shock_ret, shock_ts_ms=st.shock_ts_ms,
                    observe_bars=obs, applied_protect=st.applied_protect,
                    applied_cancel=st.applied_cancel,
                    cancel_intent_codes=list(st.cancel_intent_codes or []),
                    reason="p1_fast_transition",
                )
            elif obs >= window:
                st = BTCShockState(
                    state=SHOCK_NORMAL, phase=PHASE_REJECTED, event_id=st.event_id,
                    shock_ret=st.shock_ret, shock_ts_ms=st.shock_ts_ms,
                    observe_bars=obs, applied_protect=st.applied_protect,
                    applied_cancel=st.applied_cancel,
                    cancel_intent_codes=list(st.cancel_intent_codes or []),
                    reason="observe_timeout_reject",
                )
            else:
                st = BTCShockState(
                    state=st.state, phase=PHASE_OBSERVING, event_id=st.event_id,
                    shock_ret=st.shock_ret, shock_ts_ms=st.shock_ts_ms,
                    observe_bars=obs, applied_protect=st.applied_protect,
                    applied_cancel=st.applied_cancel,
                    cancel_intent_codes=list(st.cancel_intent_codes or []),
                    reason="observing",
                )
            self.state = st
            return st

        if st.phase == PHASE_FAST_TRANSITION:
            if p1_enabled() and breadth_confirms:
                st = BTCShockState(
                    state=st.state, phase=PHASE_CONFIRMED, event_id=st.event_id,
                    shock_ret=st.shock_ret, shock_ts_ms=st.shock_ts_ms,
                    observe_bars=st.observe_bars, applied_protect=st.applied_protect,
                    applied_cancel=st.applied_cancel,
                    cancel_intent_codes=list(st.cancel_intent_codes or []),
                    reason="p1_fast_confirmed",
                )
            else:
                st = BTCShockState(
                    state=SHOCK_NORMAL, phase=PHASE_REJECTED, event_id=st.event_id,
                    shock_ret=st.shock_ret, shock_ts_ms=st.shock_ts_ms,
                    observe_bars=st.observe_bars, applied_protect=st.applied_protect,
                    applied_cancel=st.applied_cancel,
                    cancel_intent_codes=list(st.cancel_intent_codes or []),
                    reason="fast_transition_rejected",
                )
            self.state = st
            return st

        if st.phase in {PHASE_CONFIRMED, PHASE_REJECTED}:
            st = BTCShockState(state=SHOCK_NORMAL, phase=PHASE_NORMAL, reason="settle_normal")
            self.state = st
            return st

        self.state = st
        return st

    def mark_unknown(self, reason: str = "btc_unavailable") -> None:
        """BTC observer unavailable: shock is UNKNOWN, not a fabricated NORMAL."""
        self.state = BTCShockState(
            state=SHOCK_UNKNOWN,
            phase=PHASE_OBSERVING,
            reason=str(reason or "btc_unavailable"),
            data_anomaly=True,
        )

    def mark_protect_applied(self, event_id: str) -> bool:
        """Idempotent: True only the first time this event gets PROTECT."""
        if not event_id:
            return False
        if self.state.event_id != event_id:
            return False
        if self.state.applied_protect:
            return False
        self.state.applied_protect = True
        return True

    def mark_cancel_applied(self, event_id: str) -> bool:
        """Idempotent cancel-intent for unfilled opens."""
        if not event_id or self.state.event_id != event_id:
            return False
        if self.state.applied_cancel:
            return False
        self.state.applied_cancel = True
        return True

    def to_persist(self) -> dict[str, Any]:
        d = self.state.to_dict()
        d["last_typical"] = self._last_typical
        d["last_index"] = self._last_index
        d["last_bar_ts"] = self._last_bar_ts
        d["seen_events"] = list(self._seen_events)
        d["rets"] = list(self._rets)
        d["vols"] = list(self._vols)
        return d

    def load_persist(self, d: dict[str, Any] | None) -> None:
        d = d or {}
        self.state = BTCShockState.from_dict(d)
        self._last_typical = _safe(d.get("last_typical"))
        self._last_index = _safe(d.get("last_index"))
        self._last_bar_ts = int(d.get("last_bar_ts") or 0)
        self._seen_events = deque([str(x) for x in (d.get("seen_events") or [])], maxlen=64)
        self._rets = deque([_safe(x) for x in (d.get("rets") or [])], maxlen=80)
        self._vols = deque([_safe(x) for x in (d.get("vols") or [])], maxlen=80)
