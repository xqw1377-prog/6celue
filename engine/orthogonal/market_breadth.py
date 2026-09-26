"""MarketBreadth: RISK_ON/MIXED/RISK_OFF/UNKNOWN + FAST confirmation metadata.

Votes use last completed 3m cutoff 4h/8h standardized returns only.
72h is never a MarketBreadth input. BTC excluded.
P0: conservative stub. Never fake RISK_ON.
P1: 24-coin votes + FAST confirm OBSERVING -> FAST_TRANSITION -> CONFIRMED.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from engine.orthogonal.constants import (
    BREADTH_MIXED,
    BREADTH_RISK_OFF,
    BREADTH_RISK_ON,
    BREADTH_UNKNOWN,
    REASON_BREADTH_COVERAGE_INSUFFICIENT,
    PHASE_CONFIRMED,
    PHASE_FAST_TRANSITION,
    PHASE_OBSERVING,
    PHASE_REJECTED,
    PHASE_SHOCK,
    RULE_VERSION,
    SRC_FAST,
    SRC_SLOW,
    env_float,
    env_int,
    is_btc_symbol,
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


def _trimmed_median(xs: list[float], trim: float = 0.10) -> float:
    if not xs:
        return 0.0
    ys = sorted(_safe(x) for x in xs)
    if len(ys) >= 6:
        k = max(1, int(len(ys) * trim))
        if 2 * k < len(ys):
            ys = ys[k: len(ys) - k]
    return ys[len(ys) // 2]


def _capped_weights(notionals: list[float], cap_share: float) -> list[float]:
    n = len(notionals)
    if n <= 0:
        return []
    raw = [max(_safe(x), 0.0) for x in notionals]
    total = sum(raw)
    if total <= 1e-12:
        return [1.0 / n] * n
    cap = max(cap_share, 1.0 / n)
    w = [min(x / total, cap) for x in raw]
    s = sum(w)
    if s <= 1e-12:
        return [1.0 / n] * n
    return [x / s for x in w]


@dataclass
class CoinVote:
    symbol: str
    vote: str  # UP / NEUTRAL / DOWN / UNKNOWN
    ret: float = 0.0
    vol: float = 0.0
    ret_4h: float = 0.0
    ret_8h: float = 0.0
    notional: float = 0.0
    volume: float = 0.0
    reason: str = ""


@dataclass
class MarketBreadthState:
    state: str = BREADTH_UNKNOWN
    confirmation_source: str = SRC_SLOW
    confirmation_phase: str = PHASE_OBSERVING
    n_votes: int = 0
    n_up: int = 0
    n_down: int = 0
    n_neutral: int = 0
    median_ret: float = 0.0
    same_side_share: float = 0.0
    same_side_vol_share: float = 0.0
    same_windows: int = 0
    deteriorate_windows: int = 0
    deteriorating: bool = False
    prev_up_share: float = 0.0
    prev_median_ret: float = 0.0
    prev_same_vol: float = 0.0
    reason: str = "init"
    rule_version: str = RULE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "MarketBreadthState":
        d = d or {}
        return cls(
            state=str(d.get("state") or BREADTH_UNKNOWN),
            confirmation_source=str(d.get("confirmation_source") or SRC_SLOW),
            confirmation_phase=str(d.get("confirmation_phase") or PHASE_OBSERVING),
            n_votes=int(d.get("n_votes") or 0),
            n_up=int(d.get("n_up") or 0),
            n_down=int(d.get("n_down") or 0),
            n_neutral=int(d.get("n_neutral") or 0),
            median_ret=_safe(d.get("median_ret"), 0.0),
            same_side_share=_safe(d.get("same_side_share"), 0.0),
            same_side_vol_share=_safe(d.get("same_side_vol_share"), 0.0),
            same_windows=int(d.get("same_windows") or 0),
            deteriorate_windows=int(d.get("deteriorate_windows") or 0),
            deteriorating=bool(d.get("deteriorating")),
            prev_up_share=_safe(d.get("prev_up_share"), 0.0),
            prev_median_ret=_safe(d.get("prev_median_ret"), 0.0),
            prev_same_vol=_safe(d.get("prev_same_vol"), 0.0),
            reason=str(d.get("reason") or ""),
            rule_version=str(d.get("rule_version") or RULE_VERSION),
        )


class MarketBreadthMachine:
    def __init__(self, state: MarketBreadthState | None = None) -> None:
        self.state = state or MarketBreadthState()
        self._votes: dict[str, CoinVote] = {}

    def publish_vote(
        self,
        symbol: str,
        *,
        ret: float = 0.0,
        vol: float = 0.0,
        coin_trend: str = "",
        notional: float = 0.0,
        volume: float = 0.0,
        ret_4h: float | None = None,
        ret_8h: float | None = None,
        ret_72h: float | None = None,
        vote: str | None = None,
        reason: str = "",
    ) -> None:
        if is_btc_symbol(symbol):
            return
        s = str(symbol or "").upper()
        if not s:
            return
        # 72h is ignored here on purpose (CoinTrend slow input only).
        _ = ret_72h
        if str(vote or "").upper() == "UNKNOWN":
            self._votes[s] = CoinVote(
                symbol=s, vote="UNKNOWN", reason=str(reason or "BAR_GAP_IN_REQUIRED_WINDOW"),
            )
            return
        r4 = _safe(ret if ret_4h is None else ret_4h)
        r8 = _safe(ret if ret_8h is None else ret_8h)
        v = _safe(vol)
        dead = env_float("V5_ORTHO_BREADTH_DEADZONE", 0.50)
        band = dead * v if v > 1e-9 else env_float("V5_ORTHO_BREADTH_ABS_DEAD", 0.004)

        def _vote(r: float) -> str:
            if r > band:
                return "UP"
            if r < -band:
                return "DOWN"
            return "NEUTRAL"

        v4, v8 = _vote(r4), _vote(r8)
        if v4 == v8:
            vote = v4
            r = r4
        elif v4 == "NEUTRAL":
            vote, r = v8, r8
        elif v8 == "NEUTRAL":
            vote, r = v4, r4
        else:
            vote, r = "NEUTRAL", (r4 + r8) / 2.0
        _ = coin_trend  # votes are return/vol, not CoinTrend
        self._votes[s] = CoinVote(
            symbol=s, vote=vote, ret=r, vol=v,
            ret_4h=r4, ret_8h=r8,
            notional=max(_safe(notional), 0.0),
            volume=max(_safe(volume), 0.0),
            reason=str(reason or ""),
        )

    def vote_of(self, symbol: str) -> str:
        v = self._votes.get(str(symbol or "").upper())
        if v is None:
            return "UNKNOWN"
        return str(v.vote or "UNKNOWN").upper()

    def _snapshot_votes(self) -> list[CoinVote]:
        return [v for k, v in self._votes.items() if not is_btc_symbol(k) and str(v.vote).upper() != "UNKNOWN"]

    def compute_metrics(self, shock_dir: str = "") -> dict[str, Any]:
        votes = self._snapshot_votes()
        n = len(votes)
        if n <= 0:
            return {
                "n": 0, "n_up": 0, "n_down": 0, "n_neutral": 0,
                "up_share": 0.0, "dn_share": 0.0, "median_ret": 0.0,
                "same_share": 0.0, "same_vol": 0.0, "raw": BREADTH_UNKNOWN,
            }
        n_up = sum(1 for v in votes if v.vote == "UP")
        n_dn = sum(1 for v in votes if v.vote == "DOWN")
        n_neu = sum(1 for v in votes if v.vote == "NEUTRAL")
        mid = _trimmed_median([v.ret for v in votes], env_float("V5_ORTHO_BREADTH_TRIM", 0.10))
        up_share = n_up / n
        dn_share = n_dn / n
        notionals = [v.notional if v.notional > 0 else v.volume for v in votes]
        weights = _capped_weights(notionals, env_float("V5_ORTHO_NOTIONAL_CAP_SHARE", 0.12))
        up_vol = sum(w for v, w in zip(votes, weights) if v.vote == "UP")
        dn_vol = sum(w for v, w in zip(votes, weights) if v.vote == "DOWN")
        shock = str(shock_dir or "").upper()
        if shock == "DOWN_SHOCK":
            same_share, same_vol = dn_share, dn_vol
        else:
            same_share, same_vol = up_share, up_vol
        on_thr = env_float("V5_ORTHO_BREADTH_ON", 0.75)
        off_thr = env_float("V5_ORTHO_BREADTH_OFF", 0.75)
        if up_share >= on_thr and mid > 0:
            raw = BREADTH_RISK_ON
        elif dn_share >= off_thr and mid < 0:
            raw = BREADTH_RISK_OFF
        else:
            raw = BREADTH_MIXED
        return {
            "n": n, "n_up": n_up, "n_down": n_dn, "n_neutral": n_neu,
            "up_share": up_share, "dn_share": dn_share, "median_ret": mid,
            "same_share": same_share, "same_vol": same_vol, "raw": raw,
        }

    def fast_criteria(self, shock_dir: str, metrics: dict[str, Any] | None = None) -> bool:
        m = metrics or self.compute_metrics(shock_dir)
        if int(m.get("n") or 0) <= 0:
            return False
        share_thr = env_float("V5_ORTHO_FAST_SHARE", 0.72)
        vol_thr = env_float("V5_ORTHO_FAST_VOL_SHARE", 0.65)
        mid = float(m.get("median_ret") or 0.0)
        shock = str(shock_dir or "").upper()
        if shock == "UP_SHOCK":
            mid_ok = mid > 0
        elif shock == "DOWN_SHOCK":
            mid_ok = mid < 0
        else:
            return False
        return (
            float(m.get("same_share") or 0.0) >= share_thr
            and mid_ok
            and float(m.get("same_vol") or 0.0) >= vol_thr
        )

    def note_3m_window(
        self,
        *,
        shock_dir: str,
        btc_only_move: bool,
        metrics: dict[str, Any] | None = None,
    ) -> bool:
        """Increment consecutive FAST windows on a completed 3m (BTC clock)."""
        m = metrics or self.compute_metrics(shock_dir)
        if btc_only_move or not self.fast_criteria(shock_dir, m):
            self.state.same_windows = 0
            return False
        self.state.same_windows = int(self.state.same_windows or 0) + 1
        need = env_int("V5_ORTHO_FAST_WINDOWS", 2)
        return self.state.same_windows >= max(1, need)

    def recompute(
        self,
        *,
        shock_dir: str = "",
        shock_phase: str = "",
        btc_only_move: bool = False,
    ) -> MarketBreadthState:
        votes = self._snapshot_votes()
        min_n = env_int("V5_ORTHO_BREADTH_MIN", 8)
        prev = self.state
        if len(votes) < min_n:
            st = MarketBreadthState(
                state=BREADTH_UNKNOWN,
                confirmation_source=SRC_SLOW,
                confirmation_phase=PHASE_OBSERVING,
                n_votes=len(votes),
                same_windows=int(prev.same_windows or 0),
                reason=f"{REASON_BREADTH_COVERAGE_INSUFFICIENT} insufficient_votes n={len(votes)}<{min_n}",
            )
            self.state = self._retain_det(st, prev)
            return st

        m = self.compute_metrics(shock_dir)
        n = int(m["n"])
        n_up, n_dn, n_neu = int(m["n_up"]), int(m["n_down"]), int(m["n_neutral"])
        mid = float(m["median_ret"])
        up_share, dn_share = float(m["up_share"]), float(m["dn_share"])
        raw = str(m["raw"])

        if not p1_enabled():
            if dn_share >= env_float("V5_ORTHO_BREADTH_OFF", 0.75) and mid < 0:
                state = BREADTH_RISK_OFF
                reason = f"p0_stub_off down={dn_share:.2f}"
            elif up_share >= env_float("V5_ORTHO_BREADTH_ON", 0.75) and mid > 0:
                state = BREADTH_MIXED
                reason = "p0_no_fake_risk_on"
            else:
                state = BREADTH_MIXED
                reason = f"p0_stub_mixed up={up_share:.2f} down={dn_share:.2f}"
            st = MarketBreadthState(
                state=state, confirmation_source=SRC_SLOW,
                confirmation_phase=PHASE_OBSERVING,
                n_votes=n, n_up=n_up, n_down=n_dn, n_neutral=n_neu,
                median_ret=round(mid, 6),
                same_side_share=round(float(m["same_share"]), 4),
                same_side_vol_share=round(float(m["same_vol"]), 4),
                same_windows=0, reason=reason,
            )
            self.state = self._retain_det(st, prev)
            return st

        if btc_only_move:
            st = MarketBreadthState(
                state=BREADTH_MIXED if prev.state != BREADTH_RISK_OFF else BREADTH_RISK_OFF,
                confirmation_source=SRC_FAST,
                confirmation_phase=PHASE_REJECTED,
                n_votes=n, n_up=n_up, n_down=n_dn, n_neutral=n_neu,
                median_ret=round(mid, 6),
                same_side_share=round(float(m["same_share"]), 4),
                same_side_vol_share=round(float(m["same_vol"]), 4),
                same_windows=0,
                reason="btc_solo_no_fast_risk_on",
            )
            self.state = self._retain_det(st, prev)
            return st

        source = SRC_SLOW
        phase = PHASE_CONFIRMED
        shock = str(shock_dir or "").upper()
        sph = str(shock_phase or "").upper()
        if shock in {"UP_SHOCK", "DOWN_SHOCK"} and sph in {
            PHASE_OBSERVING, PHASE_SHOCK, PHASE_FAST_TRANSITION, "SHOCK",
        }:
            source = SRC_FAST
            same = (shock == "UP_SHOCK" and raw == BREADTH_RISK_ON) or (
                shock == "DOWN_SHOCK" and raw == BREADTH_RISK_OFF
            )
            if sph in {PHASE_SHOCK, "SHOCK"}:
                phase = PHASE_OBSERVING
                raw = BREADTH_MIXED
            elif same and self.fast_criteria(shock, m):
                need = env_int("V5_ORTHO_FAST_WINDOWS", 2)
                win = int(prev.same_windows or 0)
                if win < 1 or prev.confirmation_phase == PHASE_OBSERVING:
                    phase = PHASE_FAST_TRANSITION
                elif win >= need or prev.confirmation_phase == PHASE_FAST_TRANSITION:
                    phase = PHASE_CONFIRMED
                else:
                    phase = PHASE_FAST_TRANSITION
            else:
                phase = PHASE_REJECTED
                raw = BREADTH_MIXED

        st = MarketBreadthState(
            state=raw, confirmation_source=source, confirmation_phase=phase,
            n_votes=n, n_up=n_up, n_down=n_dn, n_neutral=n_neu,
            median_ret=round(mid, 6),
            same_side_share=round(float(m["same_share"]), 4),
            same_side_vol_share=round(float(m["same_vol"]), 4),
            same_windows=int(prev.same_windows or 0),
            reason=f"p1 up={up_share:.2f} down={dn_share:.2f} src={source} ph={phase}",
        )
        self.state = st
        return st

    def _retain_det(self, st: MarketBreadthState, prev: MarketBreadthState) -> MarketBreadthState:
        st.deteriorate_windows = int(prev.deteriorate_windows or 0)
        st.deteriorating = bool(prev.deteriorating)
        st.prev_up_share = float(prev.prev_up_share or 0.0)
        st.prev_median_ret = float(prev.prev_median_ret or 0.0)
        st.prev_same_vol = float(prev.prev_same_vol or 0.0)
        return st

    def note_deterioration_window(self, metrics: dict[str, Any] | None = None) -> bool:
        """One completed 3m market window. Two consecutive worsenings => deteriorating."""
        m = metrics or self.compute_metrics()
        up = float(m.get("up_share") or 0.0)
        mid = float(m.get("median_ret") or 0.0)
        svol = float(m.get("same_vol") or 0.0)
        prev_up = float(self.state.prev_up_share or 0.0)
        prev_mid = float(self.state.prev_median_ret or 0.0)
        prev_vol = float(self.state.prev_same_vol or 0.0)
        seen = (
            abs(prev_up) > 1e-12
            or abs(prev_mid) > 1e-12
            or abs(prev_vol) > 1e-12
            or int(self.state.deteriorate_windows or 0) > 0
            or bool(self.state.deteriorating)
        )
        worse = False
        if seen:
            worse = (up < prev_up - 1e-6 and mid <= prev_mid + 1e-12) or (
                mid < prev_mid - 1e-9 and up <= prev_up + 1e-12
            )
            if svol + 1e-12 < prev_vol and (up < prev_up or mid < prev_mid):
                worse = True
        if worse:
            self.state.deteriorate_windows = int(self.state.deteriorate_windows or 0) + 1
        else:
            self.state.deteriorate_windows = 0
        self.state.deteriorating = self.state.deteriorate_windows >= 2
        self.state.prev_up_share = up
        self.state.prev_median_ret = mid
        self.state.prev_same_vol = svol
        return self.state.deteriorating

    def to_persist(self) -> dict[str, Any]:

        d = self.state.to_dict()
        d["votes"] = {k: asdict(v) for k, v in self._votes.items()}
        return d

    def load_persist(self, d: dict[str, Any] | None) -> None:
        d = d or {}
        self.state = MarketBreadthState.from_dict(d)
        votes = d.get("votes") or {}
        self._votes = {}
        for k, v in votes.items():
            if is_btc_symbol(k):
                continue
            self._votes[str(k).upper()] = CoinVote(
                symbol=str(k).upper(),
                vote=str((v or {}).get("vote") or "NEUTRAL"),
                ret=_safe((v or {}).get("ret")),
                vol=_safe((v or {}).get("vol")),
                notional=_safe((v or {}).get("notional")),
                volume=_safe((v or {}).get("volume")),
                ret_4h=_safe((v or {}).get("ret_4h")),
                ret_8h=_safe((v or {}).get("ret_8h")),
                reason=str((v or {}).get("reason") or ""),
            )
