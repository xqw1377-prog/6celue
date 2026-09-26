"""TrendPositionManager: independent lifecycle. Does not call 4H MR."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable

from engine.orthogonal.constants import is_btc_symbol
from engine.orthogonal.decision_engine import DE_CLOSING, DE_TRANSITION, TREND_LIVE
from engine.orthogonal.rolling_book import SymbolWindow
from engine.trend.book import TrendPerformanceBook
from engine.trend.capital import (
    CLUSTER_ID,
    STAGE_FAST,
    STAGE_FOLLOW,
    STAGE_PULLBACK,
    TrendLeg,
    allowed_stage,
    apply_leg_sizing,
    build_legs,
    intent_signal_id,
    stage_budget_frac,
)
from engine.trend.mandate import TrendMandate, mandate_ready
from engine.trend.policies import can_add, downgrade_exit_count, hold_action, omega_scales_first_leg
from engine.trend.ranker import RankedCoin, rank_universe, select_basket

_ENGINE: "TrendEngine | None" = None


@dataclass
class TradePlan:
    event_id: str
    stage: str
    lifecycle: str
    direction: str
    level: str
    cluster_id: str = CLUSTER_ID
    legs: list[TrendLeg] = field(default_factory=list)
    drop_symbols: list[str] = field(default_factory=list)
    rejected_symbols: list[str] = field(default_factory=list)
    exit_all: bool = False
    skip_reason: str = ""
    ranked: list[RankedCoin] = field(default_factory=list)
    equity_used: float = 0.0
    available_balance: float = 0.0
    equity_ts: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.skip_reason and (bool(self.legs) or self.exit_all or bool(self.drop_symbols))


def get_trend_engine() -> "TrendEngine":
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = TrendEngine()
    return _ENGINE


def reset_trend_engine_for_tests() -> "TrendEngine":
    global _ENGINE
    _ENGINE = TrendEngine()
    return _ENGINE


class TrendEngine:
    """Armed only after Decision v2 confirms direction/level and barrier PASSED."""

    def __init__(self) -> None:
        self.book = TrendPerformanceBook()

    def event_closed(self, event_id: str) -> bool:
        row = self.book.get(event_id)
        return bool(row and row.lifecycle == "CLOSED")

    def plan_entry(
        self,
        mandate: TrendMandate | None,
        windows: dict[str, SymbolWindow],
        *,
        data_ready: bool = True,
        account_ready: bool = True,
        kill_switch: bool = False,
        protection_ready: bool = True,
        whitelist: Iterable[str] | None = None,
        omega: float = 0.0,
        stage: str = STAGE_FAST,
        equity: float | None = None,
        available_balance: float | None = None,
        existing_notional: float = 0.0,
        equity_ts: float = 0.0,
    ) -> TradePlan:
        already = False
        if mandate is not None:
            already = self.event_closed(mandate.trend_event_id)
            if stage == STAGE_FAST and self.book.stage_done(mandate.trend_event_id, STAGE_FAST):
                already = True
        ok, why = mandate_ready(
            mandate,
            data_ready=data_ready,
            account_ready=account_ready,
            kill_switch=kill_switch,
            protection_ready=protection_ready,
            already_executed=already,
        )
        if not ok or mandate is None:
            return TradePlan(
                event_id=str(getattr(mandate, "trend_event_id", "") or ""),
                stage=stage,
                lifecycle="ARMED",
                direction=str(getattr(mandate, "direction", "") or ""),
                level=str(getattr(mandate, "trend_level", "") or ""),
                skip_reason=why,
            )
        if str(mandate.decision_state or "") not in TREND_LIVE:
            return TradePlan(
                event_id=mandate.trend_event_id,
                stage=stage,
                lifecycle="ARMED",
                direction=mandate.direction,
                level=mandate.trend_level,
                skip_reason="not_trend_live",
            )
        self.book.open_event(mandate)
        self.book.set_lifecycle(mandate.trend_event_id, "SELECTING")
        ranked = rank_universe(windows or {}, mandate, whitelist=whitelist)
        basket = select_basket(ranked, mandate)
        if not basket:
            return TradePlan(
                event_id=mandate.trend_event_id,
                stage=stage,
                lifecycle="SELECTING",
                direction=mandate.direction,
                level=mandate.trend_level,
                ranked=ranked,
                skip_reason="empty_basket",
            )
        if not any(c.role == "ANCHOR" or is_btc_symbol(c.symbol) for c in basket):
            return TradePlan(
                event_id=mandate.trend_event_id,
                stage=stage,
                lifecycle="SELECTING",
                direction=mandate.direction,
                level=mandate.trend_level,
                ranked=ranked,
                skip_reason="no_anchor",
            )
        scale = omega_scales_first_leg(omega) if stage == STAGE_FAST else 1.0
        legs = build_legs(basket, mandate, stage=stage)
        if scale < 1.0:
            from engine.trend.capital import _copy_leg

            legs = [_copy_leg(lg, risk_budget_used=lg.risk_budget_used * scale) for lg in legs]
        if not legs:
            return TradePlan(
                event_id=mandate.trend_event_id,
                stage=stage,
                lifecycle="SELECTING",
                direction=mandate.direction,
                level=mandate.trend_level,
                ranked=ranked,
                skip_reason="no_legs",
            )
        sized, rejected, cluster_why = apply_leg_sizing(
            legs,
            mandate,
            equity=equity,
            available_balance=available_balance,
            existing_notional=existing_notional,
        )
        rejected_syms = [x.symbol for x in rejected]
        if not sized:
            return TradePlan(
                event_id=mandate.trend_event_id,
                stage=stage,
                lifecycle="SELECTING",
                direction=mandate.direction,
                level=mandate.trend_level,
                ranked=ranked,
                rejected_symbols=rejected_syms,
                skip_reason=cluster_why or "SYMBOL_REJECTED_LIQUIDATION_BUFFER",
                equity_used=float(equity or 0.0),
                available_balance=float(available_balance or 0.0),
                equity_ts=float(equity_ts or 0.0),
            )
        if not any(lg.role == "ANCHOR" or is_btc_symbol(lg.symbol) for lg in sized):
            return TradePlan(
                event_id=mandate.trend_event_id,
                stage=stage,
                lifecycle="SELECTING",
                direction=mandate.direction,
                level=mandate.trend_level,
                ranked=ranked,
                rejected_symbols=rejected_syms,
                skip_reason="no_anchor",
            )
        self.book.set_lifecycle(mandate.trend_event_id, "ENTERING")
        return TradePlan(
            event_id=mandate.trend_event_id,
            stage=stage,
            lifecycle="ENTERING",
            direction=mandate.direction,
            level=mandate.trend_level,
            legs=sized,
            rejected_symbols=rejected_syms,
            ranked=ranked,
            equity_used=float(equity or 0.0),
            available_balance=float(available_balance or 0.0),
            equity_ts=float(equity_ts or 0.0),
        )

    def plan_add(
        self,
        mandate: TrendMandate | None,
        windows: dict[str, SymbolWindow],
        *,
        stage: str,
        cluster_upnl: float,
        protections_ok: bool,
        remaining_budget: float,
        resonance_ok: bool,
        volume_ok: bool,
        btc_giveback: bool,
        account_unknown: bool = False,
        whitelist: Iterable[str] | None = None,
        equity: float | None = None,
        available_balance: float | None = None,
        existing_notional: float = 0.0,
        equity_ts: float = 0.0,
    ) -> TradePlan:
        if mandate is None:
            return TradePlan("", stage, "HOLDING", "", "", skip_reason="no_mandate")
        already = self.book.stage_done(mandate.trend_event_id, stage)
        ok, why = can_add(
            mandate=mandate,
            stage=stage,
            cluster_upnl=cluster_upnl,
            protections_ok=protections_ok,
            remaining_budget=remaining_budget,
            resonance_ok=resonance_ok,
            volume_ok=volume_ok,
            btc_giveback=btc_giveback,
            already_did_stage=already,
            account_unknown=account_unknown,
        )
        if not ok:
            return TradePlan(
                event_id=mandate.trend_event_id,
                stage=stage,
                lifecycle="HOLDING",
                direction=mandate.direction,
                level=mandate.trend_level,
                skip_reason=why,
            )
        return self.plan_entry(
            mandate,
            windows,
            whitelist=whitelist,
            stage=stage,
            equity=equity,
            available_balance=available_balance,
            existing_notional=existing_notional,
            equity_ts=equity_ts,
        )

    def plan_manage(
        self,
        mandate: TrendMandate | None,
        *,
        open_symbols: list[str],
        scores: dict[str, float] | None = None,
        decaying: bool = False,
        invalid: bool = False,
        reverse: bool = False,
        decision_state: str = "",
        prev_level: str = "",
    ) -> TradePlan:
        st = str(decision_state or getattr(mandate, "decision_state", "") or "")
        level = str(getattr(mandate, "trend_level", "") or prev_level or "LOW")
        eid = str(getattr(mandate, "trend_event_id", "") or "")
        direction = str(getattr(mandate, "direction", "") or "")
        if st in {DE_CLOSING, DE_TRANSITION} or reverse or invalid:
            if eid:
                self.book.set_lifecycle(eid, "EXITING", exit_reason="E4_INVALID" if not reverse else "E5_REVERSE")
            return TradePlan(
                event_id=eid,
                stage="",
                lifecycle="EXITING",
                direction=direction,
                level=level,
                exit_all=True,
                skip_reason="",
            )
        action = hold_action(level, decaying=decaying, invalid=False, reverse=False)
        prev = str(prev_level or "")
        drop: list[str] = []
        if prev and prev != level:
            n_drop = downgrade_exit_count(prev, level, len(open_symbols))
            ranked_open = sorted(
                open_symbols,
                key=lambda s: (0 if is_btc_symbol(s) else 1, -(scores or {}).get(s, 0.0)),
            )
            # drop lowest score, never drop BTC first
            victims = list(reversed(ranked_open))
            for s in victims:
                if is_btc_symbol(s) and len(drop) < n_drop and len(open_symbols) - len(drop) > 1:
                    continue
                if len(drop) >= n_drop:
                    break
                drop.append(s)
            if eid:
                self.book.set_lifecycle(eid, "REDUCING", exit_reason=f"E2_{prev}_TO_{level}")
            return TradePlan(
                event_id=eid,
                stage="",
                lifecycle="REDUCING",
                direction=direction,
                level=level,
                drop_symbols=drop,
            )
        if action == "LOCK_PROFIT":
            if eid:
                self.book.set_lifecycle(eid, "REDUCING", exit_reason="E3_DECAY")
            leaders = [s for s in open_symbols if not is_btc_symbol(s)]
            leaders.sort(key=lambda s: (scores or {}).get(s, 0.0))
            return TradePlan(
                event_id=eid,
                stage="",
                lifecycle="REDUCING",
                direction=direction,
                level=level,
                drop_symbols=leaders[:1],
            )
        if eid:
            row = self.book.get(eid)
            life = "HOLDING"
            if row and STAGE_FAST in row.stages_done and allowed_stage(level, STAGE_FOLLOW):
                if STAGE_FOLLOW not in row.stages_done:
                    life = "BUILDING"
            self.book.set_lifecycle(eid, life)
        return TradePlan(
            event_id=eid,
            stage="",
            lifecycle="HOLDING",
            direction=direction,
            level=level,
        )

    def commit_leg(self, event_id: str, signal_id: str) -> None:
        self.book.mark_intent(event_id, signal_id)

    def commit_stage(self, event_id: str, stage: str, legs: list[TrendLeg]) -> None:
        self.book.mark_stage(event_id, stage, legs)
        row = self.book.get(event_id)
        if row is None:
            return
        level = row.level_history[-1] if row.level_history else ""
        if stage == STAGE_FAST and allowed_stage(level, STAGE_FOLLOW):
            self.book.set_lifecycle(event_id, "BUILDING")
        elif stage in {STAGE_FOLLOW, STAGE_PULLBACK}:
            self.book.set_lifecycle(event_id, "HOLDING")
        else:
            self.book.set_lifecycle(event_id, "PROTECTED")

    def mark_closed(self, event_id: str, *, reason: str = "") -> None:
        self.book.set_lifecycle(event_id, "CLOSED", exit_reason=reason)

    def next_add_stage(self, event_id: str, level: str) -> str:
        if self.book.stage_done(event_id, STAGE_FAST) and allowed_stage(level, STAGE_FOLLOW):
            if not self.book.stage_done(event_id, STAGE_FOLLOW):
                return STAGE_FOLLOW
        if (
            str(level).upper() == "HIGH"
            and self.book.stage_done(event_id, STAGE_FOLLOW)
            and not self.book.stage_done(event_id, STAGE_PULLBACK)
        ):
            return STAGE_PULLBACK
        return ""

    def remaining_budget(self, mandate: TrendMandate) -> float:
        used = 0.0
        row = self.book.get(mandate.trend_event_id)
        if row is not None:
            for st in row.stages_done:
                used = max(used, float(mandate.risk_budget_multiplier) * stage_budget_frac(mandate.trend_level, st))
        return max(0.0, float(mandate.risk_budget_multiplier) - used)

    def signal_id(self, leg: TrendLeg, event_id: str) -> str:
        return intent_signal_id(leg.symbol, event_id, leg.stage, leg.side)

    def to_persist(self) -> dict[str, Any]:
        return self.book.to_persist()

    def load_persist(self, d: dict[str, Any] | None) -> None:
        self.book.load_persist(d)
