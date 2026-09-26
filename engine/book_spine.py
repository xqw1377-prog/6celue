"""BOOK_SPINE_V1 — portfolio direction contract.

Defines which side the book should mainly expose on a 15–60m horizon.
Does not compute a new BTC side. Does not flatten. Does not read position PnL.
BTC_SHOCK and Major Trend stay separate; shock must not rewrite this state.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

MAJORS = ("ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT")

ST_CHOP = "CHOP"
ST_CAND_UP = "CANDIDATE_UP"
ST_CAND_DOWN = "CANDIDATE_DOWN"
ST_CLEAR_UP = "CLEAR_UP"
ST_CLEAR_DOWN = "CLEAR_DOWN"
ST_STRONG_UP = "STRONG_UP"
ST_STRONG_DOWN = "STRONG_DOWN"
ST_DECAY_UP = "DECAYING_UP"
ST_DECAY_DOWN = "DECAYING_DOWN"

DIR_UP = "UP"
DIR_DOWN = "DOWN"
DIR_CHOP = "CHOP"

STR_WEAK = "WEAK"
STR_CLEAR = "CLEAR"
STR_STRONG = "STRONG"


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
    return _env_truthy("V5_BOOK_SPINE_ENABLE", "1")


def _safe(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x:  # NaN
        return default
    return x


def _norm_side(side: str) -> str:
    s = str(side or "").upper().strip()
    if s in {"BUY", "LONG"}:
        return "LONG"
    if s in {"SELL", "SHORT"}:
        return "SHORT"
    return s


@dataclass(frozen=True)
class MarketFacts:
    """Market-only inputs. Positions / PnL / net exposure are forbidden here."""

    ts: float = 0.0
    n_valid: int = 0
    n_up: int = 0
    n_down: int = 0
    up_ratio: float = 0.0
    btc_change_pct: float = 0.0
    btc_session_dir: str = "FLAT"
    btc_structure: str = "FLAT"
    majors_up: int = 0
    majors_down: int = 0
    majors_n: int = 0
    cn_consensus: bool = False
    cn_dir: str = "FLAT"
    session_age_h: float = 0.0
    regime_dir: str = "CHOP"


@dataclass
class BookSpineSnapshot:
    ts: float = 0.0
    state: str = ST_CHOP
    direction: str = DIR_CHOP
    strength: str = STR_WEAK
    age_s: float = 0.0
    confidence: float = 0.0
    obs_dir: str = DIR_CHOP
    consec_ok: int = 0
    consec_fail: int = 0
    up_ratio: float = 0.0
    n_valid: int = 0
    n_same: int = 0
    cn_fresh: bool = False
    cn_invalidated: bool = False
    reason: str = "init"
    # Inventory target is informational in V1 (entry gate only).
    long_slots: int = 4
    short_slots: int = 4

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["name"] = "BOOK_SPINE"
        return d


def empty_snapshot(ts: float = 0.0, reason: str = "init") -> BookSpineSnapshot:
    return BookSpineSnapshot(ts=float(ts or 0.0), reason=str(reason or ""))


def session_fresh(age_h: float, *, max_h: float | None = None) -> bool:
    cap = _env_float("V5_BOOK_SPINE_CN_FRESH_H", 4.0) if max_h is None else float(max_h)
    return 0.0 <= _safe(age_h) <= cap


def cn_invalidated(facts: MarketFacts, want: str) -> bool:
    """Morning 19/24 dies if the live book no longer agrees."""
    floor = _env_float("V5_BOOK_SPINE_BREADTH", 0.65)
    invalidate = max(0.20, floor - 0.20)
    if want == DIR_UP:
        return facts.up_ratio < invalidate or facts.n_down > facts.n_up
    if want == DIR_DOWN:
        return facts.up_ratio > (1.0 - invalidate) or facts.n_up > facts.n_down
    return True


def observe_direction(facts: MarketFacts) -> tuple[str, float, dict[str, Any]]:
    """Score one 5m observation. Current breadth is required; CN is support only."""
    need_n = _env_int("V5_BOOK_SPINE_MIN_VALID", 16, min_v=8)
    floor = _env_float("V5_BOOK_SPINE_BREADTH", 0.65)
    strong_b = _env_float("V5_BOOK_SPINE_STRONG_BREADTH", 0.80)
    detail = {
        "n_valid": facts.n_valid,
        "up_ratio": round(facts.up_ratio, 4),
        "btc_structure": facts.btc_structure,
        "majors": f"{facts.majors_up}/{facts.majors_n}",
        "regime": facts.regime_dir,
        "cn": facts.cn_dir if facts.cn_consensus else "none",
    }
    if facts.n_valid < need_n:
        return DIR_CHOP, 0.0, {**detail, "why": "insufficient_votes"}

    up_votes = 0.0
    dn_votes = 0.0
    # Current breadth is the only authority that can open a lean.
    if facts.up_ratio >= floor:
        up_votes += 2.0 if facts.up_ratio < strong_b else 3.0
    elif facts.up_ratio <= (1.0 - floor):
        dn_votes += 2.0 if facts.up_ratio > (1.0 - strong_b) else 3.0

    if facts.btc_structure == "BULLISH":
        up_votes += 1.0
    elif facts.btc_structure == "BEARISH":
        dn_votes += 1.0

    if facts.majors_n >= 3:
        if facts.majors_up >= 3 and facts.majors_up > facts.majors_down:
            up_votes += 1.0
        elif facts.majors_down >= 3 and facts.majors_down > facts.majors_up:
            dn_votes += 1.0

    if facts.regime_dir == DIR_UP:
        up_votes += 0.5
    elif facts.regime_dir == DIR_DOWN:
        dn_votes += 0.5

    if facts.cn_consensus and session_fresh(facts.session_age_h) and not cn_invalidated(facts, facts.cn_dir):
        if facts.cn_dir == DIR_UP:
            up_votes += 0.5
        elif facts.cn_dir == DIR_DOWN:
            dn_votes += 0.5

    # Breadth must participate. CN / EMA / regime cannot mint a direction alone.
    if facts.up_ratio < floor and facts.up_ratio > (1.0 - floor):
        return DIR_CHOP, max(up_votes, dn_votes) * 10.0, {**detail, "why": "breadth_mixed"}

    if up_votes >= 2.0 and up_votes >= dn_votes + 1.0:
        conf = min(100.0, 40.0 + up_votes * 12.0 + (facts.up_ratio - floor) * 80.0)
        return DIR_UP, conf, {**detail, "why": "lean_up", "votes": up_votes}
    if dn_votes >= 2.0 and dn_votes >= up_votes + 1.0:
        conf = min(100.0, 40.0 + dn_votes * 12.0 + ((1.0 - facts.up_ratio) - floor) * 80.0)
        return DIR_DOWN, conf, {**detail, "why": "lean_down", "votes": dn_votes}
    return DIR_CHOP, max(up_votes, dn_votes) * 10.0, {**detail, "why": "no_majority"}


def _dir_of(state: str) -> str:
    if str(state).endswith("_UP"):
        return DIR_UP
    if str(state).endswith("_DOWN"):
        return DIR_DOWN
    return DIR_CHOP


def _strength_of(state: str) -> str:
    if str(state).startswith("STRONG_"):
        return STR_STRONG
    if str(state).startswith("CLEAR_"):
        return STR_CLEAR
    return STR_WEAK


def _clear(d: str) -> str:
    return ST_CLEAR_UP if d == DIR_UP else ST_CLEAR_DOWN


def _strong(d: str) -> str:
    return ST_STRONG_UP if d == DIR_UP else ST_STRONG_DOWN


def _cand(d: str) -> str:
    return ST_CAND_UP if d == DIR_UP else ST_CAND_DOWN


def _decay(d: str) -> str:
    return ST_DECAY_UP if d == DIR_UP else ST_DECAY_DOWN


def promote_strong(state: str, facts: MarketFacts, obs_dir: str) -> str:
    """STRONG needs live breadth, or CLEAR + fresh un-invalidated CN prior."""
    d = _dir_of(state)
    if d not in {DIR_UP, DIR_DOWN} or obs_dir != d:
        return state
    if state not in {_clear(d), _strong(d)}:
        return state
    strong_b = _env_float("V5_BOOK_SPINE_STRONG_BREADTH", 0.80)
    live_strong = (
        (d == DIR_UP and facts.up_ratio >= strong_b)
        or (d == DIR_DOWN and facts.up_ratio <= (1.0 - strong_b))
    )
    if live_strong:
        return _strong(d)
    cn_ok = (
        facts.cn_consensus
        and facts.cn_dir == d
        and session_fresh(facts.session_age_h)
        and not cn_invalidated(facts, d)
    )
    if cn_ok and state == _clear(d):
        return _strong(d)
    if state == _strong(d) and not live_strong and not cn_ok:
        return _clear(d)
    return state


def step_state(
    state: str,
    obs_dir: str,
    *,
    consec_ok: int,
    consec_fail: int,
    facts: MarketFacts,
) -> tuple[str, int, int]:
    enter_n = _env_int("V5_BOOK_SPINE_ENTER_N", 3, min_v=1)
    exit_n = _env_int("V5_BOOK_SPINE_EXIT_N", 2, min_v=1)
    st = str(state or ST_CHOP)
    cur = _dir_of(st)

    if st == ST_CHOP:
        if obs_dir in {DIR_UP, DIR_DOWN}:
            return _cand(obs_dir), 1, 0
        return ST_CHOP, 0, 0

    if st in {ST_CAND_UP, ST_CAND_DOWN}:
        if obs_dir == cur:
            n = consec_ok + 1
            if n >= enter_n:
                return promote_strong(_clear(cur), facts, obs_dir), n, 0
            return _cand(cur), n, 0
        return ST_CHOP, 0, 0

    if st in {ST_CLEAR_UP, ST_CLEAR_DOWN, ST_STRONG_UP, ST_STRONG_DOWN}:
        if obs_dir == cur:
            nxt = promote_strong(st if st.startswith("STRONG_") or st.startswith("CLEAR_") else _clear(cur), facts, obs_dir)
            return nxt, consec_ok + 1, 0
        # Never jump UP → DOWN. Decay first.
        fail = consec_fail + 1
        if fail >= exit_n:
            return ST_CHOP, 0, fail
        return _decay(cur), consec_ok, fail

    if st in {ST_DECAY_UP, ST_DECAY_DOWN}:
        if obs_dir == cur:
            return promote_strong(_clear(cur), facts, obs_dir), max(consec_ok, 1), 0
        fail = consec_fail + 1
        if fail >= exit_n:
            return ST_CHOP, 0, fail
        return _decay(cur), consec_ok, fail

    return ST_CHOP, 0, 0


def inventory_target(state: str) -> tuple[int, int]:
    """Future budget. V1 does not enforce on existing positions."""
    d = _dir_of(state)
    if state.startswith("STRONG_"):
        return (4, 0) if d == DIR_UP else (0, 4)
    if state.startswith("CLEAR_") or state.startswith("DECAYING_"):
        return (4, 1) if d == DIR_UP else (1, 4)
    return (4, 4)


def blocks_counter_entry(side: str, snap: BookSpineSnapshot) -> bool:
    if not enabled() or snap is None:
        return False
    sd = _norm_side(side)
    if sd not in {"LONG", "SHORT"}:
        return False
    st = str(snap.state or ST_CHOP)
    if st in {ST_CHOP, ST_CAND_UP, ST_CAND_DOWN}:
        return False
    d = _dir_of(st)
    if d == DIR_UP:
        return sd == "SHORT"
    if d == DIR_DOWN:
        return sd == "LONG"
    return False


def collect_market_facts(*, ts: float | None = None) -> MarketFacts:
    """Read existing managers only. Never look at open positions."""
    now = float(ts) if ts is not None else 0.0
    n_valid = n_up = n_down = 0
    up_ratio = 0.0
    btc_chg = 0.0
    btc_sess = "FLAT"
    cn_cons = False
    cn_dir = "FLAT"
    age_h = 0.0
    change_pct: dict[str, float] = {}
    try:
        from engine.breadth_manager import BreadthManager
        snap = BreadthManager.get_instance().snapshot()
        n_valid = int(snap.n_valid or 0)
        n_up = int(snap.n_up or 0)
        n_down = int(snap.n_down or 0)
        up_ratio = float(snap.up_ratio or 0.0)
        btc_chg = float(snap.btc_change_pct or 0.0)
        btc_sess = "UP" if str(snap.btc_dir).upper() == "UP" else (
            "DOWN" if str(snap.btc_dir).upper() == "DOWN" else "FLAT"
        )
        cn_cons = bool(snap.consensus)
        cn_dir = btc_sess if cn_cons else "FLAT"
        change_pct = dict(snap.change_pct or {})
        if now <= 0:
            now = float(snap.ts or 0.0)
        if snap.ref_midnight_ms > 0 and now > 0:
            now_ms = now * 1000.0 if now < 1e12 else now
            age_h = max(0.0, (now_ms - float(snap.ref_midnight_ms)) / 3_600_000.0)
    except Exception:
        pass

    structure = "FLAT"
    try:
        from engine.alpha_override import BTCDirectionManager
        b = str(BTCDirectionManager.get_trend_bias() or "FLAT").upper()
        if b == "BULLISH":
            structure = "BULLISH"
        elif b == "BEARISH":
            structure = "BEARISH"
    except Exception:
        structure = "FLAT"

    maj_up = maj_dn = maj_n = 0
    for sym in MAJORS:
        if sym not in change_pct:
            continue
        r = _safe(change_pct.get(sym))
        if abs(r) < 1e-8:
            continue
        maj_n += 1
        if r > 0:
            maj_up += 1
        else:
            maj_dn += 1

    regime_dir = DIR_CHOP
    try:
        from engine.orthogonal.runtime import last_portfolio_decision
        dec = last_portfolio_decision()
        r = str(getattr(dec, "portfolio_regime", "") or "").upper()
        if "TREND_UP" in r:
            regime_dir = DIR_UP
        elif "TREND_DOWN" in r:
            regime_dir = DIR_DOWN
    except Exception:
        regime_dir = DIR_CHOP

    return MarketFacts(
        ts=now,
        n_valid=n_valid,
        n_up=n_up,
        n_down=n_down,
        up_ratio=up_ratio,
        btc_change_pct=btc_chg,
        btc_session_dir=btc_sess,
        btc_structure=structure,
        majors_up=maj_up,
        majors_down=maj_dn,
        majors_n=maj_n,
        cn_consensus=cn_cons,
        cn_dir=cn_dir,
        session_age_h=age_h,
        regime_dir=regime_dir,
    )


class BookSpineManager:
    _instance: BookSpineManager | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._snap = empty_snapshot(time.time(), "init")
        self._state = ST_CHOP
        self._state_since = 0.0
        self._last_obs_ts = 0.0
        self._consec_ok = 0
        self._consec_fail = 0

    @classmethod
    def get(cls) -> "BookSpineManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = None

    def snapshot(self) -> BookSpineSnapshot:
        with self._mu:
            return BookSpineSnapshot(**asdict(self._snap))

    def observe(self, facts: MarketFacts, *, force: bool = False) -> BookSpineSnapshot:
        """Commit at most one observation per OBS_S. Tests can force=True."""
        obs_s = _env_float("V5_BOOK_SPINE_OBS_S", 300.0)
        now = float(facts.ts or 0.0)
        with self._mu:
            if (
                not force
                and self._last_obs_ts > 0
                and now > 0
                and (now - self._last_obs_ts) < obs_s
            ):
                s = self._snap
                s.age_s = max(0.0, now - self._state_since) if self._state_since else s.age_s
                return BookSpineSnapshot(**asdict(s))

            obs_dir, conf, detail = observe_direction(facts)
            nxt, ok_n, fail_n = step_state(
                self._state,
                obs_dir,
                consec_ok=self._consec_ok,
                consec_fail=self._consec_fail,
                facts=facts,
            )
            if nxt != self._state:
                self._state_since = now
            self._state = nxt
            self._consec_ok = ok_n
            self._consec_fail = fail_n
            self._last_obs_ts = now
            long_n, short_n = inventory_target(nxt)
            age = max(0.0, now - self._state_since) if self._state_since else 0.0
            self._snap = BookSpineSnapshot(
                ts=now,
                state=nxt,
                direction=_dir_of(nxt),
                strength=_strength_of(nxt),
                age_s=round(age, 1),
                confidence=round(conf, 1),
                obs_dir=obs_dir,
                consec_ok=ok_n,
                consec_fail=fail_n,
                up_ratio=round(facts.up_ratio, 4),
                n_valid=int(facts.n_valid),
                n_same=int(facts.n_up if obs_dir == DIR_UP else facts.n_down),
                cn_fresh=bool(
                    facts.cn_consensus and session_fresh(facts.session_age_h)
                ),
                cn_invalidated=bool(
                    facts.cn_consensus and cn_invalidated(facts, facts.cn_dir)
                ),
                reason=str(detail.get("why") or nxt),
                long_slots=long_n,
                short_slots=short_n,
            )
            return BookSpineSnapshot(**asdict(self._snap))

    def evaluate(self, *, ts: float | None = None) -> BookSpineSnapshot:
        facts = collect_market_facts(ts=ts)
        return self.observe(facts)
