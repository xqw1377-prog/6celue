"""CoinTrend: UP/DOWN/NONE/UNKNOWN from completed 4H evidence only.

BTC hard same-direction is not a CoinTrend changer on this path.
3m ADX is ignored and must not appear in change reasons.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

from engine.orthogonal.constants import (
    COIN_DOWN,
    COIN_NONE,
    COIN_UNKNOWN,
    COIN_UP,
    HARD_FAST_REVERSE,
    HARD_PROTECT_STOP,
    HARD_STRUCTURE_BREAK,
    RULE_VERSION,
    env_float,
    env_int,
    sanitize_coin_reason,
)


def _safe(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(x) or math.isinf(x):
        return default
    return x


@dataclass
class CoinTrendEvidence:
    symbol: str = ""
    bar_key: int | None = None
    n_4h: int = 0
    structure: str = ""
    ema50: float = 0.0
    ema200: float = 0.0
    ema_slope: float = 0.0
    atr: float = 0.0
    close: float = 0.0
    ret_72h: float = 0.0
    ret_48h: float = 0.0
    ret_24h: float = 0.0
    realized_vol: float = 0.0
    # Intentionally no adx / no btc_bias fields.

    @property
    def sufficient(self) -> bool:
        min_n = env_int("V5_ORTHO_COIN_MIN_4H", 8)
        if int(self.n_4h or 0) < min_n:
            return False
        if self.bar_key is None:
            return False
        if _safe(self.ema50) <= 0 or _safe(self.ema200) <= 0:
            return False
        if _safe(self.atr) <= 0 or _safe(self.close) <= 0:
            return False
        struct = str(self.structure or "").upper().strip()
        if struct not in {"HHHL", "LHLL", "MIXED"}:
            return False
        return True


@dataclass
class CoinTrendState:
    symbol: str = ""
    state: str = COIN_UNKNOWN
    last_4h_key: int | None = None
    soft_hold_remaining: int = 0
    distance: float = 0.0
    reason: str = ""
    rule_version: str = RULE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "CoinTrendState":
        d = d or {}
        key = d.get("last_4h_key")
        return cls(
            symbol=str(d.get("symbol") or ""),
            state=str(d.get("state") or COIN_UNKNOWN),
            last_4h_key=int(key) if key is not None and str(key) != "" else None,
            soft_hold_remaining=int(d.get("soft_hold_remaining") or 0),
            distance=_safe(d.get("distance"), 0.0),
            reason=sanitize_coin_reason(str(d.get("reason") or "")),
            rule_version=str(d.get("rule_version") or RULE_VERSION),
        )


class CoinTrendMachine:
    def __init__(self, symbol: str = "", state: CoinTrendState | None = None) -> None:
        self.symbol = str(symbol or "")
        self.state = state or CoinTrendState(symbol=self.symbol)

    def update(
        self,
        ev: CoinTrendEvidence,
        *,
        hard_fail: bool = False,
        hard_fail_kind: str = "",
        hard_fail_reason: str = "",
    ) -> CoinTrendState:
        prev = self.state
        symbol = str(ev.symbol or prev.symbol or self.symbol)
        if not ev.sufficient:
            st = CoinTrendState(
                symbol=symbol,
                state=COIN_UNKNOWN,
                last_4h_key=prev.last_4h_key,
                soft_hold_remaining=prev.soft_hold_remaining,
                distance=prev.distance,
                reason=sanitize_coin_reason("insufficient_data"),
            )
            self.state = st
            return st

        if hard_fail:
            st = CoinTrendState(
                symbol=symbol,
                state=COIN_NONE,
                last_4h_key=ev.bar_key,
                soft_hold_remaining=0,
                distance=self._distance(ev),
                reason=sanitize_coin_reason(
                    hard_fail_reason or f"hard_fail:{hard_fail_kind or 'event'}"
                ),
            )
            self.state = st
            return st

        new_4h = prev.last_4h_key is None or int(ev.bar_key or 0) != int(prev.last_4h_key)
        if not new_4h:
            # No completed 4H and no hard fail → unchanged.
            return prev

        dist = self._distance(ev)
        agree_up, agree_dn, conflict = self._agreement(ev)
        enter = env_float("V5_ORTHO_DIST_ENTER", 1.25)
        stay = env_float("V5_ORTHO_DIST_STAY", 0.75)
        soft_hold_n = max(1, env_int("V5_ORTHO_SOFT_HOLD_4H", 1))

        struct = str(ev.structure or "").upper().strip()
        if prev.state == COIN_UP and struct == "LHLL":
            st = CoinTrendState(
                symbol=symbol, state=COIN_NONE, last_4h_key=ev.bar_key,
                soft_hold_remaining=0, distance=dist,
                reason=sanitize_coin_reason(f"hard_fail:{HARD_STRUCTURE_BREAK}"),
            )
            self.state = st
            return st
        if prev.state == COIN_DOWN and struct == "HHHL":
            st = CoinTrendState(
                symbol=symbol, state=COIN_NONE, last_4h_key=ev.bar_key,
                soft_hold_remaining=0, distance=dist,
                reason=sanitize_coin_reason(f"hard_fail:{HARD_STRUCTURE_BREAK}"),
            )
            self.state = st
            return st

        candidate = COIN_NONE
        cand_reason = "no_agree"
        if conflict:
            cand_reason = "structure_ema_conflict"
        elif agree_up:
            thr = stay if prev.state == COIN_UP else enter
            if dist >= thr:
                candidate = COIN_UP
                cand_reason = f"agree_up dist={dist:.3f}>={thr:.3f}"
            else:
                cand_reason = f"agree_up_weak dist={dist:.3f}<{thr:.3f}"
        elif agree_dn:
            thr = stay if prev.state == COIN_DOWN else enter
            if dist >= thr:
                candidate = COIN_DOWN
                cand_reason = f"agree_dn dist={dist:.3f}>={thr:.3f}"
            else:
                cand_reason = f"agree_dn_weak dist={dist:.3f}<{thr:.3f}"

        new_state = prev.state if prev.state in {COIN_UP, COIN_DOWN, COIN_NONE} else COIN_NONE
        hold = int(prev.soft_hold_remaining or 0)
        reason = cand_reason

        if prev.state == COIN_UP:
            if candidate == COIN_DOWN:
                new_state = COIN_NONE
                hold = 0
                reason = "no_direct_up_down;" + cand_reason
            elif candidate == COIN_UP:
                new_state = COIN_UP
                hold = soft_hold_n
            else:
                if hold > 0:
                    new_state = COIN_UP
                    hold -= 1
                    reason = f"soft_fade_hold remain={hold};" + cand_reason
                else:
                    new_state = COIN_NONE
                    reason = "soft_fade;" + cand_reason
        elif prev.state == COIN_DOWN:
            if candidate == COIN_UP:
                new_state = COIN_NONE
                hold = 0
                reason = "no_direct_down_up;" + cand_reason
            elif candidate == COIN_DOWN:
                new_state = COIN_DOWN
                hold = soft_hold_n
            else:
                if hold > 0:
                    new_state = COIN_DOWN
                    hold -= 1
                    reason = f"soft_fade_hold remain={hold};" + cand_reason
                else:
                    new_state = COIN_NONE
                    reason = "soft_fade;" + cand_reason
        else:
            if candidate in {COIN_UP, COIN_DOWN}:
                new_state = candidate
                hold = soft_hold_n
                reason = "enter;" + cand_reason
            else:
                new_state = COIN_NONE
                hold = 0
                reason = "stay_none;" + cand_reason

        st = CoinTrendState(
            symbol=symbol,
            state=new_state,
            last_4h_key=ev.bar_key,
            soft_hold_remaining=hold,
            distance=round(dist, 4),
            reason=sanitize_coin_reason(reason),
        )
        self.state = st
        return st

    @staticmethod
    def _agreement(ev: CoinTrendEvidence) -> tuple[bool, bool, bool]:
        struct = str(ev.structure or "").upper().strip()
        e50 = _safe(ev.ema50)
        e200 = _safe(ev.ema200)
        slope = _safe(ev.ema_slope)
        ema_up = e50 > e200 and slope >= 0
        ema_dn = e50 < e200 and slope <= 0
        struct_up = struct == "HHHL"
        struct_dn = struct == "LHLL"
        agree_up = struct_up and ema_up
        agree_dn = struct_dn and ema_dn
        conflict = (struct_up and not ema_up) or (struct_dn and not ema_dn) or (ema_up and struct_dn) or (ema_dn and struct_up)
        if agree_up and agree_dn:
            return False, False, True
        return agree_up, agree_dn, bool(conflict and not (agree_up or agree_dn))

    @staticmethod
    def _distance(ev: CoinTrendEvidence) -> float:
        close = _safe(ev.close)
        atr = _safe(ev.atr)
        ema = _safe(ev.ema50)
        ema_atr = abs(close - ema) / atr if atr > 0 and close > 0 else 0.0
        vol = _safe(ev.realized_vol)
        if vol <= 0 and close > 0 and atr > 0:
            # ~18 completed 4H bars in 72h
            vol = (atr / close) * math.sqrt(18.0)
        ret = max(abs(_safe(ev.ret_72h)), abs(_safe(ev.ret_48h)), abs(_safe(ev.ret_24h)))
        ret_z = ret / vol if vol > 1e-9 else 0.0
        return max(ema_atr, ret_z)


def evidence_from_htf_snap(symbol: str, snap: Any) -> CoinTrendEvidence:
    n_4h = int(getattr(snap, "n_4h", 0) or 0)
    # Completed 4H identity: n_4h (increments only on finalize).
    return CoinTrendEvidence(
        symbol=str(symbol or ""),
        bar_key=n_4h if n_4h > 0 else None,
        n_4h=n_4h,
        structure=str(getattr(snap, "structure", "") or ""),
        ema50=_safe(getattr(snap, "ema50_4h", 0.0)),
        ema200=_safe(getattr(snap, "ema200_4h", 0.0)),
        ema_slope=_safe(getattr(snap, "ema_slope_4h", 0.0)),
        atr=_safe(getattr(snap, "atr_4h", 0.0)),
        close=_safe(getattr(snap, "last_4h_close", 0.0)),
        ret_72h=_safe(getattr(snap, "ret_72h", 0.0)),
        ret_48h=_safe(getattr(snap, "ret_48h", 0.0)),
        ret_24h=_safe(getattr(snap, "ret_24h", 0.0)),
    )
