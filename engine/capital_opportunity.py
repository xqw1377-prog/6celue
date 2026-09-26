"""SPES v6 Capital Layer: Market Opportunity Score → dynamic leverage.

MR topology: Reserve/Active from env (default 50/50), 7 slots.
TREND topology: full wallet, same-direction slots (default 4). No 50% reserve.

Does not place orders. Live agent consumes OpportunityDecision.
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


def _env_truthy(name: str, default: str = "0") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return int(default)


def _safe(v: float, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(x) or math.isinf(x):
        return default
    return x


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def shadow_enabled() -> bool:
    return _env_truthy("V5_CAPITAL_LAYER_SHADOW", "0")


def enforce_enabled() -> bool:
    return _env_truthy("V5_CAPITAL_LAYER_ENFORCE", "0")


def reserve_pct() -> float:
    return _clamp(_env_float("V5_CAPITAL_RESERVE_PCT", 0.50), 0.0, 1.0)


def active_pct() -> float:
    return _clamp(_env_float("V5_CAPITAL_ACTIVE_PCT", 0.50), 0.0, 1.0)


_STRONG_REGIMES = frozenset(
    {
        "STRONG_UP",
        "STRONG_DOWN",
        "STRONG_UPTREND",
        "STRONG_DOWNTREND",
    }
)
_CLEAR_REGIMES = frozenset(
    {
        "TREND_UP",
        "TREND_DOWN",
        "MAJOR_TREND_UP",
        "MAJOR_TREND_DOWN",
        "CLEAR_UP",
        "CLEAR_DOWN",
    }
)
_WEAK_BIASES = frozenset({"WEAK_UP", "WEAK_DOWN"})
_CLEAR_BIASES = frozenset({"CLEAR_UP", "CLEAR_DOWN"})
_STRONG_BIASES = frozenset({"STRONG_UP", "STRONG_DOWN"})


def trend_grade(*, regime: str = "", directional_bias: str = "") -> str:
    """WEAK / CLEAR / STRONG / empty. Drives TREND leverage and capital."""
    b = str(directional_bias or "").upper().strip()
    r = str(regime or "").upper().strip()
    if b in _STRONG_BIASES or r in _STRONG_REGIMES:
        return "STRONG"
    if b in _CLEAR_BIASES or r in _CLEAR_REGIMES:
        return "CLEAR"
    if b in _WEAK_BIASES:
        return "WEAK"
    return ""


def grade_target_leverage(grade: str) -> int:
    """偏趋势 12x → 趋势 18x → 强趋势 28x. 0 = no grade override."""
    g = str(grade or "").upper().strip()
    if g == "WEAK":
        return max(1, _env_int("V5_CAPITAL_LEV_DEFENSE", 12))
    if g == "CLEAR":
        return max(1, _env_int("V5_CAPITAL_LEV_NORMAL", 18))
    if g == "STRONG":
        return max(1, _env_int("V5_CAPITAL_LEV_ATTACK", 28))
    return 0


def active_pct_for_context(*, engine_source: str = "", regime: str = "") -> float:
    """Ops contract: MR/RANGE uses Active pool (default 50%); strong trend uses 100%.

    TREND topology always spends the full wallet (same-direction slots).
    """
    src = str(engine_source or "").upper().strip()
    reg = str(regime or "").upper().strip()
    if src == "TREND":
        return 1.0
    if reg in _STRONG_REGIMES:
        return _clamp(_env_float("V5_CAPITAL_STRONG_ACTIVE_PCT", 1.0), 0.0, 1.0)
    return active_pct()


def capital_max_positions() -> int:
    v = _env_int("V5_CAPITAL_MAX_POSITIONS", 7)
    return v if v > 0 else 7


def trend_slot_count() -> int:
    """TREND is one-way. Same-direction cap is the real open count, not 7."""
    v = _env_int("V5_MAX_SAME_DIRECTION", 4)
    return v if v > 0 else 4


def slot_count(*, engine_source: str = "") -> int:
    if str(engine_source or "").upper().strip() == "TREND":
        return trend_slot_count()
    return capital_max_positions()


def active_pct_for_engine(engine_source: str = "", regime: str = "") -> float:
    return active_pct_for_context(engine_source=engine_source, regime=regime)


def fair_slot_margin_pct(*, engine_source: str = "", regime: str = "") -> float:
    """One slot as a fraction of wallet: Active pool ÷ slot count.

    TREND: 100% / same-direction (default 4) → 25% wallet per slot.
    MR: Active env / 7.
    """
    n = float(slot_count(engine_source=engine_source))
    return active_pct_for_context(engine_source=engine_source, regime=regime) / n if n > 0 else 0.0


def max_margin_pct_wallet() -> float:
    """Optional wallet-fraction ceiling on a single slot.

    Default 0: no extra ceiling — slot size is Active÷N.
    Set ``V5_CAPITAL_MAX_MARGIN_PCT`` only to force a hard cap (e.g. 0.07).
    """
    return _clamp(_env_float("V5_CAPITAL_MAX_MARGIN_PCT", 0.0), 0.0, 0.50)


def slot_margin_min_usd() -> float:
    """Optional absolute floor. Default 0: slot size tracks Active÷N (wallet share).

    Set ``V5_CAPITAL_SLOT_MARGIN_MIN`` only for an emergency USD floor.
    A frozen 200U band was calibrated to a 5000U wallet and must not apply
    after the wallet moves.
    """
    return max(0.0, _env_float("V5_CAPITAL_SLOT_MARGIN_MIN", 0.0))


def slot_margin_max_usd() -> float:
    """Optional absolute ceiling. Default 0: the topology 7% cap is the limit.

    Set ``V5_CAPITAL_SLOT_MARGIN_MAX`` only for an emergency USD cap.
    """
    hi = max(0.0, _env_float("V5_CAPITAL_SLOT_MARGIN_MAX", 0.0))
    lo = slot_margin_min_usd()
    if hi > 0.0 and lo > 0.0 and hi < lo:
        return lo
    return hi


BAND_DEFENSE = "DEFENSE"
BAND_NORMAL = "NORMAL"
BAND_ATTACK = "ATTACK"
BAND_EXTREME = "EXTREME"


@dataclass(frozen=True)
class OpportunityDecision:
    score: float
    band: str
    target_leverage: int
    margin_pct_wallet: float
    reserve_pct: float
    active_pct: float
    max_positions: int
    components: dict[str, float] = field(default_factory=dict)
    reason: str = ""
    regime: str = ""
    engine_source: str = ""
    btc_bias: str = ""
    breadth_up_ratio: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# Global STRONG_* streak for stability component (process-local).
_STRONG_STREAK: int = 0
_LAST_REGIME: str = ""


def _update_stability_streak(regime: str) -> float:
    """Return 0..1 stability from consecutive STRONG_* observations.

    Non-STRONG updates must NOT wipe the streak: many agents share this
    process-global counter, and a single RANGE symbol would otherwise erase
    market continuity built by STRONG_* names.
    """
    global _STRONG_STREAK, _LAST_REGIME
    reg = str(regime or "").upper().strip()
    strong = {"STRONG_UP", "STRONG_DOWN", "STRONG_UPTREND", "STRONG_DOWNTREND"}
    if reg in strong:
        same_family = (
            reg == _LAST_REGIME
            or (
                _LAST_REGIME in strong
                and reg.replace("TREND", "")[:9] == _LAST_REGIME.replace("TREND", "")[:9]
            )
        )
        if same_family:
            _STRONG_STREAK = min(48, int(_STRONG_STREAK) + 1)
        else:
            _STRONG_STREAK = 1
        _LAST_REGIME = reg
    # else: leave streak unchanged (market-level continuity)
    return _clamp(float(_STRONG_STREAK) / 8.0, 0.0, 1.0)


def _btc_strength_component(*, btc_bias: str, btc_state: Any = None) -> float:
    bias = str(btc_bias or "").upper().strip()
    directed = 0.0
    if bias in {"LONG", "BULLISH", "BUY", "UP"}:
        directed = 0.55
        bias_n = "LONG"
    elif bias in {"SHORT", "BEARISH", "SELL", "DOWN"}:
        directed = 0.55
        bias_n = "SHORT"
    else:
        bias_n = "FLAT"

    struct = 0.0
    if btc_state is not None:
        e50 = _safe(getattr(btc_state, "ema_50", 0.0))
        e200 = _safe(getattr(btc_state, "ema_200", 0.0))
        px = _safe(getattr(btc_state, "price", 0.0))
        if e50 > 0 and e200 > 0 and px > 0:
            sep = abs(e50 - e200) / px
            struct = _clamp(sep / 0.02, 0.0, 1.0)  # ~2% EMA sep → full
            if bias_n == "LONG" and e50 < e200:
                struct *= 0.35
            if bias_n == "SHORT" and e50 > e200:
                struct *= 0.35
        om = _safe(getattr(btc_state, "omega", 0.0))
        if om > 0:
            struct = max(struct, _clamp(om / 4.0, 0.0, 1.0) * 0.5)
    return _clamp(0.5 * directed + 0.5 * struct if directed > 0 else struct * 0.4, 0.0, 1.0)


def _breadth_component(*, up_ratio: float, side: str = "") -> float:
    """Aligned breadth: longs use up_ratio; shorts use 1-up; else concentration."""
    u = _clamp(_safe(up_ratio), 0.0, 1.0)
    s = str(side or "").upper().strip()
    if s in {"LONG", "BUY"}:
        aligned = u
    elif s in {"SHORT", "SELL"}:
        aligned = 1.0 - u
    else:
        aligned = max(u, 1.0 - u)
    # 0.55 → ~0, 0.80 → 1
    return _clamp((aligned - 0.55) / 0.25, 0.0, 1.0)


def _vol_expansion_component(vol_ratio: float) -> float:
    v = _safe(vol_ratio, 1.0)
    # 0.9 → 0, 1.6 → 1
    return _clamp((v - 0.9) / 0.7, 0.0, 1.0)


def _band_and_leverage(score: float) -> tuple[str, int]:
    s = _clamp(_safe(score), 0.0, 100.0)
    if s < 30.0:
        lev = _env_int("V5_CAPITAL_LEV_DEFENSE", 12)
    elif s < 60.0:
        lev = _env_int("V5_CAPITAL_LEV_NORMAL", 18)
    elif s < 80.0:
        lev = _env_int("V5_CAPITAL_LEV_ATTACK", 28)
    else:
        lev = _env_int("V5_CAPITAL_LEV_EXTREME", 45)
    cap = _env_int("V5_CAPITAL_LEV_MAX", 0)
    if cap and cap > 0:
        lev = min(int(lev), int(cap))
    if s < 30.0:
        return BAND_DEFENSE, lev
    if s < 60.0:
        return BAND_NORMAL, lev
    if s < 80.0:
        return BAND_ATTACK, lev
    return BAND_EXTREME, lev


def p0_trend_leverage_cap() -> int:
    """TREND exchange-leverage ceiling. 0 disables.

    Must not sit below V5_OPEN_MIN_LEVERAGE: that pair (historically 5 vs 10)
    skips every TREND open. Floor the cap to the open-min gate; never bump a
    single order after sizing.
    """
    if not _env_truthy("V5_P0_DIRECTIONAL_GUARD", "1"):
        return 0
    cap = max(0, _env_int("V5_P0_TREND_LEV_CAP", 5))
    if cap <= 0:
        return 0
    mn = max(0, _env_int("V5_OPEN_MIN_LEVERAGE", 10))
    if mn > 0 and cap < mn:
        return int(mn)
    return int(cap)


def compute_opportunity(
    *,
    regime: str = "",
    engine_source: str = "",
    side: str = "",
    btc_bias: str = "",
    breadth_up_ratio: float = 0.0,
    vol_ratio: float = 1.0,
    btc_state: Any = None,
    update_streak: bool = True,
    directional_bias: str = "",
) -> OpportunityDecision:
    reg = str(regime or "").upper().strip()
    src = str(engine_source or "").upper().strip()
    bias = str(directional_bias or "").upper().strip()
    reasons: list[str] = []
    grade = trend_grade(regime=reg, directional_bias=bias)

    btc_c = _btc_strength_component(btc_bias=btc_bias, btc_state=btc_state)
    br_c = _breadth_component(up_ratio=breadth_up_ratio, side=side)
    if update_streak:
        st_c = _update_stability_streak(reg)
    else:
        st_c = _clamp(float(_STRONG_STREAK) / 8.0, 0.0, 1.0)
    vol_c = _vol_expansion_component(vol_ratio)

    raw = 100.0 * (0.30 * btc_c + 0.30 * br_c + 0.20 * st_c + 0.20 * vol_c)
    score = raw
    reasons.append(f"raw={raw:.1f}")

    # Regime / world gates — Capital Layer must not arm extreme efficiency off-trend.
    if reg in {"RANGE", ""}:
        score = min(score, 29.0)
        reasons.append("cap_range")
    elif reg in {"TRANSITION"}:
        score = min(score, 35.0)
        reasons.append("cap_transition")
    elif reg not in {"STRONG_UP", "STRONG_DOWN", "STRONG_UPTREND", "STRONG_DOWNTREND"}:
        score = min(score, 40.0)
        reasons.append("cap_unknown_regime")

    # MR / non-trend world: never ATTACK/EXTREME
    if src != "TREND" and reg not in {"STRONG_UP", "STRONG_DOWN", "STRONG_UPTREND", "STRONG_DOWNTREND"}:
        score = min(score, 40.0)
        reasons.append("cap_non_trend_world")
    elif src != "TREND":
        # MR somehow in strong (should be rare under Router): soft cap
        score = min(score, 55.0)
        reasons.append("cap_mr_in_strong")

    # Weak/clear TREND stay off ATTACK unless the env explicitly arms it.
    # STRONG grade is allowed to mint attack leverage — that is the return ceiling.
    if (
        src == "TREND"
        and grade != "STRONG"
        and not _env_truthy("V5_TREND_ATTACK_LEV_ENABLE", "0")
        and score >= 60.0
    ):
        score = min(score, 59.0)
        reasons.append("p0_strong_no_attack_leverage")

    band, lev = _band_and_leverage(score)
    glev = grade_target_leverage(grade)
    if src == "TREND" and glev > 0:
        if int(glev) != int(lev):
            reasons.append(f"trend_grade={grade}:{glev}x")
        lev = int(glev)
        if grade == "WEAK":
            band = BAND_DEFENSE
        elif grade == "CLEAR":
            band = BAND_NORMAL
        else:
            band = BAND_ATTACK
    if src == "TREND":
        tcap = p0_trend_leverage_cap()
        if tcap > 0 and int(lev) > int(tcap):
            lev = int(tcap)
            reasons.append(f"p0_trend_lev_cap={tcap}")
    hard_cap = max(1, _env_int("V5_LEVERAGE_MAX", 50))
    lev = max(1, min(int(lev), int(hard_cap)))
    slots = slot_count(engine_source=src)
    used_active = active_pct_for_context(engine_source=src, regime=reg)
    if grade == "STRONG":
        used_active = 1.0
    fair_pct = used_active / float(slots) if slots > 0 else 0.0
    # 强趋势：单笔开仓金额可用 100% 钱包保证金（可用余额仍限制实开）。
    if grade == "STRONG" and src == "TREND":
        fair_pct = 1.0
        reasons.append("strong_trend_full_wallet")
    ceil_pct = max_margin_pct_wallet()
    if ceil_pct > 0.0:
        fair_pct = min(fair_pct, ceil_pct)

    return OpportunityDecision(
        score=round(score, 2),
        band=band,
        target_leverage=int(lev),
        margin_pct_wallet=fair_pct,
        reserve_pct=0.0 if src == "TREND" else reserve_pct(),
        active_pct=used_active,
        max_positions=slots,
        components={
            "btc": round(btc_c, 4),
            "breadth": round(br_c, 4),
            "stability": round(st_c, 4),
            "vol": round(vol_c, 4),
        },
        reason=";".join(reasons),
        regime=reg,
        engine_source=src,
        btc_bias=str(btc_bias or ""),
        breadth_up_ratio=round(_safe(breadth_up_ratio), 4),
    )


def margin_budget_usd(
    wallet_usd: float,
    *,
    decision: OpportunityDecision | None = None,
    available_usd: float | None = None,
    margin_used_usd: float | None = None,
) -> float:
    """Single-slot margin: min(Active÷N, optional ceiling, Active remaining, avail×0.98).

    Fair share tracks the live wallet and Active pool. With Active=100% and
    N=7 that is wallet/7. Optional ``V5_CAPITAL_MAX_MARGIN_PCT`` / slot
    MIN/MAX are absolute clamps (default off). Last slots may fall below
    fair share when Active leftover is thinner.
    """
    w = max(0.0, _safe(wallet_usd))
    active = float(decision.active_pct) if decision is not None else active_pct()
    slots = max(
        1,
        int(decision.max_positions) if decision is not None else capital_max_positions(),
    )
    fair = (w * active / float(slots)) if (w > 0 and active > 0) else 0.0
    if decision is not None:
        mp = _clamp(_safe(getattr(decision, "margin_pct_wallet", 0.0)), 0.0, 1.0)
        if mp > 0.0 and w > 0:
            fair = w * mp
    ceil_pct = max_margin_pct_wallet()
    if ceil_pct > 0.0 and w > 0:
        fair = min(fair, w * ceil_pct)
    cap = fair
    hi = slot_margin_max_usd()
    if hi > 0.0:
        cap = min(cap, hi)
    remain_active: float | None = None
    if w > 0 and active > 0:
        used = max(0.0, _safe(margin_used_usd, 0.0))
        remain_active = max(0.0, w * active - used)
        cap = min(cap, remain_active)
    avail_cap: float | None = None
    if available_usd is not None:
        avail = max(0.0, _safe(available_usd))
        # leave a tiny buffer so exchange free-margin checks pass
        avail_cap = avail * 0.98
        cap = min(cap, avail_cap)
    lo = slot_margin_min_usd()
    if lo > 0.0 and cap + 1e-12 < lo:
        room = float("inf")
        if remain_active is not None:
            room = min(room, remain_active)
        if avail_cap is not None:
            room = min(room, avail_cap)
        if room >= lo:
            cap = lo
    return max(0.0, cap)


def apply_slot_quality_scale(
    notional: float,
    leverage: int,
    scale: float,
    *,
    wallet_usd: float,
    decision: OpportunityDecision | None = None,
    available_usd: float | None = None,
    margin_used_usd: float | None = None,
) -> float:
    """Apply symbol-quality shrink, then clamp margin to the current wallet budget."""
    lev = max(1, int(leverage or 1))
    sc = _clamp(_safe(scale, 1.0), 0.05, 2.0)
    budget = margin_budget_usd(
        wallet_usd,
        decision=decision,
        available_usd=available_usd,
        margin_used_usd=margin_used_usd,
    )
    if budget <= 0.0:
        return 0.0
    margin = max(0.0, _safe(notional)) / float(lev) * sc
    lo = slot_margin_min_usd()
    if lo > 0.0 and budget + 1e-12 >= lo:
        margin = max(margin, lo)
    margin = min(margin, budget)
    return margin * float(lev)


def notional_from_margin_leverage(
    wallet_usd: float,
    leverage: int,
    *,
    decision: OpportunityDecision | None = None,
    available_usd: float | None = None,
    margin_used_usd: float | None = None,
) -> float:
    margin = margin_budget_usd(
        wallet_usd,
        decision=decision,
        available_usd=available_usd,
        margin_used_usd=margin_used_usd,
    )
    lev = max(1, int(leverage or 1))
    return margin * float(lev)


def safe_leverage_for_stop(*, entry: float, stop_distance: float, target: int, margin_loss_frac: float = 0.6) -> int:
    """Cap leverage so stop distance ≈ margin_loss_frac of margin (price move)."""
    ep = _safe(entry)
    sd = _safe(stop_distance)
    tgt = max(1, int(target or 1))
    if ep <= 0 or sd <= 0:
        return tgt
    stop_pct = sd / ep
    if stop_pct <= 0:
        return tgt
    frac = _clamp(_safe(margin_loss_frac, 0.6), 0.1, 0.9)
    safe = int(frac / stop_pct)
    return max(1, min(tgt, max(1, safe)))


def append_shadow(
    state_dir: Path | str,
    decision: OpportunityDecision,
    *,
    extra: dict[str, Any] | None = None,
    force: bool = False,
) -> None:
    if not force and not shadow_enabled():
        return
    path = Path(state_dir) / "capital_opportunity_shadow.jsonl"
    row: dict[str, Any] = {
        "ts": time.time(),
        "enforce": bool(enforce_enabled()),
        **decision.to_dict(),
    }
    if extra:
        row.update(extra)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        pass


def use_margin_topology_sizing(*, engine_source: str, band: str) -> bool:
    """Use Active-50% / 7-slot margin topology for every capital-enforce open.

    RANGE/MR used to size by live risk% (≈1% of wallet as stop-loss dollars),
    which under-filled the fair share ``wallet × active / max_positions``.
    Stop-risk is still bounded by ``safe_leverage_for_stop``
    (≈60% of margin on the stop print).
    """
    _ = engine_source, band
    return True
