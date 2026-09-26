"""DecisionEngine v2: engine switch + handover only.

Does not generate trade signals, pick coins, size orders, or change
the 4H MR reversal kernel. 4H MR is the default engine; a confirmed
major trend is a highest-priority interrupt.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

from engine.orthogonal.constants import (
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    SIDE_LONG,
    SIDE_NONE,
    SIDE_SHORT,
    env_float,
)
from engine.orthogonal.major_trend import (
    DIR_DOWN,
    DIR_NONE,
    DIR_UP,
    MT_MAJOR_DOWN,
    MT_MAJOR_UP,
    MT_SHOCK,
    MajorTrendSnapshot,
)

DE_UNKNOWN = "UNKNOWN"
DE_MR = "MR_ACTIVE"
DE_CANDIDATE = "TREND_CANDIDATE"
DE_TREND_LOW = "TREND_LOW"
DE_TREND_MED = "TREND_MEDIUM"
DE_TREND_HIGH = "TREND_HIGH"
DE_CLOSING = "TREND_SWITCH_CLOSING"
DE_TRANSITION = "TRANSITION"
DE_SHOCK = "SHOCK"

TREND_LIVE = frozenset({DE_TREND_LOW, DE_TREND_MED, DE_TREND_HIGH})
MODEL_VERSION = "decision-engine-v2"

# capital_multiplier, leverage_cap_multiplier (vs 50x), max_symbols
LEVEL_BUDGET = {
    "LOW": (0.30, 20 / 50, 2),
    "MEDIUM": (0.60, 30 / 50, 3),
    "HIGH": (1.00, 1.00, 4),
}
LEVEL_ENTRY_STAGE = {"LOW": 1.00, "MEDIUM": 0.70, "HIGH": 0.50}


def _side_from_dir(direction: str) -> str:
    d = str(direction or "").upper()
    if d in {DIR_UP, SIDE_LONG, "MAJOR_TREND_UP", MT_MAJOR_UP}:
        return SIDE_LONG
    if d in {DIR_DOWN, SIDE_SHORT, "MAJOR_TREND_DOWN", MT_MAJOR_DOWN}:
        return SIDE_SHORT
    return SIDE_NONE


def _opp(side: str) -> str:
    s = str(side or "").upper()
    if s == SIDE_LONG:
        return SIDE_SHORT
    if s == SIDE_SHORT:
        return SIDE_LONG
    return SIDE_NONE


@dataclass(frozen=True)
class PositionView:
    symbol: str
    side: str
    qty: float = 0.0
    origin_engine: str = ""
    owner_engine: str = ""


@dataclass
class CloseBarrier:
    """Non-same-side inventory must be exchange-flat before TREND may open."""

    event_id: str = ""
    want_side: str = SIDE_NONE
    required: bool = False
    confirmed_flat: bool = True
    pending_symbols: tuple[str, ...] = ()
    unknown_symbols: tuple[str, ...] = ()
    close_intents: dict[str, str] = field(default_factory=dict)
    last_reconcile_ts: float = 0.0
    query_ok: bool = True
    source: str = "exchange"

    def allows_trend_opens(self) -> bool:
        if not self.query_ok or self.unknown_symbols:
            return False
        return (not self.required) or (
            self.confirmed_flat and not self.pending_symbols
        )

    def barrier_flag(self, *, trend_live: bool) -> str:
        if not self.query_ok or self.unknown_symbols:
            return "UNKNOWN"
        if self.required or not self.confirmed_flat or self.pending_symbols:
            return "REQUIRED"
        if trend_live:
            return "PASSED"
        return "NONE"

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "want_side": self.want_side,
            "required": self.required,
            "confirmed_flat": self.confirmed_flat,
            "pending_symbols": list(self.pending_symbols),
            "unknown_symbols": list(self.unknown_symbols),
            "close_intents": dict(self.close_intents),
            "last_reconcile_ts": self.last_reconcile_ts,
            "query_ok": self.query_ok,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "CloseBarrier":
        d = d or {}
        return cls(
            event_id=str(d.get("event_id") or ""),
            want_side=str(d.get("want_side") or SIDE_NONE),
            required=bool(d.get("required")),
            confirmed_flat=bool(d.get("confirmed_flat", True)),
            pending_symbols=tuple(str(x).upper() for x in (d.get("pending_symbols") or ())),
            unknown_symbols=tuple(str(x).upper() for x in (d.get("unknown_symbols") or ())),
            close_intents={str(k).upper(): str(v) for k, v in (d.get("close_intents") or {}).items()},
            last_reconcile_ts=float(d.get("last_reconcile_ts") or 0.0),
            query_ok=bool(d.get("query_ok", True)),
            source=str(d.get("source") or "exchange"),
        )


def refresh_barrier(
    barrier: CloseBarrier,
    *,
    event_id: str,
    want_side: str,
    positions: Iterable[PositionView],
    unknown_symbols: Iterable[str] = (),
    query_ok: bool = True,
    source: str = "exchange",
) -> CloseBarrier:
    """Recompute barrier from exchange-authoritative positions.

    query_ok=False (fetch timeout / reject / unknown book) → UNKNOWN, never PASSED.
    Partial opposite qty stays REQUIRED. Local-only books must pass source=exchange
    only when the caller already reconciled positionAmt.
    """
    opp = _opp(want_side)
    pending: list[str] = []
    for p in positions:
        qty = abs(float(getattr(p, "qty", 0.0) or 0.0))
        side = str(getattr(p, "side", "") or "").upper()
        if qty <= 1e-12 or not side:
            continue
        if opp and side == opp:
            pending.append(str(p.symbol).upper())
    unk = tuple(sorted({str(x).upper() for x in unknown_symbols if x}))
    pending_t = tuple(sorted(set(pending)))
    qok = bool(query_ok)
    required = bool(pending_t or unk or (not qok))
    same_event = str(barrier.event_id or "") == str(event_id or "")
    intents = dict(barrier.close_intents) if same_event else {}
    return CloseBarrier(
        event_id=str(event_id or ""),
        want_side=str(want_side or SIDE_NONE),
        required=required,
        confirmed_flat=bool(qok and not pending_t and not unk),
        pending_symbols=pending_t,
        unknown_symbols=unk,
        close_intents=intents,
        last_reconcile_ts=time.time(),
        query_ok=qok,
        source=str(source or "exchange"),
    )


def close_client_order_id(event_id: str, symbol: str) -> str:
    eid = "".join(ch for ch in str(event_id or "") if ch.isalnum())[-10:]
    sym = "".join(ch for ch in str(symbol or "") if ch.isalnum())[-6:]
    return f"TDC{eid}{sym}"[:36]


def grade_trend_level(snap: MajorTrendSnapshot, *, held_s: float = 0.0) -> str:
    """LOW / MEDIUM / HIGH from the same-window evidence. May skip steps."""
    if not snap or not snap.impulse_ok and not snap.is_major:
        if not getattr(snap, "is_major", False):
            return "LOW"
    btc = abs(float(snap.btc_return_180s or 0.0))
    align = float(snap.align_ratio or 0.0)
    n_al = int(snap.aligned_count or 0)
    med = abs(float(snap.market_median_return or 0.0))
    btc_v = float(snap.btc_volume_ratio or 0.0)
    mkt_v = float(snap.market_volume_ratio or 0.0)
    side_v = float(snap.same_side_vol_share or 0.0)
    persist = min(1.0, max(0.0, held_s) / 180.0)
    impulse_s = min(1.0, btc / 0.02)
    score = (
        impulse_s * 0.22
        + min(1.0, align) * 0.18
        + min(1.0, n_al / 16.0) * 0.10
        + min(1.0, med / 0.010) * 0.10
        + min(1.0, btc_v / 3.0) * 0.12
        + min(1.0, mkt_v / 2.5) * 0.10
        + min(1.0, side_v) * 0.10
        + persist * 0.08
    )
    # Stretch penalty: 180s already > 6% with thin follow-through.
    if btc >= 0.06 and align < 0.70:
        score -= 0.12
    if (
        btc >= env_float("V5_DECISION_HIGH_BTC", 0.028)
        and align >= env_float("V5_DECISION_HIGH_ALIGN", 0.75)
        and n_al >= 16
        and btc_v >= 3.0
        and mkt_v >= 2.5
        and side_v >= 0.65
        and score >= 0.80
    ):
        return "HIGH"
    if (
        btc >= 0.02
        and align >= env_float("V5_DECISION_MED_ALIGN", 0.62)
        and n_al >= 12
        and btc_v >= 2.0
        and mkt_v >= 1.8
        and score >= 0.55
    ):
        return "MEDIUM"
    return "LOW"


def _budget(level: str) -> tuple[float, float, int]:
    return LEVEL_BUDGET.get(str(level or "LOW").upper(), LEVEL_BUDGET["LOW"])


@dataclass
class DecisionV2:
    decision_id: str = ""
    as_of_ms: int = 0
    state: str = DE_UNKNOWN
    engine: str = ENGINE_NONE
    direction: str = SIDE_NONE
    trend_event_id: str = ""
    trend_level: str = ""
    risk_budget_multiplier: float = 0.0
    leverage_cap_multiplier: float = 0.0
    requested_exchange_leverage: int = 0
    capital_multiplier: float = 0.0
    entry_stage_multiplier: float = 0.0
    minimum_exchange_leverage: int = 20
    required_liquidation_buffer_ratio: float = 2.0
    max_symbols: int = 0
    opposite_position_policy: str = "HOLD"
    mr_pending_policy: str = "KEEP"
    same_direction_position_policy: str = "KEEP"
    close_barrier: str = "NONE"
    just_confirmed: bool = False
    just_event: bool = False
    model_version: str = MODEL_VERSION
    evidence_snapshot: dict[str, Any] = field(default_factory=dict)
    reason_codes: tuple[str, ...] = ()

    def barrier_required(self) -> bool:
        return str(self.close_barrier or "").upper() in {"REQUIRED", "UNKNOWN"}

    def trend_live(self) -> bool:
        return self.state in TREND_LIVE and not self.barrier_required()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["reason_codes"] = list(self.reason_codes)
        return d


@dataclass
class _DELatch:
    state: str = DE_UNKNOWN
    direction: str = SIDE_NONE
    trend_event_id: str = ""
    trend_level: str = ""
    confirmed_at_ms: int = 0
    last_decision_id: str = ""
    close_issued_event: str = ""
    adopted_event: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "_DELatch":
        d = d or {}
        return cls(
            state=str(d.get("state") or DE_UNKNOWN),
            direction=str(d.get("direction") or SIDE_NONE),
            trend_event_id=str(d.get("trend_event_id") or ""),
            trend_level=str(d.get("trend_level") or ""),
            confirmed_at_ms=int(d.get("confirmed_at_ms") or 0),
            last_decision_id=str(d.get("last_decision_id") or ""),
            close_issued_event=str(d.get("close_issued_event") or ""),
            adopted_event=str(d.get("adopted_event") or ""),
        )


class DecisionEngine:
    def __init__(self) -> None:
        self.latch = _DELatch()
        self.barrier = CloseBarrier()
        self.last = DecisionV2()
        self._positions_query_ok = True
        self._positions_source = "exchange"

    def to_persist(self) -> dict[str, Any]:
        return {
            "latch": self.latch.to_dict(),
            "barrier": self.barrier.to_dict(),
            "last": self.last.to_dict(),
        }

    def load_persist(self, d: dict[str, Any] | None) -> None:
        d = d or {}
        self.latch = _DELatch.from_dict(d.get("latch"))
        self.barrier = CloseBarrier.from_dict(d.get("barrier"))
        last = d.get("last") or {}
        try:
            self.last = DecisionV2(
                decision_id=str(last.get("decision_id") or ""),
                as_of_ms=int(last.get("as_of_ms") or 0),
                state=str(last.get("state") or DE_UNKNOWN),
                engine=str(last.get("engine") or ENGINE_NONE),
                direction=str(last.get("direction") or SIDE_NONE),
                trend_event_id=str(last.get("trend_event_id") or ""),
                trend_level=str(last.get("trend_level") or ""),
                risk_budget_multiplier=float(last.get("risk_budget_multiplier") or 0.0),
                leverage_cap_multiplier=float(last.get("leverage_cap_multiplier") or 0.0),
                requested_exchange_leverage=int(last.get("requested_exchange_leverage") or 0),
                capital_multiplier=float(last.get("capital_multiplier") or last.get("risk_budget_multiplier") or 0.0),
                entry_stage_multiplier=float(last.get("entry_stage_multiplier") or 0.0),
                minimum_exchange_leverage=int(last.get("minimum_exchange_leverage") or 20),
                required_liquidation_buffer_ratio=float(last.get("required_liquidation_buffer_ratio") or 2.0),
                max_symbols=int(last.get("max_symbols") or 0),
                opposite_position_policy=str(last.get("opposite_position_policy") or "HOLD"),
                mr_pending_policy=str(last.get("mr_pending_policy") or "KEEP"),
                same_direction_position_policy=str(last.get("same_direction_position_policy") or "KEEP"),
                close_barrier=str(last.get("close_barrier") or "NONE"),
                model_version=str(last.get("model_version") or MODEL_VERSION),
                evidence_snapshot=dict(last.get("evidence_snapshot") or {}),
                reason_codes=tuple(str(x) for x in (last.get("reason_codes") or ())),
            )
        except Exception:
            self.last = DecisionV2()

    def step(
        self,
        snap: MajorTrendSnapshot | None,
        *,
        positions: Iterable[PositionView] = (),
        unknown_symbols: Iterable[str] = (),
        data_ready: bool = True,
        as_of_ms: int = 0,
        positions_query_ok: bool = True,
        positions_source: str = "exchange",
    ) -> DecisionV2:
        ev = snap or MajorTrendSnapshot()
        now_ms = int(as_of_ms or ev.as_of_ms or 0)
        pos = list(positions)
        reasons: list[str] = []
        self._positions_query_ok = bool(positions_query_ok)
        self._positions_source = str(positions_source or "exchange")
        prev = self.latch.state
        prev_event = self.latch.trend_event_id

        if not data_ready:
            dec = self._emit(DE_UNKNOWN, ENGINE_NONE, SIDE_NONE, ev, now_ms, reasons + ["data_not_ready"])
            return dec

        want = _side_from_dir(ev.direction or ev.state)
        three = bool(ev.is_major and ev.data_ok and ev.impulse_ok is not None)
        # is_major already means three factors latched; impulse may later drop.
        three_live = bool(ev.is_major and ev.data_ok)
        reverse_hit = (
            self.latch.state in TREND_LIVE | {DE_CLOSING}
            and want not in {SIDE_NONE, self.latch.direction}
            and three_live
            and want != self.latch.direction
            and ev.just_confirmed
        )

        if ev.is_shock and not three_live and self.latch.state in {DE_UNKNOWN, DE_MR, DE_CANDIDATE, DE_SHOCK}:
            state, engine, direction = DE_SHOCK, ENGINE_NONE, SIDE_NONE
            reasons.append("isolated_shock")
        elif three_live:
            state, engine, direction, reasons = self._enter_or_hold_trend(
                ev, want, pos, unknown_symbols, now_ms, reasons, reverse_hit=reverse_hit,
            )
        elif ev.impulse_ok and ev.data_ok:
            if self.latch.state in TREND_LIVE:
                # 2% is not an exit. Keep trend, maybe downgrade later via hold evidence.
                state, engine, direction, reasons = self._hold_trend(ev, now_ms, pos, unknown_symbols, reasons)
            else:
                state, engine, direction = DE_CANDIDATE, ENGINE_NONE, want
                reasons.append("trend_candidate")
        elif self.latch.state in TREND_LIVE | {DE_CLOSING}:
            if ev.just_exited or (not ev.is_major and self.latch.state in TREND_LIVE and self._trend_invalid(ev)):
                state, engine, direction, reasons = self._begin_exit(ev, pos, unknown_symbols, now_ms, reasons)
            else:
                state, engine, direction, reasons = self._hold_trend(ev, now_ms, pos, unknown_symbols, reasons)
        elif self.latch.state == DE_CLOSING:
            state, engine, direction, reasons = self._begin_exit(ev, pos, unknown_symbols, now_ms, reasons)
        elif self.latch.state == DE_TRANSITION:
            if three_live:
                state, engine, direction, reasons = self._enter_or_hold_trend(
                    ev, want, pos, unknown_symbols, now_ms, reasons, reverse_hit=False,
                )
            elif self._transition_stable(ev):
                state, engine, direction = DE_MR, ENGINE_MR, SIDE_NONE
                reasons.append("return_mr")
                self.latch.trend_event_id = ""
                self.latch.trend_level = ""
                self.latch.direction = SIDE_NONE
                self.barrier = CloseBarrier()
            else:
                state, engine, direction = DE_TRANSITION, ENGINE_NONE, SIDE_NONE
                reasons.append("transition_hold")
        else:
            state, engine, direction = DE_MR, ENGINE_MR, SIDE_NONE

        just_confirmed = (
            state in TREND_LIVE
            and prev not in TREND_LIVE
            and not self.barrier.required
        ) or (
            state == DE_CLOSING and prev not in {DE_CLOSING} and three_live
        )
        just_event = bool(self.latch.trend_event_id and self.latch.trend_event_id != prev_event)
        dec = self._emit(state, engine, direction, ev, now_ms, reasons, just_confirmed=just_confirmed, just_event=just_event)
        return dec

    def note_close_intent(self, symbol: str, client_order_id: str) -> None:
        if not self.latch.trend_event_id:
            return
        self.barrier.close_intents[str(symbol).upper()] = str(client_order_id)
        self.latch.close_issued_event = self.latch.trend_event_id

    def already_issued_closes(self, event_id: str) -> bool:
        return bool(event_id) and self.latch.close_issued_event == event_id

    def already_adopted(self, event_id: str) -> bool:
        return bool(event_id) and self.latch.adopted_event == event_id

    def mark_adopted(self, event_id: str) -> None:
        self.latch.adopted_event = str(event_id or "")

    def _enter_or_hold_trend(
        self,
        ev: MajorTrendSnapshot,
        want: str,
        pos: list[PositionView],
        unknown_symbols: Iterable[str],
        now_ms: int,
        reasons: list[str],
        *,
        reverse_hit: bool,
    ) -> tuple[str, str, str, list[str]]:
        if reverse_hit or (self.latch.direction not in {SIDE_NONE, want} and self.latch.state in TREND_LIVE):
            self.latch.trend_event_id = str(ev.event_id or self.latch.trend_event_id)
            self.latch.direction = want
            self.latch.close_issued_event = ""
            self.latch.adopted_event = ""
            reasons.append("reverse_trend_new_event")
        if not self.latch.trend_event_id or ev.new_event:
            self.latch.trend_event_id = str(ev.event_id or self.latch.trend_event_id)
            self.latch.confirmed_at_ms = now_ms
        self.latch.direction = want
        held_s = 0.0
        if self.latch.confirmed_at_ms and now_ms:
            held_s = max(0.0, (now_ms - self.latch.confirmed_at_ms) / 1000.0)
        level = grade_trend_level(ev, held_s=held_s)
        self.latch.trend_level = level
        self.barrier = refresh_barrier(
            self.barrier,
            event_id=self.latch.trend_event_id,
            want_side=want,
            positions=pos,
            unknown_symbols=unknown_symbols,
            query_ok=bool(getattr(self, "_positions_query_ok", True)),
            source=str(getattr(self, "_positions_source", "exchange") or "exchange"),
        )
        if self.barrier.pending_symbols:
            reasons.append("close_barrier_required")
            return DE_CLOSING, ENGINE_NONE, want, reasons
        if not self.barrier.allows_trend_opens():
            reasons.append("close_barrier_unknown")
            return DE_CLOSING, ENGINE_NONE, want, reasons
        reasons.append(f"trend_level={level}")
        st = { "LOW": DE_TREND_LOW, "MEDIUM": DE_TREND_MED, "HIGH": DE_TREND_HIGH}[level]
        return st, ENGINE_TREND, want, reasons

    def _hold_trend(
        self,
        ev: MajorTrendSnapshot,
        now_ms: int,
        pos: list[PositionView],
        unknown_symbols: Iterable[str],
        reasons: list[str],
    ) -> tuple[str, str, str, list[str]]:
        want = self.latch.direction
        if self._trend_invalid(ev):
            return self._begin_exit(ev, pos, unknown_symbols, now_ms, reasons)
        held_s = 0.0
        if self.latch.confirmed_at_ms and now_ms:
            held_s = max(0.0, (now_ms - self.latch.confirmed_at_ms) / 1000.0)
        level = grade_trend_level(ev, held_s=held_s) if ev.data_ok else (self.latch.trend_level or "LOW")
        # Downgrade only; never jump to MR from here.
        rank = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}
        cur = rank.get(self.latch.trend_level or "LOW", 1)
        nxt = rank.get(level, 1)
        if nxt < cur:
            self.latch.trend_level = level
            reasons.append(f"downgrade_to={level}")
        elif nxt > cur:
            self.latch.trend_level = level
            reasons.append(f"upgrade_to={level}")
        self.barrier = refresh_barrier(
            self.barrier,
            event_id=self.latch.trend_event_id,
            want_side=want,
            positions=pos,
            unknown_symbols=unknown_symbols,
            query_ok=bool(getattr(self, "_positions_query_ok", True)),
            source=str(getattr(self, "_positions_source", "exchange") or "exchange"),
        )
        if self.barrier.pending_symbols:
            reasons.append("close_barrier_required")
            return DE_CLOSING, ENGINE_NONE, want, reasons
        if not self.barrier.allows_trend_opens():
            reasons.append("close_barrier_unknown")
            st = {"LOW": DE_TREND_LOW, "MEDIUM": DE_TREND_MED, "HIGH": DE_TREND_HIGH}[self.latch.trend_level or "LOW"]
            return st, ENGINE_TREND, want, reasons
        st = {"LOW": DE_TREND_LOW, "MEDIUM": DE_TREND_MED, "HIGH": DE_TREND_HIGH}[self.latch.trend_level or "LOW"]
        return st, ENGINE_TREND, want, reasons

    def _begin_exit(
        self,
        ev: MajorTrendSnapshot,
        pos: list[PositionView],
        unknown_symbols: Iterable[str],
        now_ms: int,
        reasons: list[str],
    ) -> tuple[str, str, str, list[str]]:
        want = self.latch.direction
        # Exit flatten: every remaining position is "opposite" to flat.
        exit_views = [
            PositionView(symbol=p.symbol, side=p.side, qty=p.qty, origin_engine=p.origin_engine)
            for p in pos if abs(float(p.qty or 0.0)) > 1e-12
        ]
        # Treat all open as pending for full flatten (want_side NONE → refresh sees no opp).
        pending = tuple(sorted({p.symbol.upper() for p in exit_views}))
        unk = tuple(sorted({str(x).upper() for x in unknown_symbols if x}))
        qok = bool(getattr(self, "_positions_query_ok", True))
        self.barrier = CloseBarrier(
            event_id=self.latch.trend_event_id,
            want_side=SIDE_NONE,
            required=bool(pending or unk or (not qok)),
            confirmed_flat=bool(qok and not pending and not unk),
            pending_symbols=pending,
            unknown_symbols=unk,
            close_intents=dict(self.barrier.close_intents),
            last_reconcile_ts=time.time(),
            query_ok=qok,
            source=str(getattr(self, "_positions_source", "exchange") or "exchange"),
        )
        if self.barrier.required:
            reasons.append("trend_exit_closing")
            return DE_CLOSING, ENGINE_NONE, want, reasons
        reasons.append("trend_exit_transition")
        self.latch.state = DE_TRANSITION
        return DE_TRANSITION, ENGINE_NONE, SIDE_NONE, reasons

    def _trend_invalid(self, ev: MajorTrendSnapshot) -> bool:
        if ev.just_exited:
            return True
        if ev.is_major:
            return False
        return False

    def _transition_stable(self, ev: MajorTrendSnapshot) -> bool:
        if ev.impulse_ok or ev.is_major or ev.is_shock:
            return False
        if abs(float(ev.btc_return_180s or 0.0)) >= 0.012:
            return False
        if float(ev.align_ratio or 0.0) >= 0.45:
            return False
        if float(ev.btc_volume_ratio or 0.0) >= 2.0 and float(ev.market_volume_ratio or 0.0) >= 1.8:
            return False
        return True

    def _emit(
        self,
        state: str,
        engine: str,
        direction: str,
        ev: MajorTrendSnapshot,
        now_ms: int,
        reasons: list[str],
        *,
        just_confirmed: bool = False,
        just_event: bool = False,
    ) -> DecisionV2:
        level = self.latch.trend_level if state in TREND_LIVE | {DE_CLOSING} else ""
        rb, lev, nsym = _budget(level) if level else (0.0, 0.0, 0)
        try:
            from engine.trend.leverage import (
                level_exchange_leverage,
                liq_buffer_ratio,
                min_exchange_leverage,
            )
            req_lev = int(level_exchange_leverage(level)) if level else 0
            min_lev = int(min_exchange_leverage()) if level else 20
            liq_ratio = float(liq_buffer_ratio()) if level else 2.0
        except Exception:
            req_lev = {"LOW": 20, "MEDIUM": 30, "HIGH": 50}.get(str(level or ""), 0)
            min_lev = 20
            liq_ratio = 2.0
        entry_stage = float(LEVEL_ENTRY_STAGE.get(str(level or ""), 0.0)) if level else 0.0
        if state == DE_CLOSING:
            engine = ENGINE_NONE
            rb, lev, nsym = 0.0, 0.0, 0
            req_lev = 0
            entry_stage = 0.0
        barrier_flag = self.barrier.barrier_flag(trend_live=state in TREND_LIVE | {DE_CLOSING})
        if state == DE_CLOSING and barrier_flag == "NONE":
            barrier_flag = "REQUIRED" if self.barrier.required else barrier_flag
        if state in TREND_LIVE and barrier_flag == "REQUIRED":
            state = DE_CLOSING
            engine = ENGINE_NONE
        if state in TREND_LIVE and barrier_flag == "UNKNOWN":
            engine = ENGINE_TREND
        opp_pol = "CLOSE_ALL" if state in TREND_LIVE | {DE_CLOSING} else "HOLD"
        mr_pol = "CANCEL_ALL" if state in TREND_LIVE | {DE_CLOSING, DE_CANDIDATE} else "KEEP"
        same_pol = "ADOPT_OR_RESIZE" if state in TREND_LIVE else "KEEP"
        if state == DE_CANDIDATE:
            opp_pol = "HOLD"
            mr_pol = "CANCEL_REVERSE"
        if state == DE_SHOCK:
            opp_pol = "PROTECT"
            mr_pol = "CANCEL_ALL"
        changed = (
            state != self.last.state
            or engine != self.last.engine
            or direction != self.last.direction
            or self.latch.trend_event_id != self.last.trend_event_id
            or level != self.last.trend_level
            or barrier_flag != self.last.close_barrier
        )
        did = self.latch.last_decision_id
        if changed or not did:
            did = f"pd_{uuid.uuid4().hex[:12]}"
            self.latch.last_decision_id = did
        self.latch.state = state
        if direction != SIDE_NONE:
            self.latch.direction = direction
        dec = DecisionV2(
            decision_id=did,
            as_of_ms=now_ms,
            state=state,
            engine=engine,
            direction=direction if state != DE_TRANSITION else SIDE_NONE,
            trend_event_id=self.latch.trend_event_id,
            trend_level=level,
            risk_budget_multiplier=rb,
            leverage_cap_multiplier=lev,
            requested_exchange_leverage=req_lev,
            capital_multiplier=rb,
            entry_stage_multiplier=entry_stage,
            minimum_exchange_leverage=min_lev,
            required_liquidation_buffer_ratio=liq_ratio,
            max_symbols=nsym,
            opposite_position_policy=opp_pol,
            mr_pending_policy=mr_pol,
            same_direction_position_policy=same_pol,
            close_barrier=barrier_flag,
            just_confirmed=just_confirmed,
            just_event=just_event,
            evidence_snapshot={
                "btc_return_180s": ev.btc_return_180s,
                "ready_symbols": ev.ready_symbols,
                "aligned_symbols": ev.aligned_count,
                "market_median_return": ev.market_median_return,
                "btc_volume_ratio": ev.btc_volume_ratio,
                "market_volume_ratio": ev.market_volume_ratio,
                "impulse_ok": ev.impulse_ok,
                "resonance_ok": ev.resonance_ok,
                "volume_ok": ev.volume_ok,
            },
            reason_codes=tuple(reasons),
        )
        self.last = dec
        return dec
