"""MP0: MR premise truth contract.

Statistical unit is symbol_premise_episode (first kernel signal).
Raw repeating signals do not expand sample size.
Native strategy outcome cannot rewrite premise_path_outcome.
LIVE remains denied.
"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from engine.market_judgment_shadow.jq2_l3_timing import classify_counter_mr

ROOT = Path(__file__).resolve().parents[2]
_PREREG = ROOT / "tests" / "fixtures" / "mr_premise" / "mp0_preregistration.json"
_PROGRAM = ROOT / "tests" / "fixtures" / "mr_premise" / "mp_program.json"
_CLOSE = ROOT / "tests" / "fixtures" / "mr_premise" / "mp_close_seal.json"

REVERSION_VALID = "REVERSION_VALID"
PREMISE_BROKEN = "PREMISE_BROKEN"
PREMISE_MIXED = "MIXED"
NOT_EVALUABLE = "NOT_EVALUABLE"

STATUS_VALID = "VALID"
STATUS_WEAK = "WEAK"
STATUS_BROKEN = "BROKEN"
STATUS_UNKNOWN = "UNKNOWN"


def load_mp_close_seal(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else _CLOSE
    obj = json.loads(p.read_text(encoding="utf-8"))
    if obj.get("status") != "CLOSED":
        raise ValueError("MP close seal must stay CLOSED")
    if obj.get("mp2") != "STOP":
        raise ValueError("MP close seal mp2 must be STOP")
    if obj.get("continue_mp2") != "FORBIDDEN":
        raise ValueError("MP close seal continue_mp2 must be FORBIDDEN")
    if obj.get("early_premise_information") != "NO-EVIDENCE":
        raise ValueError("MP close seal cannot rewrite NO-EVIDENCE")
    if obj.get("grants_entry_permission"):
        raise ValueError("MP close seal must not grant entry")
    if obj.get("live") != "DENIED":
        raise ValueError("MP close seal live must be DENIED")
    return obj


def load_mp_program(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else _PROGRAM
    obj = json.loads(p.read_text(encoding="utf-8"))
    if obj.get("grants_entry_permission"):
        raise ValueError("MR premise program must not grant entry")
    if obj.get("live") != "DENIED":
        raise ValueError("MR premise program live must be DENIED")
    close = load_mp_close_seal()
    if close.get("status") == "CLOSED":
        if obj.get("status") != "CLOSED":
            raise ValueError("cannot reopen closed MP program")
        if obj.get("mp2") != "STOP":
            raise ValueError("closed MP program cannot reopen MP2")
        if obj.get("continue_mp2") != "FORBIDDEN":
            raise ValueError("closed MP program cannot continue MP2")
        if obj.get("early_premise_information") != "NO-EVIDENCE":
            raise ValueError("closed MP program cannot rewrite MP1R")
        gate = str(obj.get("mp_early_premise_gate") or "")
        if "CLOSED" not in gate or "NO-EVIDENCE" not in gate:
            raise ValueError("closed MP early premise gate cannot be reopened")
    return obj


def load_mp0_prereg(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else _PREREG
    obj = json.loads(p.read_text(encoding="utf-8"))
    if obj.get("grants_entry_permission"):
        raise ValueError("MP0 must not grant entry")
    if obj.get("jq0_amendment_1", {}).get("may_train_mp_gates"):
        raise ValueError("forward_regime must not train MP gates yet")
    if obj.get("statistical_unit") != "symbol_premise_episode_first_kernel_signal":
        raise ValueError("MP0 statistical unit is first kernel signal per episode")
    return obj


def _f(v: Any, default: float | None = None) -> float | None:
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


@dataclass(frozen=True)
class FrozenEdge:
    side: str
    as_of_ms: int
    entry_price: float
    frozen_h_max_4h: float
    frozen_l_min_4h: float
    frozen_atr: float
    reversion_target: float
    invalidation_price: float
    evaluable: bool
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def freeze_edge_levels(
    *,
    side: str,
    as_of_ms: int,
    entry_price: float,
    h_max_4h: float | None,
    l_min_4h: float | None,
    atr: float | None,
    prereg: dict[str, Any] | None = None,
) -> FrozenEdge:
    cfg = prereg or load_mp0_prereg()
    sd = str(side or "").upper()
    hm, lm, vol, entry = _f(h_max_4h), _f(l_min_4h), _f(atr), _f(entry_price)
    if sd not in {"LONG", "SHORT"} or hm is None or lm is None or vol is None or entry is None:
        return FrozenEdge(sd or "NONE", int(as_of_ms), float(entry or 0), 0.0, 0.0, 0.0, 0.0, 0.0, False, "MISSING_LEVELS")
    if vol <= 1e-12 or hm <= 0 or lm <= 0 or hm <= lm:
        return FrozenEdge(sd, int(as_of_ms), entry, hm, lm, float(vol or 0), 0.0, 0.0, False, "INVALID_BAND")
    width_atr = (hm - lm) / vol
    if width_atr < float(cfg["min_band_width_atr"]):
        return FrozenEdge(sd, int(as_of_ms), entry, hm, lm, vol, 0.0, 0.0, False, "BAND_TOO_NARROW")
    mid = (hm + lm) / 2.0
    k = float(cfg["invalidation_atr"])
    if sd == "LONG":
        target, inv = mid, lm - k * vol
    else:
        target, inv = mid, hm + k * vol
    return FrozenEdge(
        side=sd,
        as_of_ms=int(as_of_ms),
        entry_price=entry,
        frozen_h_max_4h=round(hm, 8),
        frozen_l_min_4h=round(lm, 8),
        frozen_atr=round(vol, 8),
        reversion_target=round(target, 8),
        invalidation_price=round(inv, 8),
        evaluable=True,
    )


def label_premise_path(
    bars: Iterable[dict[str, Any]],
    edge: FrozenEdge,
    *,
    prereg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = prereg or load_mp0_prereg()
    horizon_ms = int(cfg["horizon_ms"])
    bar_ms = int(cfg["bar_ms"])
    as_of = int(edge.as_of_ms)
    if not edge.evaluable:
        return {
            "premise_path_outcome": NOT_EVALUABLE,
            "t_reversion_target": None,
            "t_invalidation": None,
            "window_complete": False,
            "expansion_without_target": False,
            "grants_entry_permission": False,
            "reason": edge.reason or "NOT_EVALUABLE",
        }
    rows = sorted(list(bars), key=lambda b: _i(b.get("close_time_ms") or b.get("close_time")))
    future = [b for b in rows if as_of < _i(b.get("close_time_ms") or b.get("close_time")) <= as_of + horizon_ms]
    t_tgt: int | None = None
    t_inv: int | None = None
    min_low = edge.entry_price
    max_high = edge.entry_price
    last_ms = as_of
    last_close = edge.entry_price
    for bar in future:
        t = _i(bar.get("close_time_ms") or bar.get("close_time"))
        high, low, close = _f(bar.get("high"), 0.0) or 0.0, _f(bar.get("low"), 0.0) or 0.0, _f(bar.get("close"), 0.0) or 0.0
        last_ms, last_close = t, close
        min_low = min(min_low, low)
        max_high = max(max_high, high)
        if edge.side == "LONG":
            if t_tgt is None and high >= edge.reversion_target:
                t_tgt = t
            if t_inv is None and low <= edge.invalidation_price:
                t_inv = t
        else:
            if t_tgt is None and low <= edge.reversion_target:
                t_tgt = t
            if t_inv is None and high >= edge.invalidation_price:
                t_inv = t
    complete = bool(future) and last_ms >= as_of + horizon_ms - bar_ms
    expansion = False
    if t_tgt is None and complete:
        if edge.side == "LONG" and min_low <= edge.frozen_l_min_4h:
            expansion = True
        if edge.side == "SHORT" and max_high >= edge.frozen_h_max_4h:
            expansion = True
    if t_tgt is not None and t_inv is not None:
        if t_tgt == t_inv:
            outcome = PREMISE_MIXED
        elif t_tgt < t_inv:
            outcome = REVERSION_VALID
        else:
            outcome = PREMISE_BROKEN
    elif t_tgt is not None:
        outcome = REVERSION_VALID
    elif t_inv is not None:
        outcome = PREMISE_BROKEN
    elif expansion and bool(cfg.get("expansion_without_target_is_broken")):
        outcome = PREMISE_BROKEN
    elif not complete:
        outcome = NOT_EVALUABLE
    else:
        fav = (max_high - edge.entry_price) if edge.side == "LONG" else (edge.entry_price - min_low)
        adv = (edge.entry_price - min_low) if edge.side == "LONG" else (max_high - edge.entry_price)
        half_tgt = abs(edge.reversion_target - edge.entry_price) * 0.5
        half_inv = abs(edge.entry_price - edge.invalidation_price) * 0.5
        if fav >= half_tgt and adv >= half_inv:
            outcome = PREMISE_MIXED
        else:
            outcome = NOT_EVALUABLE
    return {
        "premise_path_outcome": outcome,
        "t_reversion_target": t_tgt,
        "t_invalidation": t_inv,
        "window_complete": complete,
        "expansion_without_target": expansion,
        "end_close": round(last_close, 8),
        "grants_entry_permission": False,
        "reason": "",
    }


def native_strategy_outcome(signal: dict[str, Any], *, prereg: dict[str, Any] | None = None) -> str:
    return classify_counter_mr(signal, prereg=None)


def cluster_symbol_premise_episodes(
    signals: Iterable[dict[str, Any]],
    *,
    prereg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    cfg = prereg or load_mp0_prereg()
    gap = int(cfg["episode_merge_gap_ms"])
    rows = sorted(
        [s for s in signals if str(s.get("side") or "") in {"LONG", "SHORT"}],
        key=lambda s: (str(s.get("symbol") or ""), str(s.get("side") or ""), int(s.get("signal_time") or 0)),
    )
    episodes: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for sig in rows:
        sym = str(sig.get("symbol") or "")
        side = str(sig.get("side") or "")
        t = int(sig.get("signal_time") or 0)
        if cur is None or cur["symbol"] != sym or cur["side"] != side or t - int(cur["last_signal_time"]) > gap:
            if cur is not None:
                episodes.append(cur)
            cur = {
                "episode_id": f"{sym}|{side}|{t}",
                "symbol": sym,
                "side": side,
                "primary_signal": sig,
                "primary_signal_time": t,
                "last_signal_time": t,
                "repeat_signals": [],
                "n_raw_signals": 1,
                "grants_entry_permission": False,
            }
        else:
            cur["repeat_signals"].append(sig)
            cur["last_signal_time"] = t
            cur["n_raw_signals"] += 1
    if cur is not None:
        episodes.append(cur)
    return episodes


def cluster_portfolio_premise_bursts(
    episodes: Iterable[dict[str, Any]],
    *,
    prereg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    cfg = prereg or load_mp0_prereg()
    window = int(cfg["burst_window_ms"])
    min_sym = int(cfg["burst_min_symbols"])
    same_side = bool(cfg.get("burst_same_side", True))
    primaries = []
    for ep in episodes:
        primaries.append({
            "episode_id": ep.get("episode_id"),
            "symbol": ep.get("symbol"),
            "side": ep.get("side"),
            "t": int(ep.get("primary_signal_time") or 0),
        })
    primaries.sort(key=lambda r: (str(r["side"]), int(r["t"])))
    bursts: list[dict[str, Any]] = []
    i = 0
    while i < len(primaries):
        side = str(primaries[i]["side"])
        group = [primaries[i]]
        j = i + 1
        while j < len(primaries):
            if same_side and str(primaries[j]["side"]) != side:
                break
            if int(primaries[j]["t"]) - int(group[0]["t"]) > window:
                break
            group.append(primaries[j])
            j += 1
        symbols = {str(g["symbol"]) for g in group}
        if len(symbols) >= min_sym:
            bursts.append({
                "burst_id": f"{side}|{group[0]['t']}|{len(symbols)}",
                "side": side,
                "start_ms": int(group[0]["t"]),
                "end_ms": int(group[-1]["t"]),
                "n_symbols": len(symbols),
                "n_episodes": len(group),
                "episode_ids": [g["episode_id"] for g in group],
                "grants_entry_permission": False,
            })
            i = j
        else:
            i += 1
    return bursts


def attach_dual_outcomes(
    episode: dict[str, Any],
    bars: Iterable[dict[str, Any]],
    *,
    h_max_4h: float | None,
    l_min_4h: float | None,
    atr: float | None,
    prereg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = prereg or load_mp0_prereg()
    sig = dict(episode.get("primary_signal") or {})
    entry = _f(sig.get("entry_price") or sig.get("close") or sig.get("price"))
    edge = freeze_edge_levels(
        side=str(episode.get("side") or ""),
        as_of_ms=int(episode.get("primary_signal_time") or 0),
        entry_price=float(entry or 0.0),
        h_max_4h=h_max_4h,
        l_min_4h=l_min_4h,
        atr=atr,
        prereg=cfg,
    )
    path = label_premise_path(bars, edge, prereg=cfg)
    native = native_strategy_outcome(sig)
    out = dict(episode)
    out["frozen_edge"] = edge.to_dict()
    out["premise_path_outcome"] = path["premise_path_outcome"]
    out["premise_path"] = path
    out["native_strategy_outcome"] = native
    out["native_cannot_rewrite_premise"] = True
    out["grants_entry_permission"] = False
    out["execution_order_id"] = ""
    return out


def mp0_shadow_status() -> dict[str, Any]:
    prog = load_mp_program()
    cfg = load_mp0_prereg()
    return {
        "step": "MP0",
        "mr_premise_status": STATUS_UNKNOWN,
        "grants_entry_permission": False,
        "execution_order_id": "",
        "live": "DENIED",
        "jq_production_promotion": prog["jq_production_promotion"],
        "forward_regime_may_train_gates": bool(cfg["jq0_amendment_1"]["may_train_mp_gates"]),
        "proven": prog["proven"],
        "not_proven": prog["not_proven"],
    }
