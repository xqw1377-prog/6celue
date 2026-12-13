"""开仓质量闸门：omega 门槛、尖峰过滤、同币止损冷却。"""

from __future__ import annotations

import math
import os
import time
from typing import Any

# symbol -> (until_ts, side, reason)
_SL_COOLDOWN: dict[str, tuple[float, str, str]] = {}


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except Exception:
        return float(default)


def _env_truthy(name: str, default: str = "1") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def open_min_omega() -> float:
    return max(0.0, _env_float("V5_OPEN_MIN_OMEGA", 1.5))


def open_max_omega() -> float:
    """异常尖峰上限；0 表示不盖帽。"""
    return max(0.0, _env_float("V5_OPEN_MAX_OMEGA", 25.0))


def sl_cooldown_seconds() -> float:
    return max(0.0, _env_float("V5_SL_COOLDOWN_S", 3600.0))


def mark_sl_cooldown(symbol: str, *, side: str = "", reason: str = "sl") -> None:
    if not _env_truthy("V5_SL_COOLDOWN_ENABLE", "1"):
        return
    sym = str(symbol or "").upper().strip()
    if not sym:
        return
    ttl = sl_cooldown_seconds()
    if ttl <= 0:
        return
    _SL_COOLDOWN[sym] = (time.time() + ttl, str(side or "").upper(), str(reason or "sl"))


def clear_sl_cooldown(symbol: str) -> None:
    _SL_COOLDOWN.pop(str(symbol or "").upper().strip(), None)


def check_sl_cooldown(symbol: str, *, side: str = "") -> tuple[bool, str]:
    """
    Returns (blocked, reason).
    blocked=True 表示仍在冷却，应拒绝开仓。
    """
    if not _env_truthy("V5_SL_COOLDOWN_ENABLE", "1"):
        return False, ""
    sym = str(symbol or "").upper().strip()
    rec = _SL_COOLDOWN.get(sym)
    if not rec:
        return False, ""
    until, prev_side, why = rec
    now = time.time()
    if now >= until:
        _SL_COOLDOWN.pop(sym, None)
        return False, ""
    # 默认同币任意方向都冷却；若设置 V5_SL_COOLDOWN_SAME_SIDE_ONLY=1 则仅同向
    if _env_truthy("V5_SL_COOLDOWN_SAME_SIDE_ONLY", "0"):
        sd = str(side or "").upper()
        ps = str(prev_side or "").upper()
        if sd and ps and sd != ps and sd not in {ps, "BUY" if ps == "LONG" else "SELL"}:
            # normalize
            def _n(x: str) -> str:
                x = x.upper()
                if x in {"BUY", "LONG"}:
                    return "LONG"
                if x in {"SELL", "SHORT"}:
                    return "SHORT"
                return x
            if _n(sd) != _n(ps):
                return False, ""
    left = until - now
    return True, f"SlCooldown({why},left={left:.0f}s)"


def _norm_side(x: str) -> str:
    s = str(x or "").upper().strip()
    if s in {"BUY", "LONG"}:
        return "LONG"
    if s in {"SELL", "SHORT"}:
        return "SHORT"
    return s


def _norm_bias(x: str) -> str:
    """统一趋势词表：BULLISH/BEARISH/LONG/SHORT → LONG/SHORT，其余 FLAT。"""
    s = str(x or "").upper().strip()
    if s in {"LONG", "BUY", "BULLISH", "STRONG_BULLISH", "TREND_BULL"}:
        return "LONG"
    if s in {"SHORT", "SELL", "BEARISH", "STRONG_BEARISH", "TREND_BEAR"}:
        return "SHORT"
    return "FLAT"


def coerce_omega(omega: Any) -> float:
    """Finite omega, or nan if missing/unready. Never collapse nan/None to 0.0."""
    if omega is None:
        return float("nan")
    try:
        om = float(omega)
    except (TypeError, ValueError):
        return float("nan")
    if not math.isfinite(om):
        return float("nan")
    return om


def check_omega_stability(pending: float, current: float) -> tuple[bool, str]:
    """Reject confirm-bar entries whose omega exploded vs the pending print.

    Live omega often jumps 3→20 during the confirm window; those prints are
    noise, not edge (losers in the last 48h had higher entry omega than winners).
    """
    p = coerce_omega(pending)
    c = coerce_omega(current)
    if not math.isfinite(p) or p <= 0.0:
        return True, "OK"
    if not math.isfinite(c) or c <= 0.0:
        return False, "OmegaUnavailable"
    try:
        mult = float(os.environ.get("V5_OMEGA_UNSTABLE_MULT", "2.5") or 2.5)
    except (TypeError, ValueError):
        mult = 2.5
    mult = max(1.2, mult)
    mx = open_max_omega()
    if mx > 0 and c > mx:
        return False, f"OmegaSpike({c:.2f}>{mx:.2f})"
    if c >= max(6.0, p) and c > p * mult:
        return False, f"OmegaUnstable({p:.2f}->{c:.2f})"
    return True, "OK"


def live_confirm_bars(
    golden: int,
    *,
    tier: str = "",
    omega: float = float("nan"),
) -> int:
    """Live confirm wait. Caps long golden confirms; S-tier waits 1 bar.

    When V5_STRATEGY_PARITY_MODE=1, use golden confirm verbatim (confirm=0 → 1 bar lag).
    """
    g = max(0, int(golden or 0))
    if str(os.environ.get("V5_STRATEGY_PARITY_MODE", "0") or "0").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }:
        return 1 if g <= 0 else g
    if g <= 0:
        return 1
    try:
        cap = int(float(os.environ.get("V5_LIVE_CONFIRM_BARS_MAX", "3") or 3))
    except (TypeError, ValueError):
        cap = 3
    n = min(g, max(1, cap))
    tr = str(tier or "").upper().strip()
    om = coerce_omega(omega)
    s_thr = _env_float("SIGNAL_TIER_S_OMEGA", 3.5)
    is_s = tr == "S" or (math.isfinite(om) and om >= s_thr)
    if is_s:
        try:
            s_n = int(float(os.environ.get("V5_LIVE_CONFIRM_BARS_S", "1") or 1))
        except (TypeError, ValueError):
            s_n = 1
        n = min(n, max(1, s_n))
    return n


def check_omega_gate(omega: float, *, side: str = "") -> tuple[bool, str]:
    """Returns (ok, reason). ok=False 应拒绝开仓。"""
    om = coerce_omega(omega)
    if not math.isfinite(om) or om <= 0.0:
        return False, "OmegaUnavailable"
    mn = _effective_open_min_omega(side)
    mx = open_max_omega()
    if om < mn:
        return False, f"OmegaTooLow({om:.2f}<{mn:.2f})"
    if mx > 0 and om > mx:
        return False, f"OmegaSpike({om:.2f}>{mx:.2f})"
    return True, "OK"


def reversal_open_side() -> str:
    """Side that follows a stopped fast move. That side is not counter-trend.

    stalled=DOWN means the drop has stopped, so longs use the normal floor.
    stalled=UP means the rally has stopped, so shorts use the normal floor.
    The opposite side stays the hard side. Empty when no 4H reversal is on.
    """
    try:
        from engine.orthogonal.directional_guard import last_directional_guard

        why = str(getattr(last_directional_guard(), "block_reason", "") or "")
    except Exception:
        return ""
    if not (
        why.startswith("IMPULSE_4H_REVERSAL")
        or why.startswith("ENGINE_4H_REVERSAL")
    ):
        return ""
    if "stalled=DOWN" in why:
        return "LONG"
    if "stalled=UP" in why:
        return "SHORT"
    return ""


def _p0_counter_side() -> str:
    """P0 lean / DIRECTIONAL counter side. Empty when the guard is off or has no lean."""
    try:
        from engine.orthogonal.directional_guard import counter_to_lean_side, guard_enabled

        if not guard_enabled():
            return ""
        return str(counter_to_lean_side() or "")
    except Exception:
        return ""


def _p0_lean_side() -> str:
    ct = _p0_counter_side()
    if ct == "LONG":
        return "SHORT"
    if ct == "SHORT":
        return "LONG"
    return ""


def _range_bias_side() -> str:
    """4h/portfolio weak-to-strong bias as LONG/SHORT. Empty when unset."""
    from engine.orthogonal.constants import (
        BIAS_CLEAR_DOWN,
        BIAS_CLEAR_UP,
        BIAS_STRONG_DOWN,
        BIAS_STRONG_UP,
        BIAS_WEAK_DOWN,
        BIAS_WEAK_UP,
    )

    bias = _live_directional_bias()
    if bias in {BIAS_WEAK_UP, BIAS_CLEAR_UP, BIAS_STRONG_UP}:
        return "LONG"
    if bias in {BIAS_WEAK_DOWN, BIAS_CLEAR_DOWN, BIAS_STRONG_DOWN}:
        return "SHORT"
    return ""


def p0_range_bias_conflict() -> tuple[bool, str, str]:
    """True when 24h P0 lean and 4h 震荡偏多/偏空 point opposite ways."""
    lean = _p0_lean_side()
    rng = _range_bias_side()
    if lean and rng and lean != rng:
        return True, lean, rng
    return False, lean, rng


def _p0_range_disagree_floors() -> tuple[float, float]:
    """(aligned_floor, counter_floor) when P0 vs 4h bias disagree."""
    base = max(open_min_omega(), _env_float("V5_OPEN_MIN_OMEGA", 1.5))
    aligned = max(base, _env_float("V5_P0_RANGE_DISAGREE_OMEGA", 2.5))
    counter = max(
        aligned,
        _env_float("V5_OPEN_MIN_OMEGA_COUNTER_TREND", 3.0),
        _env_float("V5_P0_RANGE_DISAGREE_COUNTER_OMEGA", 3.5),
    )
    return aligned, counter


def _with_weak_bias_align(side: str) -> bool:
    from engine.orthogonal.constants import BIAS_WEAK_DOWN, BIAS_WEAK_UP

    sd = _norm_side(side)
    conflict, _, _ = p0_range_bias_conflict()
    if conflict:
        return False
    p0_ct = _p0_counter_side()
    if p0_ct:
        # 24h P0 lean is the live side. 4h WEAK_UP must not discount P0-counter longs.
        return sd != p0_ct
    bias = _live_directional_bias()
    return (
        (bias == BIAS_WEAK_DOWN and sd == "SHORT")
        or (bias == BIAS_WEAK_UP and sd == "LONG")
    )


def _effective_open_min_omega(side: str = "") -> float:
    base = open_min_omega()
    conflict, _, _ = p0_range_bias_conflict()
    if conflict:
        aligned, counter = _p0_range_disagree_floors()
        sd = _norm_side(side)
        p0_ct = _p0_counter_side()
        if p0_ct and sd == p0_ct:
            return counter
        return aligned
    if not _with_weak_bias_align(side):
        return base
    delta = min(0.20, max(0.0, _env_float("V5_WEAK_BIAS_ALIGN_OMEGA_DELTA", 0.15)))
    return max(0.0, base - delta)


def _live_directional_bias() -> str:
    try:
        from engine.orthogonal.constants import BIAS_NONE
        from engine.orthogonal.runtime import last_portfolio_decision
        dec = last_portfolio_decision()
        if dec is None:
            return BIAS_NONE
        return str(getattr(dec, "directional_bias", "") or BIAS_NONE).upper() or BIAS_NONE
    except Exception:
        return "NONE"


def oscillating_trend_block_counter_enabled() -> bool:
    """震荡偏多/偏空时禁止逆向新开（含原 1 槽逆势额度）。默认开。"""
    return _env_truthy("V5_OSCILLATING_TREND_BLOCK_COUNTER", "1")


def is_oscillating_trend_market() -> bool:
    from engine.orthogonal.constants import BIAS_WEAK

    return _live_directional_bias() in BIAS_WEAK


def is_counter_to_confirmed_direction(side: str) -> bool:
    ct = confirmed_counter_side()
    if not ct:
        return False
    return _norm_side(side) == ct


def check_oscillating_trend_counter_open(side: str) -> tuple[bool, str]:
    """WEAK_UP/DOWN：禁止 lean 逆向新开；已有逆势仓不动，只挡加仓/新开。"""
    if not oscillating_trend_block_counter_enabled():
        return True, "OK"
    if not is_oscillating_trend_market():
        return True, "OK"
    if not is_counter_to_confirmed_direction(side):
        return True, "OK"
    bias = _live_directional_bias()
    sd = _norm_side(side)
    return False, f"OscillatingTrendCounterBlock({bias},{sd})"


def max_weak_bias_counter_positions() -> int:
    """WEAK_UP/DOWN reverse-open cap. 0 = no reverse lots."""
    if oscillating_trend_block_counter_enabled() and is_oscillating_trend_market():
        return 0
    try:
        v = int(float(os.environ.get("V5_WEAK_BIAS_COUNTER_MAX", "1") or 1))
    except (TypeError, ValueError):
        v = 1
    return max(0, v)


def weak_bias_counter_side(bias: str | None = None) -> str:
    """LONG under WEAK_DOWN, SHORT under WEAK_UP; empty if not a weak bias."""
    from engine.orthogonal.constants import BIAS_WEAK_DOWN, BIAS_WEAK_UP

    if bias is None:
        return confirmed_counter_side()
    b = str(bias or "").upper()
    if b == BIAS_WEAK_DOWN:
        return "LONG"
    if b == BIAS_WEAK_UP:
        return "SHORT"
    return ""


def confirmed_counter_side() -> str:
    """Reverse side once P0 lean / DIRECTIONAL or portfolio bias is set.

    Does not grant TREND. Empty when the book is chop / OFF with no lean.
    """
    from engine.orthogonal.constants import (
        BIAS_CLEAR_DOWN,
        BIAS_CLEAR_UP,
        BIAS_STRONG_DOWN,
        BIAS_STRONG_UP,
        BIAS_WEAK_DOWN,
        BIAS_WEAK_UP,
    )

    try:
        from engine.orthogonal.directional_guard import counter_to_lean_side

        side = counter_to_lean_side()
        if side and side != reversal_open_side():
            return side
    except Exception:
        pass
    opened = reversal_open_side()
    bias = _live_directional_bias()
    if bias in {BIAS_WEAK_DOWN, BIAS_CLEAR_DOWN, BIAS_STRONG_DOWN} and opened != "LONG":
        return "LONG"
    if bias in {BIAS_WEAK_UP, BIAS_CLEAR_UP, BIAS_STRONG_UP} and opened != "SHORT":
        return "SHORT"
    return ""


def counter_cull_enabled() -> bool:
    return str(os.environ.get("V5_COUNTER_CULL_ENABLE", "1") or "1").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def check_weak_bias_counter_cap(side: str, *, counter_open_n: int) -> tuple[bool, str]:
    """At most one reverse position while direction is confirmed (P0 or bias)."""
    sd = _norm_side(side)
    if sd == reversal_open_side():
        return True, "OK"
    ok_ot, why_ot = check_oscillating_trend_counter_open(side)
    if not ok_ot:
        return False, why_ot
    counter = confirmed_counter_side()
    if not counter:
        return True, "OK"
    if sd != counter:
        return True, "OK"
    cap = max_weak_bias_counter_positions()
    n = int(counter_open_n or 0)
    if cap <= 0:
        tag = _live_directional_bias() or "P0"
        return False, f"OscillatingTrendCounterCapZero({sd},{tag})"
    if n >= cap:
        tag = _live_directional_bias() or "P0"
        return False, f"WeakBiasCounterCap({sd}={n}>={cap},{tag})"
    return True, "OK"


def _live_breadth_state() -> str:
    try:
        from engine.orthogonal.runtime import get_runtime

        b = getattr(get_runtime(), "breadth", None)
        return str(getattr(getattr(b, "state", None), "state", "") or "").upper()
    except Exception:
        return ""


def check_counter_open_risk_off(*, side: str) -> tuple[bool, str]:
    """RISK_OFF + confirmed direction: do not add the reverse side (MR currently could)."""
    if not _env_truthy("V5_RISK_OFF_BLOCK_COUNTER", "1"):
        return True, "OK"
    sd = _norm_side(side)
    counter = confirmed_counter_side()
    if not counter or sd != counter:
        return True, "OK"
    st = _live_breadth_state()
    if st == "RISK_OFF":
        return False, f"RiskOffBlockCounter({sd})"
    return True, "OK"


def check_directional_bias_omega_gate(omega: float, *, side: str = "") -> tuple[bool, str]:
    """P0 lean vs 4h 震荡偏多/偏空: raise floors. Else price counter, small with-side reward.

    P0 lean counter uses the same omega floor (default 3.0) even when bias is not WEAK.
    """
    from engine.orthogonal.constants import BIAS_WEAK_DOWN, BIAS_WEAK_UP, BIAS_WEAK

    sd = _norm_side(side)
    if sd not in {"LONG", "SHORT"}:
        return True, "OK"
    if sd == reversal_open_side():
        return True, "OK"
    om = coerce_omega(omega)
    if not math.isfinite(om) or om <= 0.0:
        return False, "OmegaUnavailable"
    base = max(open_min_omega(), _env_float("V5_OPEN_MIN_OMEGA", 1.5))
    counter_floor = max(base, _env_float("V5_OPEN_MIN_OMEGA_COUNTER_TREND", 3.0))
    bias = _live_directional_bias()
    p0_ct = _p0_counter_side()
    conflict, p0_lean, rng_side = p0_range_bias_conflict()
    if conflict:
        aligned, disagree_ct = _p0_range_disagree_floors()
        if sd == p0_ct:
            ok_ot, why_ot = check_oscillating_trend_counter_open(sd)
            if not ok_ot:
                return False, why_ot
            if om < disagree_ct:
                return False, (
                    f"P0RangeDisagreeCounterOmegaTooLow("
                    f"{om:.2f}<{disagree_ct:.2f},P0_{p0_lean},4H_{rng_side})"
                )
            return True, "OK"
        if om < aligned:
            return False, (
                f"P0RangeDisagreeOmegaTooLow("
                f"{om:.2f}<{aligned:.2f},P0_{p0_lean},4H_{rng_side})"
            )
        return True, "OK"
    if p0_ct:
        if sd == p0_ct:
            ok_ot, why_ot = check_oscillating_trend_counter_open(sd)
            if not ok_ot:
                return False, why_ot
            if om < counter_floor:
                tag = bias or "P0_LEAN"
                return False, f"LeanCounterOmegaTooLow({om:.2f}<{counter_floor:.2f},{tag})"
            return True, "OK"
        need = _effective_open_min_omega(sd)
        if om < need:
            if need < base:
                return False, f"WeakBiasAlignOmegaTooLow({om:.2f}<{need:.2f},P0_LEAN)"
            return False, f"OmegaTooLow({om:.2f}<{need:.2f})"
        return True, "OK"
    if bias in BIAS_WEAK:
        with_bias = (
            (bias == BIAS_WEAK_DOWN and sd == "SHORT")
            or (bias == BIAS_WEAK_UP and sd == "LONG")
        )
        against_bias = (
            (bias == BIAS_WEAK_DOWN and sd == "LONG")
            or (bias == BIAS_WEAK_UP and sd == "SHORT")
        )
        if with_bias:
            need = _effective_open_min_omega(sd)
            if om < need:
                return False, f"WeakBiasAlignOmegaTooLow({om:.2f}<{need:.2f},{bias})"
            return True, "OK"
        if against_bias:
            ok_ot, why_ot = check_oscillating_trend_counter_open(sd)
            if not ok_ot:
                return False, why_ot
            if om < counter_floor:
                return False, f"WeakBiasCounterOmegaTooLow({om:.2f}<{counter_floor:.2f},{bias})"
            return True, "OK"
    counter = confirmed_counter_side()
    if counter and sd == counter:
        ok_ot, why_ot = check_oscillating_trend_counter_open(sd)
        if not ok_ot:
            return False, why_ot
        if om < counter_floor:
            tag = bias or "P0_LEAN"
            return False, f"LeanCounterOmegaTooLow({om:.2f}<{counter_floor:.2f},{tag})"
    return True, "OK"


def check_tier_gate(tier: str) -> tuple[bool, str]:
    allow = str(os.environ.get("OPEN_ALLOW_TIERS", "SA") or "SA").upper().strip()
    tr = str(tier or "B").upper().strip() or "B"
    if tr not in set(allow):
        return False, f"TierBlocked({tr} not in {allow})"
    return True, "OK"


def check_tier_omega_floor(tier: str, omega: float, *, side: str = "") -> tuple[bool, str]:
    """B 档单独抬 Ω 下限：保留 SAB 频率，挡 1.0 附近的噪声 B。"""
    tr = str(tier or "B").upper().strip() or "B"
    if tr != "B":
        return True, "OK"
    bmin = max(open_min_omega(), _env_float("V5_OPEN_MIN_OMEGA_TIER_B", 1.5))
    if p0_range_bias_conflict()[0]:
        aligned, counter = _p0_range_disagree_floors()
        p0_ct = _p0_counter_side()
        bmin = counter if p0_ct and _norm_side(side) == p0_ct else max(bmin, aligned)
    elif _with_weak_bias_align(side):
        delta = min(0.20, max(0.0, _env_float("V5_WEAK_BIAS_ALIGN_OMEGA_DELTA", 0.15)))
        bmin = max(0.0, bmin - delta)
    om = coerce_omega(omega)
    if not math.isfinite(om) or om <= 0.0:
        return False, "OmegaUnavailable"
    if om < bmin:
        return False, f"TierBOmegaTooLow({om:.2f}<{bmin:.2f})"
    return True, "OK"


def check_regime_gate(
    omega: float,
    *,
    tier: str = "",
    side: str = "",
    btc_bias: str = "",
    symbol_bias: str = "",
    engine_source: str = "",
) -> tuple[bool, str]:
    """
    胜率闸门：无趋势 / 逆大趋势一律不开。
    Returns (ok, reason).
    """
    if not _env_truthy("V5_REGIME_FLAT_GATE_ENABLE", "1"):
        return True, "OK"

    btc = _norm_bias(btc_bias)
    sym = _norm_bias(symbol_bias)
    sd = _norm_side(side)
    tr = str(tier or "B").upper().strip() or "B"
    om = coerce_omega(omega)
    flat_min = max(open_min_omega(), _env_float("V5_OPEN_MIN_OMEGA_FLAT", 2.5))

    if _env_truthy("V5_REQUIRE_BTC_TREND", "0") and btc not in {"LONG", "SHORT"}:
        return False, f"BtcTrendRequired(btc={btc or 'FLAT'})"

    s_ok = tr == "S" and math.isfinite(om) and om >= flat_min
    allow_s_flat = _env_truthy("V5_FLAT_ALLOW_TIER_S", "1")

    market_flat = (not btc or btc == "FLAT") and (not sym or sym == "FLAT")
    # Portfolio already selected the world. Flat BTC/symbol is habitat, not a veto.
    src = str(engine_source or "").upper().strip()
    if market_flat and src in {"MR", "TREND"}:
        market_flat = False
    if market_flat:
        if allow_s_flat and s_ok:
            pass
        elif _env_truthy("V5_FLAT_BLOCK_ALL", "1"):
            return False, "FlatBlockAll"
        elif tr == "B" and _env_truthy("V5_FLAT_BLOCK_TIER_B", "1"):
            return False, "FlatBlockTierB"
        elif not math.isfinite(om) or om <= 0.0:
            return False, "OmegaUnavailable"
        elif om < flat_min:
            return False, f"FlatOmegaTooLow({om:.2f}<{flat_min:.2f})"

    if _env_truthy("V5_REQUIRE_SYMBOL_ALIGN", "1") and sd in {"LONG", "SHORT"}:
        if sym not in {"LONG", "SHORT"}:
            if allow_s_flat and s_ok and btc in {"FLAT", sd}:
                pass
            else:
                return False, f"SymbolTrendRequired(side={sd},bias={sym or 'FLAT'})"
        elif sym != sd:
            return False, f"SymbolBiasMismatch(side={sd},bias={sym})"

    if (
        btc in {"LONG", "SHORT"}
        and sd in {"LONG", "SHORT"}
        and btc != sd
        and sd != reversal_open_side()
    ):
        from engine.orthogonal.constants import BIAS_TREND_GRADE, BIAS_WEAK
        bias = _live_directional_bias()
        if bias in BIAS_WEAK:
            if oscillating_trend_block_counter_enabled() and sd == confirmed_counter_side():
                return False, f"OscillatingTrendCounterBlock(side={sd},bias={bias},btc={btc})"
        elif bias in BIAS_TREND_GRADE:
            want_long = bias in {"CLEAR_UP", "STRONG_UP"}
            want_short = bias in {"CLEAR_DOWN", "STRONG_DOWN"}
            if (want_long and sd == "SHORT") or (want_short and sd == "LONG"):
                return False, f"CounterTrendBlocked(side={sd},bias={bias})"
        elif _env_truthy("V5_BLOCK_COUNTER_TREND", "1"):
            return False, f"CounterTrendBlocked(side={sd},btc={btc})"
        else:
            ct_min = max(flat_min, _env_float("V5_OPEN_MIN_OMEGA_COUNTER_TREND", 3.0))
            if om < ct_min:
                return False, f"CounterTrendOmegaTooLow({om:.2f}<{ct_min:.2f},btc={btc})"
    return True, "OK"


def check_btc_momentum_gate(side: str, omega: float) -> tuple[bool, str]:
    """极端动量闸门：BTC 短期(12h)动量过强时，逆势单抬高 omega 门槛。

    实盘事故(2026-08-20/21): BTC 12h +4.5%~+5.4% 急涨期间 3 笔逆势
    SHORT 全部扫损(-29R)。EMA200 慢速 bias 感知不到这种动量，补 12h 动量闸。
    抬门槛而非一刀切：S 档高 omega 均值回归仍放行。
    """
    if not _env_truthy("V5_BTC_MOMENTUM_GATE_ENABLE", "1"):
        return True, "OK"
    sd = _norm_side(side)
    if sd not in {"LONG", "SHORT"}:
        return True, "OK"
    thr = _env_float("V5_BTC_MOMENTUM_EXTREME_THR", 0.03)
    if thr <= 0:
        return True, "OK"
    try:
        from engine.alpha_override import BTCDirectionManager
        mom = BTCDirectionManager.get_momentum_pct()
    except Exception:
        return True, "OK"  # fail-open：闸门异常不阻塞开仓路径
    if mom is None or abs(mom) < thr:
        return True, "OK"
    mom_dir = "LONG" if mom > 0 else "SHORT"
    if mom_dir == sd:
        return True, "OK"  # 顺势不受限
    ct_min = _env_float("V5_BTC_MOMENTUM_CT_MIN_OMEGA", 3.5)
    om = coerce_omega(omega)
    if math.isfinite(om) and om >= ct_min:
        return True, "OK"
    return False, (
        f"ExtremeMomentumCT(mom={mom * 100:+.1f}%,omega={om:.2f}<{ct_min:.2f},side={sd})"
    )


def _cn_reverse_omega_floor(
    *,
    tier: str,
    side: str,
    btc_bias: str,
    engine_source: str,
) -> float:
    from engine.cn_session_breadth import reverse_omega_mult

    mult = reverse_omega_mult()
    floors = [open_min_omega()]
    if str(tier or "").upper().strip() == "B":
        floors.append(max(open_min_omega(), _env_float("V5_OPEN_MIN_OMEGA_TIER_B", 1.5)))
    if str(engine_source or "").upper().strip() == "TREND":
        floors.append(trend_min_omega())
    btc = _norm_bias(btc_bias)
    sd = _norm_side(side)
    if (
        btc in {"LONG", "SHORT"}
        and sd in {"LONG", "SHORT"}
        and btc != sd
        and sd != reversal_open_side()
    ):
        flat_min = max(open_min_omega(), _env_float("V5_OPEN_MIN_OMEGA_FLAT", 2.5))
        floors.append(max(flat_min, _env_float("V5_OPEN_MIN_OMEGA_COUNTER_TREND", 3.0)))
    return max(floors) * mult


def check_cn_session_breadth_gate(
    omega: float,
    *,
    side: str = "",
    tier: str = "",
    btc_bias: str = "",
    symbol_bias: str = "",
    engine_source: str = "",
) -> tuple[bool, str]:
    """CN 0:00 session: BTC leads + 19/24 same side → raise reverse Omega only."""
    _ = symbol_bias
    try:
        from engine.cn_session_breadth import breadth_gate_enabled, open_alignment
        from engine.breadth_manager import BreadthManager
    except Exception:
        return False, "CnBreadthUnknown"
    if not breadth_gate_enabled():
        return True, "OK"
    try:
        mgr = BreadthManager.get_instance()
        fact = mgr.snapshot()
        from engine.live.fact_snapshot import snapshot_is_fresh

        ok_f, why_f = snapshot_is_fresh(fact)
        if not ok_f:
            return False, f"CnBreadthStale({why_f})"
        snap = mgr.consensus()
        align = open_alignment(side, snap)
        if align != "reverse":
            return True, "OK"
        om = coerce_omega(omega)
        if not math.isfinite(om) or om <= 0.0:
            return False, "OmegaUnavailable"
        need = _cn_reverse_omega_floor(
            tier=tier, side=side, btc_bias=btc_bias, engine_source=engine_source,
        )
        if om + 1e-12 < need:
            return False, (
                f"CnBreadthReverse(omega={om:.2f}<{need:.2f},"
                f"btc={snap.btc_dir},same={snap.n_same}/{snap.n_valid})"
            )
        return True, "OK"
    except Exception:
        return False, "CnBreadthUnknown"


def check_mr_session_drift_gate(*, side: str = "", engine_source: str = "") -> tuple[bool, str]:
    """P0 directional defense. Rolling 4H/8H, not CN midnight.

    DIRECTIONAL stops reverse MR only. It does not grant TREND or flatten
    existing positions. STALE / thin coverage fail-closes new opens.
    """
    from engine.orthogonal.directional_guard import check_open
    return check_open(side=side, engine_source=engine_source)


def check_btc_shock_open_gate(*, side: str = "") -> tuple[bool, str]:
    """WATCH+ 急反时禁止新开与冲击方向冲突的仓。"""
    try:
        from engine.btc_shock_reversal import BtcShockReversalManager, blocks_new_open
        from engine.live.fact_snapshot import snapshot_is_fresh
        snap = BtcShockReversalManager.get().snapshot()
        ok_f, why_f = snapshot_is_fresh(snap)
        if not ok_f:
            return False, f"BtcShockStale({why_f})"
        if blocks_new_open(side, snap):
            return False, (
                f"BtcShockWatch({snap.event},{snap.level},"
                f"score={snap.score:.0f},dir={snap.shock_dir})"
            )
    except Exception:
        return False, "BtcShockUnknown"
    return True, "OK"


def check_btc_reversal_open_gate(*, side: str = "", resume_with_trend: bool = False) -> tuple[bool, str]:
    """CONFIRMING+ 反转时禁止新开与换边方向冲突的仓。CANDIDATE 不挡。

    resume_with_trend lifts only the with-trend side after a reclaim bar
    whose 3m/15m/30m volume all burst. The other side stays blocked.
    """
    try:
        from engine.btc_reversal import BtcReversalManager, blocks_new_open
        from engine.live.fact_snapshot import snapshot_is_fresh
        snap = BtcReversalManager.get().snapshot()
        ok_f, why_f = snapshot_is_fresh(snap)
        if not ok_f:
            return False, f"BtcReversalStale({why_f})"
        if blocks_new_open(side, snap, resume_with_trend=bool(resume_with_trend)):
            return False, (
                f"BtcReversalBlock({snap.state},{snap.event},"
                f"age={snap.age_s:.0f}s,disp={snap.disp_mag:.2f}%)"
            )
    except Exception:
        return False, "BtcReversalUnknown"
    return True, "OK"


def check_engine_handover_open_gate(*, side: str = "", engine_source: str = "") -> tuple[bool, str]:
    """DATA HEALTH + MR 失权 + 反转后 TREND 只获候选权。"""
    try:
        from engine.engine_handover import evaluate_open_overlay
        src = str(engine_source or "MR").upper().strip() or "MR"
        return evaluate_open_overlay(engine=src, side=side)
    except Exception:
        return False, "Handover_Exception"


def check_book_spine_open_gate(*, side: str = "") -> tuple[bool, str]:
    """CLEAR/STRONG 主线禁止新增逆势仓。已有仓 V1 不动。"""
    try:
        from engine.book_spine import BookSpineManager, blocks_counter_entry
        from engine.live.fact_snapshot import snapshot_is_fresh
        snap = BookSpineManager.get().snapshot()
        ok_f, why_f = snapshot_is_fresh(snap)
        if not ok_f:
            return False, f"BookSpineStale({why_f})"
        if blocks_counter_entry(side, snap):
            return False, (
                f"BookSpineBlock({snap.state},side={str(side or '').upper()},"
                f"age={snap.age_s:.0f}s,conf={snap.confidence:.0f})"
            )
    except Exception:
        return False, "BookSpineUnknown"
    return True, "OK"


def evaluate_open_quality(
    omega: float,
    *,
    symbol: str,
    side: str = "",
    tier: str = "",
    btc_bias: str = "",
    symbol_bias: str = "",
    pending_omega: float | None = None,
    engine_source: str = "",
    resume_with_trend: bool = False,
) -> tuple[bool, str]:
    ok_t, t_reason = check_tier_gate(tier)
    if not ok_t:
        return False, t_reason
    ok_b, b_reason = check_tier_omega_floor(tier, omega, side=side)
    if not ok_b:
        return False, b_reason
    ok, reason = check_omega_gate(omega, side=side)
    if not ok:
        return False, reason
    if pending_omega is not None:
        ok_s, s_reason = check_omega_stability(pending_omega, omega)
        if not ok_s:
            return False, s_reason
    ok_r, r_reason = check_regime_gate(
        omega,
        tier=tier,
        side=side,
        btc_bias=btc_bias,
        symbol_bias=symbol_bias,
        engine_source=engine_source,
    )
    if not ok_r:
        return False, r_reason
    ok_m, m_reason = check_btc_momentum_gate(side, omega)
    if not ok_m:
        return False, m_reason
    ok_c, c_reason = check_cn_session_breadth_gate(
        omega,
        side=side,
        tier=tier,
        btc_bias=btc_bias,
        symbol_bias=symbol_bias,
        engine_source=engine_source,
    )
    if not ok_c:
        return False, c_reason
    ok_d, d_reason = check_mr_session_drift_gate(side=side, engine_source=engine_source)
    if not ok_d:
        return False, d_reason
    ok_w, w_reason = check_directional_bias_omega_gate(omega, side=side)
    if not ok_w:
        return False, w_reason
    ok_ot, ot_reason = check_oscillating_trend_counter_open(side)
    if not ok_ot:
        return False, ot_reason
    ok_ro, ro_reason = check_counter_open_risk_off(side=side)
    if not ok_ro:
        return False, ro_reason
    ok_s, s_reason = check_btc_shock_open_gate(side=side)
    if not ok_s:
        return False, s_reason
    ok_v, v_reason = check_btc_reversal_open_gate(side=side, resume_with_trend=resume_with_trend)
    if not ok_v:
        return False, v_reason
    ok_p, p_reason = check_book_spine_open_gate(side=side)
    if not ok_p:
        return False, p_reason
    ok_h, h_reason = check_engine_handover_open_gate(side=side, engine_source=engine_source or "MR")
    if not ok_h:
        return False, h_reason
    blocked, cool_reason = check_sl_cooldown(symbol, side=side)
    if blocked:
        return False, cool_reason
    return True, "OK"


def trend_min_omega() -> float:
    """TREND 开仓最低 omega；默认与 MR 相同，可用 V5_TREND_MIN_OMEGA 单独抬高。"""
    return max(0.0, _env_float("V5_TREND_MIN_OMEGA", open_min_omega()))


def check_trend_omega_gate(omega: float, *, major_trend: bool = False, side: str = "") -> tuple[bool, str]:
    om = coerce_omega(omega)
    if not math.isfinite(om) or om <= 0.0:
        return False, "OmegaUnavailable"
    mn = trend_min_omega()
    # 顺势填 4 槽：用开仓底线，不再用 1.5 把趋势龙头挡在门外。
    sd = _norm_side(side)
    if sd in {"LONG", "SHORT"}:
        bias = _live_directional_bias()
        want = confirmed_counter_side()
        aligned = bool(want) and sd != want
        if not aligned:
            from engine.orthogonal.constants import (
                BIAS_CLEAR_DOWN,
                BIAS_CLEAR_UP,
                BIAS_STRONG_DOWN,
                BIAS_STRONG_UP,
                BIAS_WEAK_DOWN,
                BIAS_WEAK_UP,
            )
            aligned = (
                (sd == "LONG" and bias in {BIAS_WEAK_UP, BIAS_CLEAR_UP, BIAS_STRONG_UP})
                or (sd == "SHORT" and bias in {BIAS_WEAK_DOWN, BIAS_CLEAR_DOWN, BIAS_STRONG_DOWN})
            )
        if aligned:
            mn = min(mn, open_min_omega())
    mx = open_max_omega()
    if major_trend:
        # MAJOR_TREND 不再用尖峰 Ω 否决，但仍要挡住过弱探测。
        probe_mn = _env_float("V5_FAST_PROBE_MIN_OMEGA", 0.0)
        if probe_mn <= 0:
            probe_mn = _env_float("V5_TREND_MIN_OMEGA", 1.5)
        if om < probe_mn:
            return False, f"TrendOmegaTooLow({om:.2f}<{probe_mn:.2f})"
        return True, "OK"
    if om < mn:
        return False, f"TrendOmegaTooLow({om:.2f}<{mn:.2f})"
    if mx > 0 and om > mx:
        return False, f"OmegaSpike({om:.2f}>{mx:.2f})"
    return True, "OK"


def trend_probe_size_mult(omega: float) -> float:
    """Ω only controls how large the FAST_PROBE is under MAJOR_TREND."""
    om = coerce_omega(omega)
    extreme = _env_float("V5_MAJOR_TREND_EXTREME_OMEGA", 50.0)
    if math.isfinite(om) and extreme > 0 and om >= extreme:
        return 0.50
    mx = open_max_omega()
    if math.isfinite(om) and mx > 0 and om > mx:
        return 0.70
    return 1.0


def evaluate_trend_open_quality(
    omega: float,
    *,
    symbol: str,
    side: str = "",
    btc_bias: str = "",
    symbol_bias: str = "",
    pending_omega: float | None = None,
    major_trend: bool = False,
    resume_with_trend: bool = False,
) -> tuple[bool, str]:
    """TREND 专用开仓质量：omega 门槛 + 稳定性 + 逆势/FLAT + 止损冷却。"""
    ok, reason = check_trend_omega_gate(omega, major_trend=major_trend, side=side)
    if not ok:
        return False, reason
    ok_ot, ot_reason = check_oscillating_trend_counter_open(side)
    if not ok_ot:
        return False, ot_reason
    if pending_omega is not None:
        ok_s, s_reason = check_omega_stability(pending_omega, omega)
        if not ok_s:
            return False, s_reason
    # Authorized TREND already chose the side. Do not treat a flat 3m EMA
    # print as "no symbol trend" after the portfolio world is TREND.
    if _norm_bias(symbol_bias) not in {"LONG", "SHORT"} and _norm_side(side) in {"LONG", "SHORT"}:
        symbol_bias = side
    ok_r, r_reason = check_regime_gate(
        omega,
        tier="A",
        side=side,
        btc_bias=btc_bias,
        symbol_bias=symbol_bias,
        engine_source="TREND",
    )
    if not ok_r:
        return False, r_reason
    ok_c, c_reason = check_cn_session_breadth_gate(
        omega,
        side=side,
        tier="A",
        btc_bias=btc_bias,
        symbol_bias=symbol_bias,
        engine_source="TREND",
    )
    if not ok_c:
        return False, c_reason
    ok_d, d_reason = check_mr_session_drift_gate(side=side, engine_source="TREND")
    if not ok_d:
        return False, d_reason
    ok_s, s_reason = check_btc_shock_open_gate(side=side)
    if not ok_s:
        return False, s_reason
    ok_v, v_reason = check_btc_reversal_open_gate(side=side, resume_with_trend=resume_with_trend)
    if not ok_v:
        return False, v_reason
    ok_p, p_reason = check_book_spine_open_gate(side=side)
    if not ok_p:
        return False, p_reason
    ok_h, h_reason = check_engine_handover_open_gate(side=side, engine_source="TREND")
    if not ok_h:
        return False, h_reason
    blocked, cool_reason = check_sl_cooldown(symbol, side=side)
    if blocked:
        return False, cool_reason
    return True, "OK"
