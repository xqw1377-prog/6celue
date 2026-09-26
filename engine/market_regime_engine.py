"""Market Regime Engine — 4-class regime classification.

Replaces 3-class (TREND/HYBRID/CHOP) with 4-class:
    STRONG_UPTREND   — 4H/1D structure + 72h return, ADX does not veto
    STRONG_DOWNTREND — same, bearish
    RANGE            — Low HTF trend, mean-reversion friendly
    TRANSITION       — Mixed signals, defensive mode

3m |EMA50-EMA200|/ATR (~10h) is confirmation / RANGE vs TRANSITION only.
It cannot create STRONG by itself. High ADX cannot create STRONG.
Low ADX can veto STRONG. High ADX can veto RANGE.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from engine.htf_structure import adx_range_max, adx_strong_min, htf_ret_threshold


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


@dataclass
class MarketRegime:
    regime: str          # STRONG_UPTREND / STRONG_DOWNTREND / RANGE / TRANSITION
    trend_strength: float  # abs(EMA50 - EMA200) / ATR (3m, diagnostic only)
    direction: str       # BULLISH / BEARISH / NEUTRAL
    ema50: float
    ema200: float
    atr: float
    adx: float
    reason: str


def classify_market_regime(
    *,
    ema50: float,
    ema200: float,
    atr: float,
    adx: float = 0.0,
    symbol_bias: str = "",
    strong_threshold: float = 1.5,
    transition_threshold: float = 0.8,
    ret_72h: float = 0.0,
    ret_48h: float = 0.0,
    ret_24h: float = 0.0,
    htf_structure: str = "",
    ema50_4h: float = 0.0,
    ema200_4h: float = 0.0,
    ema_slope_4h: float = 0.0,
    htf_ready: bool = False,
) -> MarketRegime:
    """Classify market into 4 regimes.

    Large-trend (STRONG_*) uses 4H structure / 4H EMA slope PLUS 72h return.
    3m trend_strength only separates RANGE vs TRANSITION when HTF is not STRONG.
    ADX is a veto: low ADX blocks STRONG; high ADX blocks RANGE.
    """
    e50 = _safe(ema50)
    e200 = _safe(ema200)
    a = _safe(atr)
    adx_val = _safe(adx)
    bias = str(symbol_bias or "").upper()
    ret = _safe(ret_72h)
    ret48 = _safe(ret_48h)
    ret24 = _safe(ret_24h)
    struct = str(htf_structure or "").upper().strip()
    e50_4h = _safe(ema50_4h)
    e200_4h = _safe(ema200_4h)
    slope = _safe(ema_slope_4h)

    if a > 0 and e200 > 0:
        trend_strength = abs(e50 - e200) / a
    else:
        trend_strength = 0.0

    if bias in {"STRONG_BULLISH", "BULLISH"}:
        direction = "BULLISH"
    elif bias in {"STRONG_BEARISH", "BEARISH"}:
        direction = "BEARISH"
    elif e50_4h > 0 and e200_4h > 0 and e50_4h > e200_4h:
        direction = "BULLISH"
    elif e50_4h > 0 and e200_4h > 0 and e50_4h < e200_4h:
        direction = "BEARISH"
    elif e50 > e200:
        direction = "BULLISH"
    elif e50 < e200:
        direction = "BEARISH"
    else:
        direction = "NEUTRAL"

    ret_thr = htf_ret_threshold()
    adx_min = adx_strong_min()
    adx_hi = adx_range_max()

    htf_up = struct == "HHHL" or (e50_4h > 0 and e200_4h > 0 and e50_4h > e200_4h and slope >= 0)
    htf_dn = struct == "LHLL" or (e50_4h > 0 and e200_4h > 0 and e50_4h < e200_4h and slope <= 0)
    # 48h/24h same threshold: detect a new one-sided move before 72h dilutes it.
    ret_up = ret >= ret_thr or ret48 >= ret_thr or ret24 >= ret_thr
    ret_dn = ret <= -ret_thr or ret48 <= -ret_thr or ret24 <= -ret_thr

    want_up = bool(htf_ready and htf_up and ret_up)
    want_dn = bool(htf_ready and htf_dn and ret_dn)
    # 3m ADX lags a smooth grind. Large HTF return already proves one-sidedness.
    adx_exempt = abs(ret) >= max(ret_thr * 2.0, 0.08) or abs(ret48) >= max(ret_thr * 2.0, 0.08)
    adx_blocks_strong = (adx_val < adx_min) and (not adx_exempt)
    if want_up and want_dn:
        want_up = False
        want_dn = False

    if want_up and not adx_blocks_strong:
        regime = "STRONG_UPTREND"
        direction = "BULLISH"
        reason = (
            f"htf_up struct={struct or '-'} ret72h={ret:.3f} "
            f"adx={adx_val:.1f}>={adx_min:.0f}"
        )
    elif want_dn and not adx_blocks_strong:
        regime = "STRONG_DOWNTREND"
        direction = "BEARISH"
        reason = (
            f"htf_dn struct={struct or '-'} ret72h={ret:.3f} "
            f"adx={adx_val:.1f}>={adx_min:.0f}"
        )
    elif want_up or want_dn:
        regime = "TRANSITION"
        reason = f"htf_strong_adx_veto adx={adx_val:.1f}<{adx_min:.0f}"
    elif adx_val >= adx_hi:
        regime = "TRANSITION"
        reason = f"adx={adx_val:.1f}>={adx_hi:.0f} veto_RANGE (no HTF STRONG)"
    elif trend_strength >= transition_threshold:
        regime = "TRANSITION"
        reason = f"3m_ts={trend_strength:.2f}>={transition_threshold:.2f} no_htf_strong"
    else:
        regime = "RANGE"
        reason = f"3m_ts={trend_strength:.2f}<{transition_threshold:.2f} no_htf_strong"

    _ = strong_threshold  # kept for API compatibility; 3m ts no longer creates STRONG
    return MarketRegime(
        regime=regime,
        trend_strength=round(trend_strength, 4),
        direction=direction,
        ema50=e50,
        ema200=e200,
        atr=a,
        adx=adx_val,
        reason=reason,
    )


def get_regime_policy(regime: str) -> dict:
    """Get trading policy for a given regime.

    Returns:
        {
            "allow_long": bool,
            "allow_short": bool,
            "allow_mean_reversion": bool,
            "size_mult": float,
            "trail_mode": str,
        }
    """
    policies = {
        "STRONG_UPTREND": {
            "allow_long": True,
            "allow_short": False,
            "allow_mean_reversion": False,
            "size_mult": 1.0,
            "trail_mode": "AGGRESSIVE",
        },
        "STRONG_DOWNTREND": {
            "allow_long": False,
            "allow_short": True,
            "allow_mean_reversion": False,
            "size_mult": 1.0,
            "trail_mode": "AGGRESSIVE",
        },
        "RANGE": {
            "allow_long": True,
            "allow_short": True,
            "allow_mean_reversion": True,
            "size_mult": 1.0,
            "trail_mode": "LIGHT",
        },
        "TRANSITION": {
            "allow_long": True,
            "allow_short": True,
            "allow_mean_reversion": True,
            "size_mult": 0.5,
            "trail_mode": "LIGHT",
        },
    }
    return policies.get(regime, policies["TRANSITION"])


def should_block_entry(
    regime: MarketRegime,
    side: str,
    trend_alignment: str,
) -> tuple[bool, str]:
    """Block entry based on regime and direction.

    STRONG_UPTREND + SHORT → BLOCK
    STRONG_DOWNTREND + LONG → BLOCK
    RANGE → allow both
    TRANSITION → allow both (reduced size)
    """
    side = str(side or "").upper()
    alignment = str(trend_alignment or "").upper()

    policy = get_regime_policy(regime.regime)

    if side == "LONG" and not policy["allow_long"]:
        return True, f"Regime_Block_LONG_in_{regime.regime} ({regime.reason})"

    if side == "SHORT" and not policy["allow_short"]:
        return True, f"Regime_Block_SHORT_in_{regime.regime} ({regime.reason})"

    if alignment == "COUNTERTREND":
        if regime.regime == "STRONG_UPTREND" and side == "SHORT":
            return True, f"Countertrend_Block_SHORT_in_STRONG_UPTREND ({regime.reason})"
        if regime.regime == "STRONG_DOWNTREND" and side == "LONG":
            return True, f"Countertrend_Block_LONG_in_STRONG_DOWNTREND ({regime.reason})"

    return False, ""
