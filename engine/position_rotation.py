"""
满仓优胜劣汰：持仓动态评分 + 为新信号腾挪仓位。

评分越高越值得保留；满仓时新信号需显著优于最弱持仓，或最弱持仓已触发
提前止盈 / 提前止损 / 停滞标签，才会平仓让位。
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Optional, Sequence

logger = logging.getLogger(__name__)


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except Exception:
        return float(default)


def _env_truthy(name: str, default: str = "1") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def rotation_enabled() -> bool:
    # 默认关闭：WEAK/EARLY_SL 腾坑是 7 天主亏损源
    return _env_truthy("V5_ROTATION_ENABLE", "0")


@dataclass
class PositionMetrics:
    symbol: str
    side: str
    roi_pct: float = 0.0
    best_roi_pct: float = 0.0
    hold_hours: float = 0.0
    hold_bars: int = 0
    omega_now: float = 0.0
    omega_entry: float = 0.0
    tier: str = "B"
    margin: float = 0.0
    upnl: float = 0.0
    leverage: float = 0.0


@dataclass
class PositionScore:
    symbol: str
    side: str
    score: float
    roi_pct: float
    best_roi_pct: float
    hold_hours: float
    action: str  # KEEP | EARLY_TP | EARLY_SL | STAGNANT | WEAK
    reasons: list[str] = field(default_factory=list)
    omega_now: float = 0.0
    tier: str = "B"


@dataclass
class RotationDecision:
    should_rotate: bool
    victim_symbol: str = ""
    victim_side: str = ""
    victim_score: float = 0.0
    victim_action: str = ""
    new_signal_score: float = 0.0
    reason: str = ""
    scores: list[PositionScore] = field(default_factory=list)


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def _tier_bonus(tier: str) -> float:
    t = str(tier or "B").upper()
    if t.startswith("S"):
        return 8.0
    if t.startswith("A"):
        return 4.0
    return 0.0


def score_position(m: PositionMetrics) -> PositionScore:
    """
    动态评分（约 0~100，基准 50）。

    组成：
    - ROI（±25）
    - 峰值回吐（提前止盈压力，最多 -20）
    - 亏损失血（提前止损压力，最多 -25）
    - 停滞（最多 -18）
    - Omega 衰减 / 健康度（-15~+10）
    - 入场档位加成（B0 / A+4 / S+8）
    """
    reasons: list[str] = []
    score = 50.0

    roi = float(m.roi_pct or 0.0)
    best = max(float(m.best_roi_pct or 0.0), roi if roi > 0 else 0.0)
    dd_peak = max(0.0, best - roi)
    hold_h = max(0.0, float(m.hold_hours or 0.0))
    omega = float(m.omega_now or 0.0)
    omega_entry = float(m.omega_entry or 0.0)

    roi_comp = _clamp(roi / 40.0 * 25.0, -25.0, 25.0)
    score += roi_comp
    reasons.append(f"roi={roi:.1f}%({roi_comp:+.1f})")

    early_tp_best = _env_float("V5_ROTATION_EARLY_TP_BEST_ROI", 15.0)
    early_tp_dd = _env_float("V5_ROTATION_EARLY_TP_DD", 10.0)
    early_tp_hard = _env_float("V5_ROTATION_EARLY_TP_ROI", 28.0)
    early_sl_roi = _env_float("V5_ROTATION_EARLY_SL_ROI", -12.0)
    stagnant_h = _env_float("V5_ROTATION_STAGNANT_HOURS", 6.0)
    stagnant_roi = _env_float("V5_ROTATION_STAGNANT_ROI", 5.0)

    # 峰值回吐 → 提前止盈候选
    if best >= early_tp_best and dd_peak >= early_tp_dd:
        giveback = _clamp(dd_peak / max(early_tp_dd, 1.0) * 12.0, 0.0, 20.0)
        score -= giveback
        reasons.append(f"peak_dd={dd_peak:.1f}pp(-{giveback:.1f})")
    elif roi >= early_tp_hard:
        score -= 12.0
        reasons.append(f"hard_tp_roi>={early_tp_hard:.0f}(-12)")

    # 亏损失血 → 提前止损候选
    if roi <= early_sl_roi:
        bleed = _clamp(abs(roi) / abs(early_sl_roi) * 18.0, 12.0, 25.0)
        score -= bleed
        reasons.append(f"bleed={roi:.1f}%(-{bleed:.1f})")
    elif roi <= -8.0 and hold_h >= 3.0:
        score -= 14.0
        reasons.append("slow_bleed(-14)")

    # 长时间几乎不赚钱
    if hold_h >= stagnant_h and roi < stagnant_roi and best < max(stagnant_roi * 2.0, 10.0):
        stag = _clamp((hold_h - stagnant_h + 1.0) * 3.0, 8.0, 18.0)
        score -= stag
        reasons.append(f"stagnant={hold_h:.1f}h(-{stag:.1f})")

    # Omega 健康度
    if omega >= 1.5:
        score += 10.0
        reasons.append("omega_strong(+10)")
    elif omega >= 0.8:
        score += 4.0
        reasons.append("omega_ok(+4)")
    elif omega < 0.35:
        score -= 15.0
        reasons.append("omega_dead(-15)")
    elif omega_entry > 1.0 and omega < omega_entry * 0.35:
        score -= 10.0
        reasons.append("omega_decay(-10)")

    tb = _tier_bonus(m.tier)
    if tb:
        score += tb
        reasons.append(f"tier={m.tier}(+{tb:.0f})")

    score = _clamp(score, 0.0, 100.0)

    action = "KEEP"
    if roi <= early_sl_roi or (roi <= -8.0 and hold_h >= 3.0 and score < 40.0):
        action = "EARLY_SL"
    elif (best >= early_tp_best and dd_peak >= early_tp_dd) or roi >= early_tp_hard:
        action = "EARLY_TP"
    elif hold_h >= stagnant_h and roi < stagnant_roi and best < max(stagnant_roi * 2.0, 10.0):
        action = "STAGNANT"
    elif score < 35.0:
        action = "WEAK"

    return PositionScore(
        symbol=str(m.symbol).upper(),
        side=str(m.side or "").upper(),
        score=float(score),
        roi_pct=float(roi),
        best_roi_pct=float(best),
        hold_hours=float(hold_h),
        action=action,
        reasons=reasons,
        omega_now=float(omega),
        tier=str(m.tier or "B").upper(),
    )


def score_new_signal(*, omega: float, tier: str, side: str = "") -> float:
    """新开仓信号评分（与持仓分同一量纲，便于比较）。"""
    score = 52.0
    om = float(omega or 0.0)
    score += _clamp(om / 4.0 * 22.0, 0.0, 24.0)
    score += _tier_bonus(tier)
    if om >= 3.0:
        score += 4.0
    elif om < 0.8:
        score -= 8.0
    return _clamp(score, 0.0, 100.0)


def _pick_victim(
    scores: Sequence[PositionScore],
    *,
    prefer_side: str = "",
) -> Optional[PositionScore]:
    if not scores:
        return None
    side = str(prefer_side or "").upper()
    pool = [s for s in scores if (not side) or s.side == side]
    if not pool:
        pool = list(scores)
    return min(pool, key=lambda s: (s.score, s.roi_pct, -s.hold_hours))


def decide_rotation(
    open_metrics: Sequence[PositionMetrics],
    *,
    new_omega: float,
    new_tier: str,
    new_side: str,
    max_total: int = 6,
    same_dir_cap: int = 4,
    force_same_dir: bool = False,
) -> RotationDecision:
    """
    满仓 / 同向触顶时，是否淘汰最弱持仓给新信号。
    """
    scores = [score_position(m) for m in open_metrics]
    scores_sorted = sorted(scores, key=lambda s: s.score)
    new_score = score_new_signal(omega=new_omega, tier=new_tier, side=new_side)
    min_omega = _env_float("V5_ROTATION_MIN_NEW_OMEGA", 1.25)
    edge = _env_float("V5_ROTATION_EDGE", 15.0)
    keep_edge = _env_float("V5_ROTATION_KEEP_EDGE", 22.0)

    if not _env_truthy("V5_ROTATION_ENABLE", "1"):
        return RotationDecision(False, reason="RotationDisabled", new_signal_score=new_score, scores=scores_sorted)

    if float(new_omega or 0.0) < min_omega:
        return RotationDecision(
            False,
            reason=f"NewSignalOmegaTooLow({new_omega:.2f}<{min_omega:.2f})",
            new_signal_score=new_score,
            scores=scores_sorted,
        )

    prefer_side = str(new_side or "").upper() if force_same_dir else ""
    victim = _pick_victim(scores_sorted, prefer_side=prefer_side)
    if victim is None:
        return RotationDecision(False, reason="NoVictim", new_signal_score=new_score, scores=scores_sorted)

    # 默认只汰 EARLY_SL / STAGNANT；禁止 KEEP / EARLY_TP / WEAK（WEAK 是 24h 主磨损源）
    allow_keep = _env_truthy("V5_ROTATION_ALLOW_KEEP", "0")
    allow_early_tp = _env_truthy("V5_ROTATION_ALLOW_EARLY_TP", "0")
    allow_weak = _env_truthy("V5_ROTATION_ALLOW_WEAK", "0")
    if victim.action == "KEEP" and not allow_keep:
        return RotationDecision(
            False,
            victim_symbol=victim.symbol,
            victim_side=victim.side,
            victim_score=victim.score,
            victim_action=victim.action,
            new_signal_score=new_score,
            reason=f"KeepForbidden(score={victim.score:.1f},roi={victim.roi_pct:.1f}%)",
            scores=scores_sorted,
        )
    if victim.action == "EARLY_TP" and not allow_early_tp:
        return RotationDecision(
            False,
            victim_symbol=victim.symbol,
            victim_side=victim.side,
            victim_score=victim.score,
            victim_action=victim.action,
            new_signal_score=new_score,
            reason=f"EarlyTpForbidden(score={victim.score:.1f},roi={victim.roi_pct:.1f}%)",
            scores=scores_sorted,
        )
    if victim.action == "WEAK" and not allow_weak:
        return RotationDecision(
            False,
            victim_symbol=victim.symbol,
            victim_side=victim.side,
            victim_score=victim.score,
            victim_action=victim.action,
            new_signal_score=new_score,
            reason=f"WeakForbidden(score={victim.score:.1f},roi={victim.roi_pct:.1f}%)",
            scores=scores_sorted,
        )

    # 最低持仓保护（含 EARLY_SL）：XMR 曾 6 分钟就被 -12% 清掉
    min_hold_min = max(0.0, _env_float("V5_ROTATION_MIN_HOLD_MIN", 90.0))
    catastrophic = _env_float("V5_ROTATION_CATASTROPHIC_ROI", -25.0)
    skip_min_hold = (
        victim.action == "EARLY_SL"
        and float(victim.roi_pct or 0.0) <= catastrophic
    )
    if (
        min_hold_min > 0
        and not skip_min_hold
        and float(victim.hold_hours or 0.0) * 60.0 < min_hold_min
    ):
        return RotationDecision(
            False,
            victim_symbol=victim.symbol,
            victim_side=victim.side,
            victim_score=victim.score,
            victim_action=victim.action,
            new_signal_score=new_score,
            reason=(
                f"MinHold({victim.hold_hours*60.0:.0f}m<{min_hold_min:.0f}m,"
                f"action={victim.action})"
            ),
            scores=scores_sorted,
        )

    # 保护强势盈利仓（即使允许 KEEP 时也生效）
    protect_score = _env_float("V5_ROTATION_PROTECT_SCORE", 58.0)
    protect_roi = _env_float("V5_ROTATION_PROTECT_ROI", 8.0)
    if (
        victim.action == "KEEP"
        and victim.score >= protect_score
        and victim.roi_pct >= protect_roi
    ):
        return RotationDecision(
            False,
            victim_symbol=victim.symbol,
            victim_side=victim.side,
            victim_score=victim.score,
            victim_action=victim.action,
            new_signal_score=new_score,
            reason=f"VictimProtected(score={victim.score:.1f},roi={victim.roi_pct:.1f}%)",
            scores=scores_sorted,
        )

    replaceable = {"EARLY_SL", "STAGNANT"}
    if allow_weak:
        replaceable.add("WEAK")
    if allow_early_tp:
        replaceable.add("EARLY_TP")
    if allow_keep:
        replaceable.add("KEEP")

    gap = new_score - victim.score
    need = float(keep_edge if victim.action == "KEEP" else edge)
    if victim.action in replaceable and gap >= max(0.0, min(edge * 0.5, 10.0)):
        ok = True
        why = f"TaggedReplace({victim.action},gap={gap:+.1f})"
    elif allow_keep and victim.action == "KEEP" and gap >= need:
        ok = True
        why = f"ScoreEdge(gap={gap:+.1f}>={need:.1f},action={victim.action})"
    else:
        return RotationDecision(
            False,
            victim_symbol=victim.symbol,
            victim_side=victim.side,
            victim_score=victim.score,
            victim_action=victim.action,
            new_signal_score=new_score,
            reason=(
                f"EdgeNotEnough(new={new_score:.1f},victim={victim.score:.1f},"
                f"gap={gap:+.1f},need={need:.1f},action={victim.action})"
            ),
            scores=scores_sorted,
        )

    return RotationDecision(
        should_rotate=ok,
        victim_symbol=victim.symbol,
        victim_side=victim.side,
        victim_score=victim.score,
        victim_action=victim.action,
        new_signal_score=new_score,
        reason=why,
        scores=scores_sorted,
    )


def collect_open_metrics(state_writer: Any, *, exclude_symbol: str = "") -> list[PositionMetrics]:
    """从 StateWriter / exchange_positions / agent 快照收集持仓指标。"""
    out: list[PositionMetrics] = []
    try:
        st = getattr(state_writer, "_state", None)
        if st is None:
            return out
        agents = getattr(st, "agents", {}) or {}
        exch = getattr(st, "exchange_positions", {}) or {}
        exclude = str(exclude_symbol or "").upper().strip()
        now = time.time()

        for sym, snap in agents.items():
            sym_u = str(sym or "").upper().strip()
            if not sym_u or sym_u == exclude:
                continue
            if not bool(getattr(snap, "position_open", False)):
                continue

            v5s = getattr(snap, "v5_state", None) or {}
            if not isinstance(v5s, dict):
                v5s = {}
            pos = v5s.get("position") or {}
            if not isinstance(pos, dict):
                pos = {}

            side_raw = str(
                getattr(snap, "position_side", "")
                or pos.get("side", "")
                or ""
            ).upper().strip()
            if side_raw in {"BUY", "LONG"}:
                side = "LONG"
            elif side_raw in {"SELL", "SHORT"}:
                side = "SHORT"
            else:
                side = side_raw
            entry = float(
                getattr(snap, "position_entry", 0.0)
                or pos.get("entry_price", 0.0)
                or 0.0
            )
            qty = float(getattr(snap, "position_qty", 0.0) or 0.0)
            lev = float(getattr(snap, "leverage", 0.0) or pos.get("leverage", 0.0) or 0.0)
            mark = float(getattr(snap, "price", 0.0) or getattr(snap, "last_price", 0.0) or 0.0)
            upnl = float(getattr(snap, "position_pnl", 0.0) or getattr(snap, "unrealized_pnl", 0.0) or 0.0)

            ep = exch.get(sym_u) or exch.get(sym)
            if ep is not None:
                try:
                    side = str(getattr(ep, "side", side) or side).upper()
                    entry = float(getattr(ep, "entry_price", entry) or entry)
                    qty = float(getattr(ep, "quantity", qty) or qty)
                    lev = float(getattr(ep, "leverage", lev) or lev)
                    mark = float(getattr(ep, "mark_price", mark) or mark)
                    upnl = float(getattr(ep, "unrealized_pnl", upnl) or upnl)
                except Exception:
                    pass

            if lev <= 0:
                lev = 30.0
            if entry <= 0 or not side:
                continue

            # 开仓保证金
            notional = abs(qty) * entry if qty > 0 else 0.0
            margin = notional / lev if notional > 0 else float(getattr(snap, "margin_used", 0.0) or 0.0)
            if margin <= 0 and mark > 0 and qty > 0:
                margin = abs(qty) * mark / lev

            if margin > 1e-9:
                roi_pct = (upnl / margin) * 100.0
            elif entry > 0 and mark > 0:
                if side == "LONG":
                    roi_pct = ((mark - entry) / entry) * lev * 100.0
                else:
                    roi_pct = ((entry - mark) / entry) * lev * 100.0
            else:
                roi_pct = 0.0

            best_raw = float(pos.get("best_gain_pct", 0.0) or 0.0)
            # best_gain_pct 有时是 0~1 比例，有时是百分数
            if 0 < best_raw <= 2.5:
                best_roi = best_raw * 100.0
            else:
                best_roi = best_raw
            if best_roi < roi_pct and roi_pct > 0:
                best_roi = roi_pct

            entry_time = float(pos.get("entry_time", 0.0) or 0.0)
            hold_hours = max(0.0, (now - entry_time) / 3600.0) if entry_time > 1e9 else 0.0
            hold_bars = int(pos.get("hold_bars", 0) or 0)
            if hold_hours <= 0 and hold_bars > 0:
                hold_hours = hold_bars * 3.0 / 60.0  # 3m bars

            inds = v5s.get("indicators") or {}
            omega_now = float(
                getattr(snap, "omega", 0.0)
                or (inds.get("omega") if isinstance(inds, dict) else 0.0)
                or 0.0
            )
            omega_entry = float(pos.get("omega_at_entry", 0.0) or getattr(snap, "entry_omega", 0.0) or 0.0)
            tier = str(
                getattr(snap, "signal_tier", "")
                or v5s.get("signal_tier", "")
                or "B"
            ).upper() or "B"

            out.append(
                PositionMetrics(
                    symbol=sym_u,
                    side=side,
                    roi_pct=float(roi_pct),
                    best_roi_pct=float(best_roi),
                    hold_hours=float(hold_hours),
                    hold_bars=int(hold_bars),
                    omega_now=float(omega_now or 0.0),
                    omega_entry=float(omega_entry or 0.0),
                    tier=tier[:2] if tier else "B",
                    margin=float(margin or 0.0),
                    upnl=float(upnl or 0.0),
                    leverage=float(lev or 0.0),
                )
            )
    except Exception as e:
        logger.warning("[Rotation] collect_open_metrics failed: %s", e)
    return out
