"""ENGINE_HANDOVER_V1 — who may open, not a new market detector.

Priority:
    1. DATA HEALTH
    2. BTC SHARP TURN          (unchanged, elsewhere)
    3. BTC REVERSAL            (this module consumes the snapshot)
    4. BOOK_SPINE
    5. COMPOSITE REGIME
    6. ENTRY ENGINE

Reversal seizes authority. Trend engine still picks symbols.
UNKNOWN / stale facts are not RANGE. They block every new entry.
Existing lots keep origin_engine; adverse MR lots are only tagged.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

ST_MR_ELIGIBLE = "MR_ELIGIBLE"
ST_REVERSAL_DETECTED = "REVERSAL_DETECTED"
ST_MR_COUNTERSIDE_BLOCKED = "MR_COUNTERSIDE_BLOCKED"
ST_TREND_HANDOVER = "TREND_HANDOVER"
ST_TREND_ACTIVE = "TREND_ACTIVE"
ST_TREND_DECAY = "TREND_DECAY"
ST_CHOP_CONFIRMED = "CHOP_CONFIRMED"

REL_ADVERSE = "ADVERSE_REVERSAL"
GOV_REVERSAL = "BTC_REVERSAL"

DIR_UP = "UP"
DIR_DOWN = "DOWN"
DIR_CHOP = "CHOP"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def _env_int(name: str, default: int, *, min_v: int = 0) -> int:
    try:
        n = int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        n = int(default)
    return max(min_v, n)


def _env_truthy(name: str, default: str = "1") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def enabled() -> bool:
    return _env_truthy("V5_ENGINE_HANDOVER_ENABLE", "1")


def _phase_of(rev_state: str) -> str:
    s = str(rev_state or "NONE").upper()
    if s.startswith("CONFIRMED_"):
        return "CONFIRMED"
    if s.startswith("CONFIRMING_"):
        return "CONFIRMING"
    if s.startswith("CANDIDATE_"):
        return "CANDIDATE"
    return "NONE"


def _dir_of(rev_state: str, fallback: str = DIR_CHOP) -> str:
    s = str(rev_state or "").upper()
    if s.endswith("_UP"):
        return DIR_UP
    if s.endswith("_DOWN"):
        return DIR_DOWN
    fb = str(fallback or DIR_CHOP).upper()
    return fb if fb in {DIR_UP, DIR_DOWN} else DIR_CHOP


def _norm_side(side: str) -> str:
    s = str(side or "").upper().strip()
    if s in {"BUY", "LONG"}:
        return "LONG"
    if s in {"SELL", "SHORT"}:
        return "SHORT"
    return s


def _want_side(direction: str) -> str:
    if direction == DIR_DOWN:
        return "SHORT"
    if direction == DIR_UP:
        return "LONG"
    return ""


def _live_trading_process() -> bool:
    live = os.environ.get("LIVE_TRADING", "").strip().lower()
    pin = os.environ.get("V5_LIVE_CONFIG_PIN", "").strip().lower()
    return live in {"1", "true", "yes", "y", "on"} or pin in {"1", "true", "yes", "y", "on"}


def _age_from_epoch(raw: Any, now_s: float) -> float:
    """Unix seconds or ms → age in seconds. Unknown clocks return -1."""
    try:
        v = float(raw or 0.0)
    except (TypeError, ValueError):
        return -1.0
    if v > 1_000_000_000_000:
        return now_s - (v / 1000.0)
    if v > 1_000_000_000:
        return now_s - v
    return -1.0


def collect_facts(*, now: float | None = None) -> dict[str, Any]:
    """Read existing managers only. Missing live feeds stay test-safe (fresh).

    Live process (LIVE_TRADING / V5_LIVE_CONFIG_PIN) is fail-closed until
    portfolio and BTC quality have a live snapshot. DecisionV2 (ticker path)
    is a freshness bonus; a persisted 14h-old as_of is not a live snapshot.
    The 3m portfolio clock can satisfy the decision requirement.
    Tests keep the RANGE+fresh default so they do not need a live runtime.
    """
    now_s = float(now if now is not None else time.time())
    live = _live_trading_process()
    facts = {
        "ts": now_s,
        "facts_fresh": True,
        "fresh_reasons": [],
        "rev_state": "NONE",
        "rev_dir": DIR_CHOP,
        "spine_state": "CHOP",
        "regime": "RANGE",
        "decision_age_s": -1.0,
        "btc_quality": "",
    }
    stale_s = _env_float("V5_HANDOVER_DECISION_STALE_S", 180.0)

    try:
        from engine.btc_reversal import BtcReversalManager
        snap = BtcReversalManager.get().snapshot()
        facts["rev_state"] = str(getattr(snap, "state", "") or "NONE")
        facts["rev_dir"] = str(getattr(snap, "direction", "") or DIR_CHOP)
    except Exception:
        pass

    try:
        from engine.book_spine import BookSpineManager
        spine = BookSpineManager.get().snapshot()
        facts["spine_state"] = str(getattr(spine, "state", "") or "CHOP")
    except Exception:
        pass

    got_portfolio = False
    portfolio_dec: Any = None
    try:
        from engine.orthogonal.runtime import last_portfolio_decision
        dec = last_portfolio_decision()
        if dec is not None:
            got_portfolio = True
            portfolio_dec = dec
            regime = str(getattr(dec, "portfolio_regime", "") or "")
            if regime:
                facts["regime"] = regime
            reasons = [str(x) for x in (getattr(dec, "reason_codes", ()) or ())]
            if regime == "UNKNOWN" or any("BTC_DATA_UNKNOWN" in r for r in reasons):
                facts["facts_fresh"] = False
                facts["fresh_reasons"].append("REGIME_UNKNOWN")
    except Exception:
        got_portfolio = False
        portfolio_dec = None
    if live and not got_portfolio:
        facts["facts_fresh"] = False
        facts["regime"] = "UNKNOWN"
        facts["fresh_reasons"].append("STARTUP_NO_PORTFOLIO")

    try:
        from engine.orthogonal.btc_quality import get_btc_quality
        q = get_btc_quality()
        st = getattr(q, "state", q)
        quality = str(getattr(st, "quality", "") or "")
        last_ts = int(getattr(st, "last_btc_ts", 0) or 0)
        facts["btc_quality"] = quality
        if last_ts > 0 and quality in {"UNKNOWN", "STALE"}:
            facts["facts_fresh"] = False
            facts["fresh_reasons"].append("BTC_FACT_STALE")
        elif live and (last_ts <= 0 or quality in {"", "UNKNOWN", "STALE"}):
            facts["facts_fresh"] = False
            facts["fresh_reasons"].append("STARTUP_NO_BTC")
    except Exception:
        if live:
            facts["facts_fresh"] = False
            facts["fresh_reasons"].append("STARTUP_NO_BTC")

    got_decision = False
    try:
        from engine.orthogonal.runtime import last_decision_v2
        dv = last_decision_v2()
        as_of = 0
        if dv is not None:
            as_of = int(getattr(dv, "as_of_ms", 0) or 0)
        if as_of > 1_000_000_000_000:
            age = now_s - (as_of / 1000.0)
            facts["decision_age_s"] = round(age, 1)
            if 0.0 <= age <= stale_s:
                got_decision = True
    except Exception:
        got_decision = False
    if not got_decision and portfolio_dec is not None:
        regime_now = str(facts.get("regime") or "")
        # _LAST_PORTFOLIO_DECISION is process-local (not restored from persist).
        # effective_at only moves on engine switch, so it is not a freshness clock.
        if regime_now and regime_now != "UNKNOWN":
            got_decision = True
            pf_age = _age_from_epoch(getattr(portfolio_dec, "effective_at", 0) or 0, now_s)
            if float(facts["decision_age_s"] or -1.0) < 0 and pf_age >= 0:
                facts["decision_age_s"] = round(pf_age, 1)
    if live and not got_decision:
        facts["facts_fresh"] = False
        v2_age = float(facts["decision_age_s"] or -1.0)
        if v2_age > stale_s:
            facts["fresh_reasons"].append("DECISION_ENGINE_STALE")
        else:
            facts["fresh_reasons"].append("STARTUP_NO_DECISION")

    return facts


def step_handover(
    state: str,
    *,
    rev_phase: str,
    rev_dir: str,
    spine_state: str,
    regime: str,
    age_s: float,
) -> str:
    """Enter trend fast; return to MR only after chop is proven."""
    st = str(state or ST_MR_ELIGIBLE)
    decay_s = _env_float("V5_HANDOVER_TREND_DECAY_S", 720.0)
    chop_s = _env_float("V5_HANDOVER_CHOP_CONFIRM_S", 360.0)
    spine = str(spine_state or "CHOP").upper()
    regime_u = str(regime or "").upper()
    chop_ok = spine in {"", "CHOP"} and regime_u in {"", "RANGE"}

    if rev_phase == "CONFIRMED" and rev_dir in {DIR_UP, DIR_DOWN}:
        # BTC_REVERSAL is evidence, not an engine selector.
        if regime_u in {"TREND_UP", "TREND_DOWN", "MAJOR_TREND_UP", "MAJOR_TREND_DOWN"}:
            if st in {ST_TREND_ACTIVE, ST_TREND_HANDOVER}:
                return ST_TREND_ACTIVE
            return ST_TREND_HANDOVER if st != ST_TREND_HANDOVER else ST_TREND_ACTIVE
        if st in {ST_TREND_ACTIVE, ST_TREND_HANDOVER}:
            return ST_TREND_DECAY
        return ST_MR_ELIGIBLE

    if rev_phase == "CONFIRMING" and rev_dir in {DIR_UP, DIR_DOWN}:
        if regime_u in {"TREND_UP", "TREND_DOWN", "MAJOR_TREND_UP", "MAJOR_TREND_DOWN"}:
            if st in {ST_TREND_ACTIVE, ST_TREND_HANDOVER}:
                return st
            return ST_MR_COUNTERSIDE_BLOCKED
        return ST_MR_ELIGIBLE

    if rev_phase == "CANDIDATE" and rev_dir in {DIR_UP, DIR_DOWN}:
        if regime_u in {"TREND_UP", "TREND_DOWN", "MAJOR_TREND_UP", "MAJOR_TREND_DOWN"}:
            if st in {ST_TREND_ACTIVE, ST_TREND_HANDOVER, ST_MR_COUNTERSIDE_BLOCKED}:
                return st
            return ST_REVERSAL_DETECTED
        return ST_MR_ELIGIBLE

    # Reversal gone: decay back, do not snap to MR.
    if st in {ST_TREND_ACTIVE, ST_TREND_HANDOVER}:
        return ST_TREND_DECAY
    if st == ST_TREND_DECAY:
        if chop_ok and age_s + 1e-9 >= decay_s:
            return ST_CHOP_CONFIRMED
        return ST_TREND_DECAY
    if st == ST_CHOP_CONFIRMED:
        if chop_ok and age_s + 1e-9 >= chop_s:
            return ST_MR_ELIGIBLE
        if not chop_ok:
            return ST_TREND_DECAY
        return ST_CHOP_CONFIRMED
    if st in {ST_REVERSAL_DETECTED, ST_MR_COUNTERSIDE_BLOCKED}:
        return ST_MR_ELIGIBLE
    return ST_MR_ELIGIBLE


@dataclass
class HandoverSnapshot:
    ts: float = 0.0
    state: str = ST_MR_ELIGIBLE
    facts_fresh: bool = True
    fresh_reasons: tuple[str, ...] = ()
    rev_state: str = "NONE"
    rev_dir: str = DIR_CHOP
    spine_state: str = "CHOP"
    regime: str = "RANGE"
    decision_age_s: float = -1.0
    btc_quality: str = ""
    age_s: float = 0.0
    reason: str = "init"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["fresh_reasons"] = list(self.fresh_reasons)
        d["name"] = "ENGINE_HANDOVER"
        return d


def empty_snapshot(ts: float = 0.0, reason: str = "init") -> HandoverSnapshot:
    if _live_trading_process():
        return HandoverSnapshot(
            ts=float(ts or 0.0),
            facts_fresh=False,
            regime="UNKNOWN",
            reason="startup",
        )
    return HandoverSnapshot(ts=float(ts or 0.0), reason=str(reason or ""))


def mr_entry_allowed(side: str, snap: HandoverSnapshot | None) -> bool:
    if not enabled():
        return True
    if snap is None:
        return True
    if not snap.facts_fresh:
        return False
    regime = str(snap.regime or "RANGE").upper()
    if regime in {"TREND_UP", "TREND_DOWN", "MAJOR_TREND_UP", "MAJOR_TREND_DOWN"}:
        return False
    spine = str(snap.spine_state or "CHOP").upper()
    if spine not in {"", "CHOP"} and spine.startswith(("CLEAR_", "STRONG_")):
        # In a RANGE portfolio the spine is directional evidence, not TREND
        # ownership.  Blocking both sides here creates a dead zone when P0
        # allows aligned MR but no trend grant exists.  Keep vetoing only the
        # counter-spine side; the downstream P0/permission gates remain
        # authoritative for aligned entries.
        sd = _norm_side(side)
        if spine.endswith("_UP") and sd == "SHORT":
            return False
        if spine.endswith("_DOWN") and sd == "LONG":
            return False
    if snap.state in {ST_TREND_HANDOVER, ST_TREND_ACTIVE, ST_TREND_DECAY, ST_MR_COUNTERSIDE_BLOCKED}:
        return False
    return True


def trend_entry_eligible(side: str, snap: HandoverSnapshot | None) -> bool:
    """True = candidate right only. False = this overlay vetoes that TREND side.

    When reversal is NONE, return True so Major Trend / portfolio TREND
    keep their own gates. Handover does not invent a new trend detector.
    """
    if not enabled() or snap is None:
        return True
    if not snap.facts_fresh:
        return False
    sd = _norm_side(side)
    phase = _phase_of(snap.rev_state)
    want = _want_side(snap.rev_dir)
    regime = str(snap.regime or "RANGE").upper()
    trend_grade = regime in {"TREND_UP", "TREND_DOWN", "MAJOR_TREND_UP", "MAJOR_TREND_DOWN"}
    if phase == "CONFIRMED" or snap.state in {ST_TREND_HANDOVER, ST_TREND_ACTIVE}:
        if not trend_grade:
            return False
        return bool(want) and sd == want
    if phase == "CONFIRMING":
        # Early reversal is a trend only after the engine has already named
        # that side. A confirming wiggle on a range book still opens nothing.
        if trend_grade and want and sd == want:
            return True
        return False
    return True


def reversal_is_confirmed(snap: HandoverSnapshot | None) -> bool:
    if snap is None:
        return False
    return _phase_of(snap.rev_state) == "CONFIRMED" and snap.rev_dir in {DIR_UP, DIR_DOWN}


def blocks_all_new_entry(snap: HandoverSnapshot | None) -> bool:
    if not enabled() or snap is None:
        return False
    return not bool(snap.facts_fresh)


def mark_adverse_reversal(pos: Any) -> bool:
    """Tag an existing lot. Never rewrite origin_engine."""
    if pos is None:
        return False
    origin = str(getattr(pos, "origin_engine", "") or getattr(pos, "engine_source", "") or "").upper()
    if origin == "TREND":
        return False
    try:
        pos.market_relation = REL_ADVERSE
        pos.exit_governor = GOV_REVERSAL
    except Exception:
        return False
    return True


class EngineHandoverManager:
    _instance: EngineHandoverManager | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._snap = empty_snapshot()
        self._state = ST_MR_ELIGIBLE
        self._state_since = 0.0

    @classmethod
    def get(cls) -> "EngineHandoverManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = None

    def snapshot(self) -> HandoverSnapshot:
        with self._mu:
            return HandoverSnapshot(**asdict(self._snap))

    def evaluate(self, *, ts: float | None = None, facts: dict[str, Any] | None = None) -> HandoverSnapshot:
        raw = facts if facts is not None else collect_facts(now=ts)
        now = float(raw.get("ts") or ts or time.time())
        with self._mu:
            rev_state = str(raw.get("rev_state") or "NONE")
            rev_dir = _dir_of(rev_state, str(raw.get("rev_dir") or DIR_CHOP))
            phase = _phase_of(rev_state)
            age = max(0.0, now - self._state_since) if self._state_since else 0.0
            nxt = step_handover(
                self._state,
                rev_phase=phase,
                rev_dir=rev_dir,
                spine_state=str(raw.get("spine_state") or "CHOP"),
                regime=str(raw.get("regime") or "RANGE"),
                age_s=age,
            )
            if nxt != self._state:
                self._state_since = now
                age = 0.0
            self._state = nxt
            reasons = tuple(raw.get("fresh_reasons") or ())
            self._snap = HandoverSnapshot(
                ts=now,
                state=nxt,
                facts_fresh=bool(raw.get("facts_fresh", True)),
                fresh_reasons=reasons,
                rev_state=rev_state,
                rev_dir=rev_dir,
                spine_state=str(raw.get("spine_state") or "CHOP"),
                regime=str(raw.get("regime") or "RANGE"),
                decision_age_s=float(raw.get("decision_age_s") or -1.0),
                btc_quality=str(raw.get("btc_quality") or ""),
                age_s=round(age, 1),
                reason="|".join((nxt,) + reasons) if reasons else nxt,
            )
            return HandoverSnapshot(**asdict(self._snap))


def evaluate_open_overlay(*, engine: str, side: str, snap: HandoverSnapshot | None = None) -> tuple[bool, str]:
    if not enabled():
        return True, "OK"
    ho = snap if snap is not None else EngineHandoverManager.get().snapshot()
    if blocks_all_new_entry(ho):
        why = ",".join(ho.fresh_reasons) or "FACTS_STALE"
        return False, f"Handover_FactsStale({why})"
    src = str(engine or "").upper().strip() or "MR"
    if src == "MR":
        if not mr_entry_allowed(side, ho):
            return False, (
                f"Handover_MrRevoked({ho.state},rev={ho.rev_state},"
                f"spine={ho.spine_state},regime={ho.regime})"
            )
        return True, "OK"
    if src == "TREND":
        if not trend_entry_eligible(side, ho):
            return False, f"Handover_TrendBlocked({ho.state},rev={ho.rev_state},side={side})"
        return True, "OK"
    return True, "OK"
