"""JQ0 truth contract: vol-normalized path labels, episodes, MR counterfactual.

Future data never enters a live snapshot. Thresholds come from the
preregistration file only — never from post-hoc search.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from engine.market_judgment_shadow.snapshot import MarketEpisode

INTRABAR_NOT_VALIDATED = "INTRABAR_TIMING_NOT_HISTORICALLY_VALIDATED"
FORWARD_UP = "FORWARD_UP"
FORWARD_DOWN = "FORWARD_DOWN"
FORWARD_RANGE = "FORWARD_RANGE"
FORWARD_MIXED = "FORWARD_MIXED"
FORWARD_INCOMPLETE = "FORWARD_INCOMPLETE"

_PREREG = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "market_judgment" / "jq0_preregistration.json"
_FOUR_H_MS = 4 * 60 * 60 * 1000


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


def load_jq0_prereg(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else _PREREG
    obj = json.loads(p.read_text(encoding="utf-8"))
    horizons = obj.get("horizons") or {}
    for name in ("30m", "2h", "8h"):
        h = horizons.get(name) or {}
        if "valid_path_atr" not in h or "invalidation_atr" not in h or "ms" not in h:
            raise ValueError(f"JQ0 prereg missing ATR gates for {name}")
    return obj


def decision_atr(bars: Iterable[dict[str, Any]], as_of_ms: int, *, lookback: int = 14) -> float:
    as_of = int(as_of_ms)
    past = [b for b in bars if _i(b.get("close_time_ms") or b.get("close_time")) <= as_of]
    past.sort(key=lambda b: _i(b.get("close_time_ms") or b.get("close_time")))
    window = past[-max(2, int(lookback)) :]
    if not window:
        raise ValueError("ATR requires bars at or before as_of")
    trs: list[float] = []
    prev_c = _f(window[0].get("close"))
    for bar in window:
        h, low, c = _f(bar.get("high")), _f(bar.get("low")), _f(bar.get("close"))
        trs.append(max(h - low, abs(h - prev_c), abs(low - prev_c)))
        prev_c = c
    atr = sum(trs) / len(trs)
    if atr <= 1e-12:
        raise ValueError("ATR at decision time is zero")
    return atr


@dataclass(frozen=True)
class ForwardWindowLabel:
    horizon: str
    role: str
    horizon_ms: int
    as_of_ms: int
    entry_price: float
    atr: float
    valid_path_atr: float
    invalidation_atr: float
    label: str
    first_barrier_side: str
    time_to_up_barrier: int | None
    time_to_down_barrier: int | None
    up_excursion: float
    down_excursion: float
    up_excursion_atr: float
    down_excursion_atr: float
    close_return: float
    mfe: float
    mae: float
    close_would_have_been: str
    window_complete: bool
    in_containing_4h_process: bool
    bars_used: int
    timing_validity: str
    grants_entry_permission: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _close_only_label(end_return: float, atr: float, valid_atr: float) -> str:
    if atr <= 0:
        return FORWARD_INCOMPLETE
    if abs(end_return) < 0.5 * valid_atr * (atr / max(1e-12, abs(end_return) + 1.0)) and abs(end_return) < 0.003:
        return FORWARD_RANGE
    if end_return > 0:
        return FORWARD_UP
    if end_return < 0:
        return FORWARD_DOWN
    return FORWARD_RANGE


def label_forward_window(
    bars: Iterable[dict[str, Any]],
    *,
    as_of_ms: int,
    horizon: str,
    prereg: dict[str, Any] | None = None,
    atr: float | None = None,
) -> ForwardWindowLabel:
    spec = (prereg or load_jq0_prereg())["horizons"][horizon]
    horizon_ms = int(spec["ms"])
    valid_atr = float(spec["valid_path_atr"])
    inv_atr = float(spec["invalidation_atr"])
    as_of = int(as_of_ms)
    rows = sorted(list(bars), key=lambda b: _i(b.get("close_time_ms") or b.get("close_time")))
    past = [b for b in rows if _i(b.get("close_time_ms") or b.get("close_time")) <= as_of]
    if not past:
        raise ValueError("no bar at or before as_of")
    entry = _f(past[-1].get("close"))
    vol = float(atr) if atr is not None else decision_atr(rows, as_of, lookback=int((prereg or load_jq0_prereg())["atr_lookback_bars"]))
    up_px = entry + valid_atr * vol
    down_px = entry - valid_atr * vol
    end_ms = as_of + horizon_ms
    four_end = ((as_of // _FOUR_H_MS) + 1) * _FOUR_H_MS
    in_4h = bool(spec.get("include_containing_4h_process"))
    future = [b for b in rows if as_of < _i(b.get("close_time_ms") or b.get("close_time")) <= end_ms]
    up_exc = 0.0
    down_exc = 0.0
    t_up: int | None = None
    t_down: int | None = None
    last_close = entry
    for bar in future:
        t = _i(bar.get("close_time_ms") or bar.get("close_time"))
        high, low, close = _f(bar.get("high")), _f(bar.get("low")), _f(bar.get("close"))
        up_exc = max(up_exc, high - entry)
        down_exc = max(down_exc, entry - low)
        last_close = close
        if t_up is None and high >= up_px:
            t_up = t
        if t_down is None and low <= down_px:
            t_down = t
    first = "NONE"
    if t_up is not None and (t_down is None or t_up < t_down):
        first = "UP"
    elif t_down is not None and (t_up is None or t_down < t_up):
        first = "DOWN"
    elif t_up is not None and t_down == t_up:
        first = "UP" if up_exc >= down_exc else "DOWN"
    last_ms = _i(future[-1].get("close_time_ms") or future[-1].get("close_time")) if future else as_of
    bar_ms = int((prereg or load_jq0_prereg()).get("bar_ms") or 180000)
    complete = bool(future) and last_ms >= end_ms - bar_ms
    if t_up is not None and t_down is not None:
        label = FORWARD_MIXED
    elif first == "UP":
        label = FORWARD_UP
    elif first == "DOWN":
        label = FORWARD_DOWN
    elif not complete:
        label = FORWARD_INCOMPLETE
    else:
        label = FORWARD_RANGE
    end_ret = (last_close - entry) / entry if entry else 0.0
    if first == "UP":
        mfe, mae = up_exc, down_exc
    elif first == "DOWN":
        mfe, mae = down_exc, up_exc
    else:
        mfe, mae = max(up_exc, down_exc), min(up_exc, down_exc)
    close_lab = FORWARD_RANGE
    if abs(end_ret) >= (valid_atr * vol / entry if entry else 0):
        close_lab = FORWARD_UP if end_ret > 0 else FORWARD_DOWN
    return ForwardWindowLabel(
        horizon=horizon,
        role=str(spec.get("role") or ""),
        horizon_ms=horizon_ms,
        as_of_ms=as_of,
        entry_price=round(entry, 8),
        atr=round(vol, 8),
        valid_path_atr=valid_atr,
        invalidation_atr=inv_atr,
        label=label,
        first_barrier_side=first,
        time_to_up_barrier=(t_up - as_of) if t_up else None,
        time_to_down_barrier=(t_down - as_of) if t_down else None,
        up_excursion=round(up_exc, 8),
        down_excursion=round(down_exc, 8),
        up_excursion_atr=round(up_exc / vol, 6),
        down_excursion_atr=round(down_exc / vol, 6),
        close_return=round(end_ret, 8),
        mfe=round(mfe, 8),
        mae=round(mae, 8),
        close_would_have_been=close_lab,
        window_complete=complete,
        in_containing_4h_process=in_4h and last_ms >= min(four_end, end_ms),
        bars_used=len(future),
        timing_validity=str((prereg or load_jq0_prereg()).get("timing_validity") or INTRABAR_NOT_VALIDATED),
    )


def label_forward_horizons(
    bars: Iterable[dict[str, Any]],
    *,
    as_of_ms: int,
    prereg: dict[str, Any] | None = None,
    atr: float | None = None,
) -> dict[str, ForwardWindowLabel]:
    cfg = prereg or load_jq0_prereg()
    vol = atr
    return {
        name: label_forward_window(bars, as_of_ms=as_of_ms, horizon=name, prereg=cfg, atr=vol)
        for name in ("30m", "2h", "8h")
    }


def label_episode(
    bars: Iterable[dict[str, Any]],
    episode: MarketEpisode,
    *,
    prereg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate the first committed snapshot only."""
    labels = label_forward_horizons(bars, as_of_ms=episode.evaluation_as_of_ms, prereg=prereg)
    return {
        "market_episode_id": episode.market_episode_id,
        "macro_regime_id": episode.macro_regime_id,
        "committed_state": episode.committed_state,
        "snapshot_count_ignored": episode.snapshot_count,
        "evaluation_as_of_ms": episode.evaluation_as_of_ms,
        "labels": {k: v.to_dict() for k, v in labels.items()},
        "grants_entry_permission": False,
    }


def assign_episode_splits(
    episodes: list[MarketEpisode],
    *,
    span_start_ms: int,
    span_end_ms: int,
    prereg: dict[str, Any] | None = None,
) -> list[MarketEpisode]:
    cfg = prereg or load_jq0_prereg()
    cut = int(span_start_ms + (span_end_ms - span_start_ms) * 0.70)
    embargo = int(cfg.get("embargo_ms") or 8 * 3600 * 1000)
    lock = set(cfg.get("regression_lock_only") or [])
    out: list[MarketEpisode] = []
    for ep in episodes:
        if ep.market_episode_id in lock or ep.macro_regime_id in lock:
            split = "REGRESSION_LOCK"
        elif ep.last_as_of_ms + embargo <= cut:
            split = "DEV_TRAIN"
        elif ep.first_as_of_ms >= cut + embargo:
            split = "DEV_VALIDATION"
        else:
            split = "DEV_PURGED"
        d = ep.to_dict()
        d["split"] = split
        out.append(MarketEpisode(**d))
    return out


@dataclass(frozen=True)
class MRSignal:
    as_of_ms: int
    side: str
    mae_pct: float
    mfe_pct: float
    realized_pnl_pct: float = 0.0


@dataclass(frozen=True)
class MRCounterfactual:
    harmful_counter_MR_blocked: int
    beneficial_counter_MR_wrongly_blocked: int
    counter_MR_loss_avoided: float
    counter_MR_opportunity_lost: float
    directional_guard_net_value: float
    net_value_up: float
    net_value_down: float
    both_sides_positive: bool
    grants_l3_takeover: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_l3_counterfactual(
    episodes: Iterable[MarketEpisode],
    signals: Iterable[MRSignal | dict[str, Any]],
) -> MRCounterfactual:
    """If L3 had blocked reverse 4H MR, what MAE was avoided vs MFE lost."""
    l3 = [e for e in episodes if str(e.committed_level) == "L3" and e.committed_side in {"UP", "DOWN"}]
    harmful = 0
    wrong = 0
    avoided = 0.0
    lost = 0.0
    up_net = 0.0
    down_net = 0.0
    for raw in signals:
        sig = raw if isinstance(raw, MRSignal) else MRSignal(
            as_of_ms=_i(raw.get("as_of_ms")),
            side=str(raw.get("side") or "").upper(),
            mae_pct=_f(raw.get("mae_pct")),
            mfe_pct=_f(raw.get("mfe_pct")),
            realized_pnl_pct=_f(raw.get("realized_pnl_pct")),
        )
        sig_side = "LONG" if sig.side in {"LONG", "UP"} else "SHORT" if sig.side in {"SHORT", "DOWN"} else ""
        if not sig_side:
            continue
        blockers = [
            e for e in l3
            if e.evaluation_as_of_ms <= sig.as_of_ms <= e.last_as_of_ms
            and (
                (e.committed_side == "DOWN" and sig_side == "LONG")
                or (e.committed_side == "UP" and sig_side == "SHORT")
            )
        ]
        if not blockers:
            continue
        loss = max(sig.mae_pct, -sig.realized_pnl_pct if sig.realized_pnl_pct < 0 else 0.0)
        gain = max(sig.mfe_pct, sig.realized_pnl_pct if sig.realized_pnl_pct > 0 else 0.0)
        harmful_trade = sig.realized_pnl_pct < 0 or sig.mae_pct > sig.mfe_pct
        delta = loss if harmful_trade else -gain
        if harmful_trade:
            harmful += 1
            avoided += loss
        else:
            wrong += 1
            lost += gain
        if blockers[0].committed_side == "DOWN":
            down_net += delta
        else:
            up_net += delta
    net = avoided - lost
    both = up_net > 0 and down_net > 0
    return MRCounterfactual(
        harmful_counter_MR_blocked=harmful,
        beneficial_counter_MR_wrongly_blocked=wrong,
        counter_MR_loss_avoided=round(avoided, 8),
        counter_MR_opportunity_lost=round(lost, 8),
        directional_guard_net_value=round(net, 8),
        net_value_up=round(up_net, 8),
        net_value_down=round(down_net, 8),
        both_sides_positive=both,
        grants_l3_takeover=both,
    )
