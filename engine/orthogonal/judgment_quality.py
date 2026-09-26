"""JUDGMENT QUALITY ENGINE V1 — JQ0 truth contract + JQ1 evidence matrix.

Accuracy is five independent questions, not one total rate:
direction, level, phase, timing, action.

JQ0 labels future path. It must never enter a live snapshot at time t.
JQ1 emits four evidence domains and vetoes. No composite score.

Historical 3m bars can only prove:
  每15秒重复审计同一份3分钟事实
not true 15-second intrabar timing.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

JQ_VERSION = "judgment-quality-jq0jq1-20260912"
INTRABAR_NOT_VALIDATED = "INTRABAR_TIMING_NOT_HISTORICALLY_VALIDATED"
LIVE_15S_ARRIVAL = "LIVE_15S_ARRIVAL"

FORWARD_UP = "FORWARD_UP"
FORWARD_DOWN = "FORWARD_DOWN"
FORWARD_RANGE = "FORWARD_RANGE"
FORWARD_MIXED = "FORWARD_MIXED"
FORWARD_INCOMPLETE = "FORWARD_INCOMPLETE"

HORIZON_30M = "30m"
HORIZON_2H = "2h"
HORIZON_8H = "8h"

HORIZONS: dict[str, dict[str, float]] = {
    HORIZON_30M: {"ms": 30 * 60 * 1000, "range_max": 0.0025, "trend_min": 0.004},
    HORIZON_2H: {"ms": 2 * 60 * 60 * 1000, "range_max": 0.004, "trend_min": 0.008},
    HORIZON_8H: {"ms": 8 * 60 * 60 * 1000, "range_max": 0.006, "trend_min": 0.012},
}

DOMAIN_PRESSURE = "PRESSURE"
DOMAIN_FLOW = "FLOW"
DOMAIN_STRUCTURE = "STRUCTURE"
DOMAIN_PHASE = "PHASE"

STATUS_NONE = "NONE"
STATUS_BIASED = "BIASED"
STATUS_ALIGNED = "ALIGNED"
STATUS_CONFLICT = "CONFLICT"
STATUS_STALE = "STALE"
STATUS_UNKNOWN = "UNKNOWN"

SIDE_UP = "UP"
SIDE_DOWN = "DOWN"
SIDE_NONE = "NONE"
SIDE_UNKNOWN = "UNKNOWN"

PHASE_RANGE = "RANGE"
PHASE_ACCUMULATING = "ACCUMULATING"
PHASE_FRESH = "FRESH"
PHASE_EXTENDED = "EXTENDED"
PHASE_PULLBACK = "PULLBACK"
PHASE_RELOAD = "RELOAD"
PHASE_EXHAUSTED = "EXHAUSTED"
PHASE_UNKNOWN = "UNKNOWN"

BAR_3M_MS = 3 * 60 * 1000
FLOW_CLEAR_SHARE = 0.70
FLOW_BIAS_SHARE = 0.55
CORE_SUPPORT_MIN = 2
MIXED_OPPOSITE_RATIO = 0.55


def _f(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x or x in (float("inf"), float("-inf")):
        return default
    return x


def _i(v: Any, default: int = 0) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return default


def _side(v: Any) -> str:
    s = str(v or SIDE_NONE).upper()
    if s in {SIDE_UP, SIDE_DOWN, SIDE_NONE, SIDE_UNKNOWN}:
        return s
    return SIDE_NONE


# ---------------------------------------------------------------------------
# JQ0 — forward path labels (offline evaluation only)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ForwardWindowLabel:
    horizon: str
    horizon_ms: int
    as_of_ms: int
    entry_price: float
    label: str
    first_side: str
    first_side_ambiguous: bool
    first_touch_ms: int | None
    max_up_pct: float
    max_down_pct: float
    end_return_pct: float
    mfe_pct: float
    mae_pct: float
    trend_duration_ms: int
    max_same_side_pct: float
    max_opposite_pct: float
    close_would_have_been: str
    window_complete: bool
    bars_used: int
    timing_validity: str
    grants_entry_permission: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _close_label(end_return: float, range_max: float, trend_min: float) -> str:
    if abs(end_return) < range_max:
        return FORWARD_RANGE
    if end_return >= trend_min:
        return FORWARD_UP
    if end_return <= -trend_min:
        return FORWARD_DOWN
    return FORWARD_RANGE


def _first_side_from_bar(bar: dict[str, Any], entry: float, trigger: float) -> tuple[str, bool]:
    up = max(0.0, (_f(bar.get("high")) - entry) / entry) if entry > 0 else 0.0
    down = max(0.0, (entry - _f(bar.get("low"))) / entry) if entry > 0 else 0.0
    hit_up = up >= trigger
    hit_down = down >= trigger
    if hit_up and hit_down:
        if up >= down:
            return SIDE_UP, True
        return SIDE_DOWN, True
    if hit_up:
        return SIDE_UP, False
    if hit_down:
        return SIDE_DOWN, False
    return SIDE_NONE, False


def label_forward_window(
    bars: Iterable[dict[str, Any]],
    *,
    as_of_ms: int,
    horizon: str,
    bar_ms: int = BAR_3M_MS,
    timing_validity: str = INTRABAR_NOT_VALIDATED,
) -> ForwardWindowLabel:
    spec = HORIZONS[horizon]
    horizon_ms = int(spec["ms"])
    range_max = float(spec["range_max"])
    trend_min = float(spec["trend_min"])
    as_of = int(as_of_ms)
    rows = sorted(bars, key=lambda b: _i(b.get("close_time_ms") or b.get("close_time") or 0))
    past = [b for b in rows if _i(b.get("close_time_ms") or b.get("close_time")) <= as_of]
    if not past:
        return ForwardWindowLabel(
            horizon=horizon,
            horizon_ms=horizon_ms,
            as_of_ms=as_of,
            entry_price=0.0,
            label=FORWARD_INCOMPLETE,
            first_side=SIDE_NONE,
            first_side_ambiguous=False,
            first_touch_ms=None,
            max_up_pct=0.0,
            max_down_pct=0.0,
            end_return_pct=0.0,
            mfe_pct=0.0,
            mae_pct=0.0,
            trend_duration_ms=0,
            max_same_side_pct=0.0,
            max_opposite_pct=0.0,
            close_would_have_been=FORWARD_INCOMPLETE,
            window_complete=False,
            bars_used=0,
            timing_validity=timing_validity,
        )
    entry = _f(past[-1].get("close"))
    end_ms = as_of + horizon_ms
    future = [b for b in rows if as_of < _i(b.get("close_time_ms") or b.get("close_time")) <= end_ms]
    max_up = 0.0
    max_down = 0.0
    first_side = SIDE_NONE
    first_ambiguous = False
    first_touch_ms: int | None = None
    last_same_ms = as_of
    trigger = trend_min * 0.5
    last_close = entry
    for bar in future:
        if entry <= 0:
            break
        up = max(0.0, (_f(bar.get("high")) - entry) / entry)
        down = max(0.0, (entry - _f(bar.get("low"))) / entry)
        if up > max_up:
            max_up = up
        if down > max_down:
            max_down = down
        last_close = _f(bar.get("close"), last_close)
        t = _i(bar.get("close_time_ms") or bar.get("close_time"))
        if first_side == SIDE_NONE:
            side, amb = _first_side_from_bar(bar, entry, trigger)
            if side in {SIDE_UP, SIDE_DOWN}:
                first_side = side
                first_ambiguous = amb
                first_touch_ms = t
                last_same_ms = t
        elif first_side == SIDE_UP and up >= max(trigger, max_up * 0.8):
            last_same_ms = t
        elif first_side == SIDE_DOWN and down >= max(trigger, max_down * 0.8):
            last_same_ms = t
    end_return = (last_close - entry) / entry if entry > 0 else 0.0
    if first_side == SIDE_UP:
        mfe, mae = max_up, max_down
    elif first_side == SIDE_DOWN:
        mfe, mae = max_down, max_up
    else:
        mfe, mae = max(max_up, max_down), min(max_up, max_down)
    last_future_ms = _i(future[-1].get("close_time_ms") or future[-1].get("close_time")) if future else as_of
    complete = bool(future) and last_future_ms >= end_ms - bar_ms
    close_lab = _close_label(end_return, range_max, trend_min)
    label = _path_label(
        first_side=first_side,
        max_up=max_up,
        max_down=max_down,
        range_max=range_max,
        trend_min=trend_min,
        complete=complete,
    )
    return ForwardWindowLabel(
        horizon=horizon,
        horizon_ms=horizon_ms,
        as_of_ms=as_of,
        entry_price=round(entry, 8),
        label=label,
        first_side=first_side,
        first_side_ambiguous=first_ambiguous,
        first_touch_ms=first_touch_ms,
        max_up_pct=round(max_up, 8),
        max_down_pct=round(max_down, 8),
        end_return_pct=round(end_return, 8),
        mfe_pct=round(mfe, 8),
        mae_pct=round(mae, 8),
        trend_duration_ms=max(0, last_same_ms - as_of) if first_side in {SIDE_UP, SIDE_DOWN} else 0,
        max_same_side_pct=round(mfe, 8),
        max_opposite_pct=round(mae, 8),
        close_would_have_been=close_lab,
        window_complete=complete,
        bars_used=len(future),
        timing_validity=timing_validity,
    )


def _path_label(
    *,
    first_side: str,
    max_up: float,
    max_down: float,
    range_max: float,
    trend_min: float,
    complete: bool,
) -> str:
    if max_up < range_max and max_down < range_max:
        return FORWARD_RANGE if complete else FORWARD_INCOMPLETE
    first_ext = max_up if first_side == SIDE_UP else max_down if first_side == SIDE_DOWN else max(max_up, max_down)
    opp = max_down if first_side == SIDE_UP else max_up if first_side == SIDE_DOWN else min(max_up, max_down)
    if first_side in {SIDE_UP, SIDE_DOWN} and first_ext >= trend_min:
        if opp >= max(trend_min, MIXED_OPPOSITE_RATIO * first_ext):
            return FORWARD_MIXED
        return FORWARD_UP if first_side == SIDE_UP else FORWARD_DOWN
    if max_up >= trend_min and max_down >= trend_min:
        return FORWARD_MIXED
    if max_up >= trend_min and max_up >= max_down:
        return FORWARD_UP
    if max_down >= trend_min and max_down >= max_up:
        return FORWARD_DOWN
    if not complete:
        return FORWARD_INCOMPLETE
    return FORWARD_RANGE


def label_forward_horizons(
    bars: Iterable[dict[str, Any]],
    *,
    as_of_ms: int,
    bar_ms: int = BAR_3M_MS,
    timing_validity: str = INTRABAR_NOT_VALIDATED,
) -> dict[str, ForwardWindowLabel]:
    return {
        name: label_forward_window(
            bars, as_of_ms=as_of_ms, horizon=name, bar_ms=bar_ms, timing_validity=timing_validity,
        )
        for name in HORIZONS
    }


# ---------------------------------------------------------------------------
# JQ1 — four evidence domains, no composite score
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DomainEvidence:
    domain: str
    side: str = SIDE_UNKNOWN
    status: str = STATUS_UNKNOWN
    supporting: tuple[str, ...] = ()
    contradicting: tuple[str, ...] = ()
    hard_veto: tuple[str, ...] = ()
    duration_ms: int = 0
    facts: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["supporting"] = list(self.supporting)
        d["contradicting"] = list(self.contradicting)
        d["hard_veto"] = list(self.hard_veto)
        assert "score" not in d
        return d


@dataclass(frozen=True)
class EvidenceMatrix:
    as_of_ms: int
    pressure: DomainEvidence
    flow: DomainEvidence
    structure: DomainEvidence
    phase: DomainEvidence
    supporting_evidence: tuple[str, ...]
    contradicting_evidence: tuple[str, ...]
    hard_veto: tuple[str, ...]
    hint_side: str
    hint_level: str
    hint_phase: str
    hint_state: str
    suggested_action: str
    suggested_blocked_side: str
    aligned_domains: tuple[str, ...]
    grants_entry_permission: bool = False
    jq_version: str = JQ_VERSION

    def to_dict(self) -> dict[str, Any]:
        d = {
            "as_of_ms": self.as_of_ms,
            "pressure": self.pressure.to_dict(),
            "flow": self.flow.to_dict(),
            "structure": self.structure.to_dict(),
            "phase": self.phase.to_dict(),
            "supporting_evidence": list(self.supporting_evidence),
            "contradicting_evidence": list(self.contradicting_evidence),
            "hard_veto": list(self.hard_veto),
            "hint_side": self.hint_side,
            "hint_level": self.hint_level,
            "hint_phase": self.hint_phase,
            "hint_state": self.hint_state,
            "suggested_action": self.suggested_action,
            "suggested_blocked_side": self.suggested_blocked_side,
            "aligned_domains": list(self.aligned_domains),
            "grants_entry_permission": False,
            "jq_version": self.jq_version,
        }
        assert "score" not in d
        return d


def _pressure_domain(inp: dict[str, Any]) -> DomainEvidence:
    daily = _side(inp.get("daily_confirmed_side"))
    h4 = _side(inp.get("h4_confirmed_side"))
    daily_dev = _side(inp.get("daily_developing_side"))
    h4_dev = _side(inp.get("h4_developing_side"))
    duration = _i(inp.get("pressure_duration_ms"))
    support: list[str] = []
    contra: list[str] = []
    veto: list[str] = []
    side = SIDE_NONE
    status = STATUS_NONE
    if daily in {SIDE_UP, SIDE_DOWN} and daily == h4:
        side, status = daily, STATUS_ALIGNED
        support.append(f"DAILY_AND_4H_{daily}")
    elif daily in {SIDE_UP, SIDE_DOWN}:
        side, status = daily, STATUS_BIASED
        support.append(f"DAILY_{daily}")
        if h4 in {SIDE_UP, SIDE_DOWN} and h4 != daily:
            contra.append(f"4H_{h4}")
            status = STATUS_CONFLICT
    elif h4 in {SIDE_UP, SIDE_DOWN}:
        side, status = h4, STATUS_BIASED
        support.append(f"4H_{h4}")
    elif daily_dev in {SIDE_UP, SIDE_DOWN} or h4_dev in {SIDE_UP, SIDE_DOWN}:
        side = daily_dev if daily_dev in {SIDE_UP, SIDE_DOWN} else h4_dev
        status = STATUS_BIASED
        support.append("DEVELOPING_ONLY")
    for raw in inp.get("pressure_counter") or ():
        contra.append(str(raw))
    if not inp.get("pressure_known", True):
        status, side = STATUS_UNKNOWN, SIDE_UNKNOWN
    return DomainEvidence(
        DOMAIN_PRESSURE, side, status, tuple(support), tuple(contra), tuple(veto), duration,
        facts={
            "daily_confirmed_side": daily,
            "h4_confirmed_side": h4,
            "daily_developing_side": daily_dev,
            "h4_developing_side": h4_dev,
            "duration_ms": duration,
        },
    )


def _flow_domain(inp: dict[str, Any]) -> DomainEvidence:
    n_valid = _i(inp.get("n_valid"))
    share = _f(inp.get("direction_ratio"))
    median = _f(inp.get("median_return"))
    direction = _side(inp.get("direction"))
    btc = str(inp.get("btc_role") or "")
    core_up = _i(inp.get("core_up"))
    core_down = _i(inp.get("core_down"))
    expanding = bool(inp.get("breadth_expanding"))
    fresh = bool(inp.get("fresh", True))
    support: list[str] = []
    contra: list[str] = []
    veto: list[str] = []
    if (not fresh) or n_valid < 16:
        veto.append("STALE_OR_THIN_SAMPLE")
        return DomainEvidence(
            DOMAIN_FLOW, SIDE_NONE, STATUS_STALE, (), tuple(contra), tuple(veto), 0,
            facts={"n_valid": n_valid, "direction_ratio": share, "median_return": median},
        )
    side = direction if direction in {SIDE_UP, SIDE_DOWN} else SIDE_NONE
    if side == SIDE_NONE:
        if median <= -0.004:
            side = SIDE_DOWN
        elif median >= 0.004:
            side = SIDE_UP
    status = STATUS_NONE
    if side in {SIDE_UP, SIDE_DOWN} and share >= FLOW_CLEAR_SHARE:
        status = STATUS_ALIGNED
        support.append(f"BREADTH_{side}_{share:.2f}")
    elif side in {SIDE_UP, SIDE_DOWN} and share >= FLOW_BIAS_SHARE:
        status = STATUS_BIASED
        support.append(f"BREADTH_WEAK_{side}")
    if side == SIDE_DOWN and core_down >= CORE_SUPPORT_MIN:
        support.append("CORE_DOWN")
    elif side == SIDE_UP and core_up >= CORE_SUPPORT_MIN:
        support.append("CORE_UP")
    if side == SIDE_DOWN and core_up >= CORE_SUPPORT_MIN and core_down == 0:
        contra.append("CORE_UP_VS_FLOW_DOWN")
        veto.append("CORE_STRONG_REVERSE")
    if side == SIDE_UP and core_down >= CORE_SUPPORT_MIN and core_up == 0:
        contra.append("CORE_DOWN_VS_FLOW_UP")
        veto.append("CORE_STRONG_REVERSE")
    if side == SIDE_DOWN and btc == "STRONG_REVERSE_HOLD":
        contra.append("BTC_STRONG_REVERSE")
        veto.append("BTC_CORE_STRONG_REVERSE")
    if side == SIDE_UP and btc == "STRONG_REVERSE_HOLD":
        contra.append("BTC_STRONG_REVERSE")
        veto.append("BTC_CORE_STRONG_REVERSE")
    if expanding and status == STATUS_ALIGNED:
        support.append("BREADTH_EXPANDING")
    if inp.get("breadth_reversing"):
        contra.append("BREADTH_FAST_REVERSE")
        veto.append("BREADTH_FAST_REVERSE")
    return DomainEvidence(
        DOMAIN_FLOW, side, status, tuple(support), tuple(contra), tuple(veto),
        _i(inp.get("flow_duration_ms")),
        facts={
            "n_valid": n_valid,
            "direction_ratio": round(share, 4),
            "median_return": round(median, 6),
            "btc_role": btc,
            "core_up": core_up,
            "core_down": core_down,
            "ret_1h_side": _side(inp.get("ret_1h_side")),
            "ret_4h_side": _side(inp.get("ret_4h_side")),
        },
    )


def _structure_domain(inp: dict[str, Any]) -> DomainEvidence:
    side = _side(inp.get("structure_side"))
    path = str(inp.get("structure_path") or "")
    invalidated = bool(inp.get("structure_invalidated"))
    support: list[str] = []
    contra: list[str] = []
    veto: list[str] = []
    status = STATUS_UNKNOWN
    if not inp.get("structure_known"):
        return DomainEvidence(DOMAIN_STRUCTURE, SIDE_UNKNOWN, STATUS_UNKNOWN, (), (), (), 0, facts={})
    if invalidated:
        contra.append("STRUCTURE_INVALIDATED")
        veto.append("STRUCTURE_RECLAIMED")
        status = STATUS_CONFLICT
    elif path:
        status = STATUS_ALIGNED if side in {SIDE_UP, SIDE_DOWN} else STATUS_BIASED
        support.append(path)
    elif side in {SIDE_UP, SIDE_DOWN}:
        status = STATUS_BIASED
        support.append(f"SWING_{side}")
    else:
        status = STATUS_NONE
        side = SIDE_NONE
    if inp.get("structure_conflict"):
        status = STATUS_CONFLICT
        contra.append("SWING_CONFLICT")
    return DomainEvidence(
        DOMAIN_STRUCTURE, side, status, tuple(support), tuple(contra), tuple(veto),
        _i(inp.get("structure_duration_ms")),
        facts={"path": path, "invalidated": invalidated},
    )


def _phase_domain(inp: dict[str, Any]) -> DomainEvidence:
    hint = str(inp.get("phase_hint") or "").upper()
    if hint not in {
        PHASE_RANGE, PHASE_ACCUMULATING, PHASE_FRESH, PHASE_EXTENDED,
        PHASE_PULLBACK, PHASE_RELOAD, PHASE_EXHAUSTED,
    }:
        hint = PHASE_UNKNOWN if not inp.get("phase_known") else PHASE_ACCUMULATING
    atr_run = _f(inp.get("atr_traveled"))
    dist = _f(inp.get("dist_structure_atr"))
    climax = bool(inp.get("volume_climax"))
    pullback_done = bool(inp.get("pullback_complete"))
    consecutive = _i(inp.get("consecutive_same_bars"))
    support: list[str] = []
    contra: list[str] = []
    veto: list[str] = []
    if climax or atr_run >= 2.5:
        hint = PHASE_EXTENDED
        contra.append("LOCAL_EXTENDED")
        if climax:
            contra.append("VOLUME_CLIMAX")
    elif pullback_done:
        hint = PHASE_RELOAD
        support.append("PULLBACK_COMPLETE")
    elif atr_run >= 1.2:
        hint = PHASE_EXTENDED
        contra.append("ATR_RUN")
    elif consecutive >= 3 and atr_run < 1.2:
        hint = PHASE_FRESH
        support.append("IMPULSE_FRESH")
    if inp.get("invalidation_exceeded"):
        veto.append("PULLBACK_INVALIDATION")
        hint = PHASE_EXHAUSTED
    side = _side(inp.get("phase_side"))
    status = STATUS_BIASED if hint not in {PHASE_UNKNOWN, PHASE_RANGE} else STATUS_NONE
    return DomainEvidence(
        DOMAIN_PHASE, side, status, tuple(support), tuple(contra), tuple(veto),
        _i(inp.get("impulse_age_ms")),
        facts={
            "phase_hint": hint,
            "atr_traveled": round(atr_run, 4),
            "dist_structure_atr": round(dist, 4),
            "consecutive_same_bars": consecutive,
            "volume_climax": climax,
        },
    )


def _hint_from_domains(
    pressure: DomainEvidence,
    flow: DomainEvidence,
    structure: DomainEvidence,
    phase: DomainEvidence,
    hard_veto: tuple[str, ...],
) -> tuple[str, str, str, str, str, str, tuple[str, ...]]:
    if any(x.startswith("STALE") for x in hard_veto):
        return SIDE_NONE, "L1", PHASE_RANGE, "STALE", "NONE", "BOTH", ()
    if hard_veto:
        return SIDE_NONE, "L3", PHASE_EXHAUSTED, "TRANSITION", "NONE", "BOTH", ()

    def ok(d: DomainEvidence) -> bool:
        return d.status in {STATUS_BIASED, STATUS_ALIGNED} and d.side in {SIDE_UP, SIDE_DOWN}

    aligned = tuple(d.domain for d in (pressure, flow, structure) if ok(d))
    sides = [d.side for d in (pressure, flow, structure) if ok(d)]
    side = SIDE_NONE
    if sides:
        if all(s == sides[0] for s in sides):
            side = sides[0]
        else:
            # majority of flow wins L3 candidate; conflict otherwise
            if flow.side in {SIDE_UP, SIDE_DOWN} and flow.status in {STATUS_ALIGNED, STATUS_BIASED}:
                side = flow.side
            else:
                return SIDE_NONE, "L1", PHASE_RANGE, "L1_RANGE", "MR", "NONE", aligned

    phase_name = str((phase.facts or {}).get("phase_hint") or PHASE_ACCUMULATING)
    flow_clear = flow.status == STATUS_ALIGNED and flow.side == side
    btc_ok = "BTC_CORE_STRONG_REVERSE" not in flow.hard_veto
    structure_ok = structure.status == STATUS_ALIGNED and structure.side == side
    pressure_ok = pressure.status in {STATUS_ALIGNED, STATUS_BIASED} and pressure.side == side
    n_sync = sum(1 for flag in (pressure_ok, flow_clear or flow.status == STATUS_BIASED, structure_ok) if flag)

    if side == SIDE_NONE or (flow.status in {STATUS_NONE, STATUS_STALE, STATUS_UNKNOWN} and not pressure_ok):
        return SIDE_NONE, "L1", PHASE_RANGE, "L1_RANGE", "MR", "NONE", aligned
    if flow_clear and btc_ok:
        level = "L3"
        if n_sync >= 3 and structure.status != STATUS_CONFLICT and "STRUCTURE_RECLAIMED" not in structure.hard_veto:
            level = "L4"
            if pressure.status == STATUS_ALIGNED and flow.status == STATUS_ALIGNED and "BREADTH_EXPANDING" in flow.supporting:
                level = "L5"
        blocked = "LONG" if side == SIDE_DOWN else "SHORT"
        action = "MR" if level == "L3" else ("NONE" if phase_name == PHASE_EXTENDED else "TREND")
        if level in {"L4", "L5"} and phase_name == PHASE_EXTENDED:
            action = "NONE"
        state = f"{level}_{'DIRECTIONAL' if level == 'L3' else 'TREND' if level == 'L4' else 'STRONG'}_{side}"
        if level == "L5":
            state = f"L5_STRONG_{side}"
        return side, level, phase_name, state, action, blocked if action != "MR" or level != "L1" else "NONE", aligned
    if ok(flow) or ok(pressure) or ok(structure):
        return side, "L2", PHASE_ACCUMULATING, f"L2_BIASED_{side}", "MR", "NONE", aligned
    return SIDE_NONE, "L1", PHASE_RANGE, "L1_RANGE", "MR", "NONE", aligned


def evaluate_evidence_matrix(inp: dict[str, Any], *, as_of_ms: int = 0) -> EvidenceMatrix:
    pressure = _pressure_domain(inp)
    flow = _flow_domain(inp)
    structure = _structure_domain(inp)
    phase = _phase_domain(inp)
    supporting = tuple(
        f"{d.domain}:{x}" for d in (pressure, flow, structure, phase) for x in d.supporting
    )
    contradicting = tuple(
        f"{d.domain}:{x}" for d in (pressure, flow, structure, phase) for x in d.contradicting
    )
    veto = tuple(dict.fromkeys(
        x for d in (pressure, flow, structure, phase) for x in d.hard_veto
    ))
    hint_side, hint_level, hint_phase, hint_state, action, blocked, aligned = _hint_from_domains(
        pressure, flow, structure, phase, veto,
    )
    return EvidenceMatrix(
        as_of_ms=int(as_of_ms or inp.get("as_of_ms") or 0),
        pressure=pressure,
        flow=flow,
        structure=structure,
        phase=phase,
        supporting_evidence=supporting,
        contradicting_evidence=contradicting,
        hard_veto=veto,
        hint_side=hint_side,
        hint_level=hint_level,
        hint_phase=hint_phase,
        hint_state=hint_state,
        suggested_action=action,
        suggested_blocked_side=blocked,
        aligned_domains=aligned,
    )


def inputs_from_router_facts(facts: Any) -> dict[str, Any]:
    extra = dict(getattr(facts, "quality_inputs", None) or {})
    return {
        "as_of_ms": _i(getattr(facts, "as_of_ms", 0)),
        "fresh": bool(getattr(facts, "fresh", True)),
        "n_valid": _i(getattr(facts, "n_valid", 0)),
        "direction": _side(getattr(facts, "direction", SIDE_NONE)),
        "direction_ratio": _f(getattr(facts, "direction_ratio", 0.0)),
        "median_return": _f(getattr(facts, "median_return", 0.0)),
        "btc_role": str(getattr(facts, "btc_role", "") or ""),
        "core_up": _i(extra.get("core_up") or getattr(facts, "core_up", 0)),
        "core_down": _i(extra.get("core_down") or getattr(facts, "core_down", 0)),
        "breadth_expanding": bool(getattr(facts, "breadth_accelerating", False) or extra.get("breadth_expanding")),
        "breadth_reversing": bool(extra.get("breadth_reversing")),
        "ret_1h_side": _side(extra.get("ret_1h_side")),
        "ret_4h_side": _side(extra.get("ret_4h_side")),
        "daily_confirmed_side": _side(getattr(facts, "htf_pressure_side", SIDE_NONE) if _i(getattr(facts, "htf_pressure_windows", 0)) >= 2 else extra.get("daily_confirmed_side")),
        "h4_confirmed_side": _side(extra.get("h4_confirmed_side") or (getattr(facts, "htf_pressure_side", SIDE_NONE) if _i(getattr(facts, "htf_pressure_windows", 0)) == 1 else SIDE_NONE)),
        "daily_developing_side": _side(extra.get("daily_developing_side")),
        "h4_developing_side": _side(extra.get("h4_developing_side")),
        "pressure_duration_ms": _i(extra.get("pressure_duration_ms") or getattr(facts, "htf_pressure_windows", 0)) * 4 * 60 * 60 * 1000,
        "pressure_known": bool(extra.get("pressure_known", getattr(facts, "htf_pressure_side", SIDE_NONE) in {SIDE_UP, SIDE_DOWN})),
        "pressure_counter": extra.get("pressure_counter") or (),
        "structure_path": str(getattr(facts, "structure_path", "") or extra.get("structure_path") or ""),
        "structure_side": _side(extra.get("structure_side")),
        "structure_invalidated": bool(extra.get("structure_invalidated")),
        "structure_known": bool(getattr(facts, "structure_path", "") or extra.get("structure_known")),
        "structure_conflict": bool(extra.get("structure_conflict")),
        "phase_hint": str(getattr(facts, "phase_hint", "") or extra.get("phase_hint") or ""),
        "phase_known": bool(getattr(facts, "phase_hint", "") or extra.get("phase_known")),
        "phase_side": _side(getattr(facts, "direction", SIDE_NONE)),
        "atr_traveled": _f(extra.get("atr_traveled")),
        "dist_structure_atr": _f(extra.get("dist_structure_atr")),
        "consecutive_same_bars": _i(extra.get("consecutive_same_bars")),
        "volume_climax": bool(extra.get("volume_climax")),
        "pullback_complete": bool(extra.get("pullback_complete")),
        "invalidation_exceeded": bool(extra.get("invalidation_exceeded")),
        "impulse_age_ms": _i(extra.get("impulse_age_ms")),
        "flow_duration_ms": _i(extra.get("flow_duration_ms")),
    }
