"""CurrentEntryGate: PASS / BLOCK / PROBE_ONLY / UNKNOWN.

Veto / downgrade only. Never rewrites CoinTrend, MarketBreadth, or
PortfolioEngine. Never authorizes a reverse open.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from engine.orthogonal.constants import (
    BREADTH_MIXED,
    BREADTH_RISK_OFF,
    BREADTH_RISK_ON,
    BREADTH_UNKNOWN,
    BTC_Q_READY,
    BTC_Q_STALE,
    BTC_Q_UNKNOWN,
    COIN_DOWN,
    COIN_UNKNOWN,
    COIN_UP,
    DIR_FLAT,
    DIR_INSUFFICIENT,
    GATE_BLOCK,
    GATE_PASS,
    GATE_PROBE_ONLY,
    GATE_UNKNOWN,
    REASON_BREADTH_DETERIORATING,
    REASON_BTC_DATA_UNKNOWN,
    REASON_CURRENT_DIRECTION_CONFLICT,
    SRC_FAST,
    PHASE_CONFIRMED,
)


def _norm_dir(v: Any) -> str:
    s = str(v or "").upper().strip()
    if s in {COIN_UP, "LONG", "BULLISH"}:
        return COIN_UP
    if s in {COIN_DOWN, "SHORT", "BEARISH"}:
        return COIN_DOWN
    if s in {DIR_INSUFFICIENT, "MISSING", "NA", "NONE", ""}:
        return DIR_INSUFFICIENT
    if s in {DIR_FLAT, "NEUTRAL", "FLAT"}:
        return DIR_FLAT
    return DIR_FLAT


def combined_current_dir(near_8h: str, day_1d: str, near_4h: str = "") -> str:
    d8 = _norm_dir(near_8h)
    d1 = _norm_dir(day_1d)
    d4 = _norm_dir(near_4h) if near_4h else ""
    if DIR_INSUFFICIENT in {d8, d1} or (near_4h and d4 == DIR_INSUFFICIENT):
        return DIR_INSUFFICIENT
    if d8 == d1:
        return d8
    if d8 in {COIN_UP, COIN_DOWN} and d1 in {COIN_UP, COIN_DOWN} and d8 != d1:
        return DIR_FLAT
    if d8 in {COIN_UP, COIN_DOWN} and d1 == DIR_FLAT:
        return DIR_FLAT
    if d1 in {COIN_UP, COIN_DOWN} and d8 == DIR_FLAT:
        return DIR_FLAT
    return DIR_FLAT


def dir_from_ret(ret: float, vol: float, *, dead: float = 0.50, abs_dead: float = 0.004) -> str:
    try:
        r = float(ret)
        v = float(vol)
    except (TypeError, ValueError):
        return DIR_INSUFFICIENT
    band = dead * v if v > 1e-9 else abs_dead
    if r > band:
        return COIN_UP
    if r < -band:
        return COIN_DOWN
    return DIR_FLAT


@dataclass(frozen=True)
class EntryGateDecision:
    gate: str
    reason_codes: tuple[str, ...]
    combined_dir: str = DIR_FLAT

    def to_dict(self) -> dict[str, Any]:
        return {
            "gate": self.gate,
            "reason_codes": list(self.reason_codes),
            "combined_dir": self.combined_dir,
        }


def evaluate_entry_gate(
    *,
    coin_state: str,
    breadth_state: str,
    near_4h: str | None = None,
    near_8h: str | None = None,
    day_1d: str | None = None,
    combined: str | None = None,
    btc_quality: str | None = None,
    last_btc_ts: int | None = None,
    deteriorating: bool = False,
    confirmation_source: str = "",
    confirmation_phase: str = "",
    breadth_improving: bool = False,
) -> EntryGateDecision:
    reasons: list[str] = []
    if last_btc_ts is not None and int(last_btc_ts) <= 0:
        return EntryGateDecision(GATE_UNKNOWN, (REASON_BTC_DATA_UNKNOWN,), DIR_INSUFFICIENT)
    q = str(btc_quality or "").upper()
    if q in {BTC_Q_STALE, BTC_Q_UNKNOWN}:
        return EntryGateDecision(GATE_UNKNOWN, (REASON_BTC_DATA_UNKNOWN,), DIR_INSUFFICIENT)

    if str(coin_state) == COIN_UNKNOWN or str(breadth_state) == BREADTH_UNKNOWN:
        return EntryGateDecision(GATE_UNKNOWN, ("core_unknown",), DIR_INSUFFICIENT)

    if deteriorating:
        reasons.append(REASON_BREADTH_DETERIORATING)
        return EntryGateDecision(GATE_BLOCK, tuple(reasons), combined or DIR_FLAT)

    # Optional current-direction table: None means caller has no near-window data.
    if near_4h is None and near_8h is None and day_1d is None and combined is None:
        return EntryGateDecision(GATE_PASS, tuple(reasons) or ("gate_skip_no_current_dirs",), DIR_FLAT)

    d4 = _norm_dir(near_4h) if near_4h is not None else DIR_INSUFFICIENT
    d8 = _norm_dir(near_8h) if near_8h is not None else DIR_INSUFFICIENT
    d1 = _norm_dir(day_1d) if day_1d is not None else DIR_INSUFFICIENT
    comb = _norm_dir(combined) if combined is not None else combined_current_dir(d8, d1, d4 if near_4h is not None else "")

    coin = str(coin_state or "").upper()
    br = str(breadth_state or "").upper()
    want = COIN_UP if coin == COIN_UP else (COIN_DOWN if coin == COIN_DOWN else "")

    if d4 == DIR_INSUFFICIENT or d8 == DIR_INSUFFICIENT:
        reasons.append(REASON_CURRENT_DIRECTION_CONFLICT)
        reasons.append("current_window_insufficient")
        return EntryGateDecision(GATE_BLOCK, tuple(reasons), comb)

    near = d8 if d8 in {COIN_UP, COIN_DOWN} else d4
    near_aligned = (d4 == want and d8 == want) if want else False
    day_conflict = want and d1 in {COIN_UP, COIN_DOWN} and d1 != want
    fast_ok = (
        str(confirmation_source or "") == SRC_FAST
        and str(confirmation_phase or "") == PHASE_CONFIRMED
        and breadth_improving
    )

    if want and near in {COIN_UP, COIN_DOWN} and near != want:
        reasons.append(REASON_CURRENT_DIRECTION_CONFLICT)
        if br in {BREADTH_MIXED, BREADTH_RISK_OFF} or True:
            return EntryGateDecision(GATE_BLOCK, tuple(reasons), comb)

    if want and day_conflict:
        reasons.append(REASON_CURRENT_DIRECTION_CONFLICT)
        if comb == DIR_FLAT or not fast_ok:
            return EntryGateDecision(GATE_BLOCK, tuple(reasons), comb)
        return EntryGateDecision(GATE_PROBE_ONLY, tuple(reasons) + ("fast_improving_probe_only",), comb)

    if want and (comb == DIR_FLAT) and (d8 != d1):
        reasons.append(REASON_CURRENT_DIRECTION_CONFLICT)
        return EntryGateDecision(GATE_BLOCK, tuple(reasons), comb)

    if coin == COIN_UP and br == BREADTH_RISK_ON and near_aligned and not day_conflict:
        return EntryGateDecision(GATE_PASS, tuple(reasons) or ("gate_pass_aligned_risk_on",), comb)
    if coin == COIN_DOWN and br == BREADTH_RISK_OFF and near_aligned and not day_conflict:
        return EntryGateDecision(GATE_PASS, tuple(reasons) or ("gate_pass_aligned_risk_off",), comb)
    # MIXED is not a reverse authorization. If 4h+8h already match CoinTrend
    # and 1d does not conflict, do not hard-block as "unstable".
    if coin == COIN_UP and br == BREADTH_MIXED and near_aligned and not day_conflict:
        return EntryGateDecision(GATE_PASS, tuple(reasons) or ("gate_pass_aligned_mixed",), comb)
    if coin == COIN_DOWN and br == BREADTH_MIXED and near_aligned and not day_conflict:
        return EntryGateDecision(GATE_PASS, tuple(reasons) or ("gate_pass_aligned_mixed",), comb)

    # Not a stable aligned RISK_* — do not authorize NORMAL_TREND.
    reasons.append("current_not_stable_for_normal_trend")
    return EntryGateDecision(GATE_BLOCK, tuple(reasons), comb)
