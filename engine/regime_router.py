"""SPES v6 Adaptive Strategy Router — market state decides which world exists.

Frozen contract (docs/spes_v6_regime_router.md):
  RANGE        → MR ON,  Trend OFF
  STRONG_UP    → MR OFF, Trend ON
  STRONG_DOWN  → MR OFF, Trend ON
  TRANSITION   → MR OFF, Trend OFF

P0: classify + permission helpers + shadow logging only.
Enforce / live blocking is gated by V5_REGIME_ROUTER_ENFORCE (must stay 0 in P0).
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from engine.market_regime_engine import classify_market_regime

REGIME_RANGE = "RANGE"
REGIME_STRONG_UP = "STRONG_UP"
REGIME_STRONG_DOWN = "STRONG_DOWN"
REGIME_TRANSITION = "TRANSITION"

_VALID = frozenset({REGIME_RANGE, REGIME_STRONG_UP, REGIME_STRONG_DOWN, REGIME_TRANSITION})

_LEGACY_MAP = {
    "STRONG_UPTREND": REGIME_STRONG_UP,
    "STRONG_DOWNTREND": REGIME_STRONG_DOWN,
    "RANGE": REGIME_RANGE,
    "TRANSITION": REGIME_TRANSITION,
    "STRONG_UP": REGIME_STRONG_UP,
    "STRONG_DOWN": REGIME_STRONG_DOWN,
}

_SHADOW_LOCK = threading.Lock()
_LAST_SHADOW_KEY: dict[str, str] = {}


def _env_truthy(name: str, default: str = "0") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def _safe(v: float, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(x) or math.isinf(x):
        return default
    return x


def shadow_enabled() -> bool:
    return _env_truthy("V5_REGIME_ROUTER_SHADOW", "0")


def enforce_enabled() -> bool:
    """When True, MR opens denied outside RANGE."""
    return _env_truthy("V5_REGIME_ROUTER_ENFORCE", "0")


def trend_opens_enabled() -> bool:
    """When True, CONTINUATION signals may place real TREND opens."""
    return _env_truthy("V5_REGIME_ROUTER_TREND_OPENS", "0")


def check_mr_open_allowed(decision: RegimeDecision | None) -> tuple[bool, str]:
    """Enforce gate for mean-reversion opens. Fail-closed if decision missing."""
    try:
        if not enforce_enabled():
            return True, "OK"
        if decision is None:
            return False, "RegimeRouter_MR_Denied(no_decision)"
        if decision.mr_allowed:
            return True, f"OK(regime={decision.regime})"
        return False, (
            f"RegimeRouter_MR_Denied(regime={decision.regime},"
            f"score={decision.score:.3f},ts={decision.trend_strength:.2f})"
        )
    except Exception:
        if enforce_enabled():
            return False, "RegimeRouter_MR_Denied(exception)"
        return True, "OK"


def check_trend_open_allowed(decision: RegimeDecision | None) -> tuple[bool, str]:
    """Enforce gate for TREND continuation opens. Fail-closed if decision missing."""
    try:
        if not trend_opens_enabled():
            return False, "RegimeRouter_TrendOpensOff"
        if decision is None:
            return False, "RegimeRouter_Trend_Denied(no_decision)"
        if decision.trend_allowed:
            return True, f"OK(regime={decision.regime})"
        return False, f"RegimeRouter_Trend_Denied(regime={decision.regime})"
    except Exception:
        return False, "RegimeRouter_Trend_Denied(exception)"

def normalize_regime(raw: str) -> str:
    s = str(raw or "").upper().strip()
    return _LEGACY_MAP.get(s, REGIME_TRANSITION if s else REGIME_TRANSITION)


@dataclass(frozen=True)
class RegimeDecision:
    regime: str
    score: float
    trend_strength: float
    direction: str
    mr_allowed: bool
    trend_allowed: bool
    ema50: float
    ema200: float
    atr: float
    adx: float
    btc_bias: str
    reason: str
    symbol: str = ""
    price: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class RegimeRouter:
    """Market-state → engine permission. No order placement."""

    def __init__(
        self,
        *,
        strong_threshold: float | None = None,
        transition_threshold: float | None = None,
        score_strong: float | None = None,
        symbol_weight: float | None = None,
    ) -> None:
        self.strong_threshold = float(
            strong_threshold if strong_threshold is not None else _env_float("V5_REGIME_STRONG_TS", 1.5)
        )
        self.transition_threshold = float(
            transition_threshold
            if transition_threshold is not None
            else _env_float("V5_REGIME_TRANSITION_TS", 0.8)
        )
        self.score_strong = float(
            score_strong if score_strong is not None else _env_float("V5_REGIME_SCORE_STRONG", 0.6)
        )
        w = float(symbol_weight if symbol_weight is not None else _env_float("V5_REGIME_SYMBOL_WEIGHT", 0.7))
        self.symbol_weight = min(1.0, max(0.0, w))
        self.btc_weight = 1.0 - self.symbol_weight

    @staticmethod
    def allow_mean_reversion(regime: str) -> bool:
        return normalize_regime(regime) == REGIME_RANGE

    @staticmethod
    def allow_trend_engine(regime: str) -> bool:
        return normalize_regime(regime) in {REGIME_STRONG_UP, REGIME_STRONG_DOWN}

    def classify(
        self,
        *,
        ema50: float,
        ema200: float,
        atr: float,
        adx: float = 0.0,
        btc_bias: str = "",
        symbol_bias: str = "",
        symbol: str = "",
        price: float = 0.0,
        ret_72h: float = 0.0,
        ret_48h: float = 0.0,
        ret_24h: float = 0.0,
        htf_structure: str = "",
        ema50_4h: float = 0.0,
        ema200_4h: float = 0.0,
        ema_slope_4h: float = 0.0,
        htf_ready: bool = False,
    ) -> RegimeDecision:
        e50 = _safe(ema50)
        e200 = _safe(ema200)
        a = _safe(atr)
        adx_v = _safe(adx)
        btc = str(btc_bias or "").upper().strip()
        if btc in {"BUY", "BULL", "BULLISH", "UP"}:
            btc = "LONG"
        elif btc in {"SELL", "BEAR", "BEARISH", "DOWN"}:
            btc = "SHORT"
        elif btc not in {"LONG", "SHORT"}:
            btc = "FLAT"

        mr = classify_market_regime(
            ema50=e50,
            ema200=e200,
            atr=a,
            adx=adx_v,
            symbol_bias=symbol_bias,
            strong_threshold=self.strong_threshold,
            transition_threshold=self.transition_threshold,
            ret_72h=ret_72h,
            ret_48h=ret_48h,
            ret_24h=ret_24h,
            htf_structure=htf_structure,
            ema50_4h=ema50_4h,
            ema200_4h=ema200_4h,
            ema_slope_4h=ema_slope_4h,
            htf_ready=htf_ready,
        )
        ts = float(mr.trend_strength or 0.0)

        # Signed symbol score in [-1, 1]: direction * normalized strength
        if e50 > e200:
            sym_sign = 1.0
        elif e50 < e200:
            sym_sign = -1.0
        else:
            sym_sign = 0.0
        denom = max(self.strong_threshold, 1e-9)
        sym_score = sym_sign * min(1.0, ts / denom)

        if btc == "LONG":
            btc_score = 1.0
        elif btc == "SHORT":
            btc_score = -1.0
        else:
            btc_score = 0.0

        score = self.symbol_weight * sym_score + self.btc_weight * btc_score
        score = max(-1.0, min(1.0, float(score)))

        # Base from existing 4-class engine, then map to frozen names
        regime = normalize_regime(mr.regime)
        reasons = [str(mr.reason or "")]

        # Score gates (user freeze): |score| > 0.6 → strong; else not strong by score
        if score >= self.score_strong:
            score_regime = REGIME_STRONG_UP
        elif score <= -self.score_strong:
            score_regime = REGIME_STRONG_DOWN
        elif ts >= self.transition_threshold:
            score_regime = REGIME_TRANSITION
        else:
            score_regime = REGIME_RANGE

        # Combine: HTF base owns STRONG. Score may downgrade, never promote.
        if regime in {REGIME_STRONG_UP, REGIME_STRONG_DOWN} and score_regime == regime:
            out = regime
            reasons.append(f"agree_score={score:.3f}")
        elif regime in {REGIME_STRONG_UP, REGIME_STRONG_DOWN} and score_regime in {
            REGIME_STRONG_UP,
            REGIME_STRONG_DOWN,
        } and regime != score_regime:
            out = REGIME_TRANSITION
            reasons.append(f"dir_conflict base={regime} score_side={score_regime}")
        elif regime in {REGIME_STRONG_UP, REGIME_STRONG_DOWN} and btc in {"LONG", "SHORT"}:
            if (regime == REGIME_STRONG_UP and btc == "SHORT") or (
                regime == REGIME_STRONG_DOWN and btc == "LONG"
            ):
                out = REGIME_TRANSITION
                reasons.append(f"btc_conflict btc={btc}")
            else:
                # 3m score may not promote to STRONG; it also must not demote HTF STRONG.
                out = regime
                reasons.append("base_strong_btc_ok")
        elif regime in {REGIME_STRONG_UP, REGIME_STRONG_DOWN}:
            out = regime
            reasons.append(f"htf_strong keep={regime}")
        else:
            # RANGE / TRANSITION: score cannot lift to STRONG
            if regime == REGIME_RANGE and score_regime == REGIME_RANGE:
                out = REGIME_RANGE
                reasons.append("range_hold")
            else:
                out = REGIME_TRANSITION if regime == REGIME_TRANSITION else (
                    REGIME_RANGE if score_regime == REGIME_RANGE else REGIME_TRANSITION
                )
                reasons.append(f"no_promote base={regime} score_side={score_regime}")

        if out not in _VALID:
            out = REGIME_TRANSITION

        return RegimeDecision(
            regime=out,
            score=round(score, 4),
            trend_strength=round(ts, 4),
            direction=str(mr.direction or "NEUTRAL"),
            mr_allowed=self.allow_mean_reversion(out),
            trend_allowed=self.allow_trend_engine(out),
            ema50=e50,
            ema200=e200,
            atr=a,
            adx=adx_v,
            btc_bias=btc,
            reason=";".join(r for r in reasons if r),
            symbol=str(symbol or ""),
            price=_safe(price),
        )


_DEFAULT_ROUTER = RegimeRouter()


def classify_regime(**kwargs: Any) -> RegimeDecision:
    return _DEFAULT_ROUTER.classify(**kwargs)


def decision_from_trader(
    trader: Any,
    *,
    symbol: str = "",
    price: float = 0.0,
    btc_bias: str = "",
    router: RegimeRouter | None = None,
) -> RegimeDecision | None:
    """Build a decision from V4LiveTrader indicator state. Returns None if not ready."""
    try:
        ema50 = float(getattr(trader, "_ema_50", 0.0) or 0.0)
        ema200 = float(getattr(trader, "_ema_200", 0.0) or 0.0)
        atr = float(getattr(trader, "_cur_atr", float("nan")))
    except (TypeError, ValueError):
        return None
    if ema50 <= 0.0 or ema200 <= 0.0 or atr != atr or atr <= 0.0:
        return None
    try:
        adx = float(getattr(trader, "_cur_adx", 0.0) or 0.0)
        if adx != adx:
            adx = 0.0
    except (TypeError, ValueError):
        adx = 0.0
    htf = getattr(trader, "_htf", None)
    snap = None
    try:
        snap = htf.snapshot() if htf is not None else None
    except Exception:
        snap = None
    r = router or _DEFAULT_ROUTER
    return r.classify(
        ema50=ema50,
        ema200=ema200,
        atr=atr,
        adx=adx,
        btc_bias=btc_bias,
        symbol=symbol,
        price=price,
        ret_72h=float(getattr(snap, "ret_72h", 0.0) or 0.0) if snap is not None else 0.0,
        ret_48h=float(getattr(snap, "ret_48h", 0.0) or 0.0) if snap is not None else 0.0,
        ret_24h=float(getattr(snap, "ret_24h", 0.0) or 0.0) if snap is not None else 0.0,
        htf_structure=str(getattr(snap, "structure", "") or "") if snap is not None else "",
        ema50_4h=float(getattr(snap, "ema50_4h", 0.0) or 0.0) if snap is not None else 0.0,
        ema200_4h=float(getattr(snap, "ema200_4h", 0.0) or 0.0) if snap is not None else 0.0,
        ema_slope_4h=float(getattr(snap, "ema_slope_4h", 0.0) or 0.0) if snap is not None else 0.0,
        htf_ready=bool(getattr(snap, "ready", False)) if snap is not None else False,
    )


def append_shadow_record(
    state_dir: Path | str,
    decision: RegimeDecision,
    *,
    extra: dict[str, Any] | None = None,
    dedupe: bool = True,
) -> bool:
    """Append one shadow row. Returns True if written."""
    if not shadow_enabled():
        return False
    d = Path(state_dir)
    path = d / "regime_router_shadow.jsonl"
    row = decision.to_dict()
    row["ts"] = time.time()
    row["shadow"] = True
    row["enforce"] = bool(enforce_enabled())
    if extra:
        row.update(extra)
    key = f"{decision.symbol}|{decision.regime}|{decision.mr_allowed}|{decision.trend_allowed}|{row['enforce']}"
    with _SHADOW_LOCK:
        if dedupe and _LAST_SHADOW_KEY.get(str(decision.symbol)) == key:
            return False
        _LAST_SHADOW_KEY[str(decision.symbol)] = key
        d.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return True


_TREND_SHADOW_LAST: dict[str, str] = {}


def append_trend_candidate_shadow(
    state_dir: Path | str,
    decision: RegimeDecision,
    *,
    bar_ts_ms: int = 0,
) -> bool:
    """P2: log trend-world candidate without placing an order."""
    if not shadow_enabled():
        return False
    if not decision.trend_allowed:
        return False
    side = "LONG" if decision.regime == REGIME_STRONG_UP else (
        "SHORT" if decision.regime == REGIME_STRONG_DOWN else ""
    )
    if not side:
        return False
    d = Path(state_dir)
    path = d / "regime_router_trend_shadow.jsonl"
    row = {
        "ts": time.time(),
        "symbol": decision.symbol,
        "regime": decision.regime,
        "side": side,
        "score": decision.score,
        "trend_strength": decision.trend_strength,
        "price": decision.price,
        "btc_bias": decision.btc_bias,
        "bar_ts_ms": int(bar_ts_ms or 0),
        "opens_enabled": bool(trend_opens_enabled()),
        "note": "candidate_only_no_order" if not trend_opens_enabled() else "trend_opens_flag_on",
    }
    key = f"{decision.symbol}|{decision.regime}|{side}"
    with _SHADOW_LOCK:
        if _TREND_SHADOW_LAST.get(str(decision.symbol)) == key:
            return False
        _TREND_SHADOW_LAST[str(decision.symbol)] = key
        d.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return True


def maybe_shadow_from_trader(
    *,
    state_dir: Path | str,
    trader: Any,
    symbol: str,
    price: float = 0.0,
    btc_bias: str = "",
    bar_ts_ms: int = 0,
) -> RegimeDecision | None:
    """Live hook: classify + optional jsonl. Blocking is separate (enforce gate)."""
    if not shadow_enabled() and not enforce_enabled() and not trend_opens_enabled():
        return None
    decision = decision_from_trader(trader, symbol=symbol, price=price, btc_bias=btc_bias)
    if decision is None:
        return None
    if shadow_enabled():
        append_shadow_record(
            state_dir,
            decision,
            extra={"bar_ts_ms": int(bar_ts_ms or 0)},
            dedupe=True,
        )
        append_trend_candidate_shadow(state_dir, decision, bar_ts_ms=int(bar_ts_ms or 0))
    return decision


def evaluate_mr_open_from_trader(
    trader: Any,
    *,
    symbol: str,
    price: float = 0.0,
    btc_bias: str = "",
) -> tuple[bool, str, RegimeDecision | None]:
    """Return (allowed, reason, decision) for an imminent MR open."""
    decision = decision_from_trader(trader, symbol=symbol, price=price, btc_bias=btc_bias)
    ok, reason = check_mr_open_allowed(decision)
    return ok, reason, decision


def evaluate_trend_open_from_trader(
    trader: Any,
    *,
    symbol: str,
    price: float = 0.0,
    btc_bias: str = "",
) -> tuple[bool, str, RegimeDecision | None]:
    """Return (allowed, reason, decision) for an imminent TREND open."""
    try:
        decision = decision_from_trader(trader, symbol=symbol, price=price, btc_bias=btc_bias)
        ok, reason = check_trend_open_allowed(decision)
        return ok, reason, decision
    except Exception:
        return False, "RegimeRouter_Trend_Denied(exception)", None

