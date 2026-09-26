"""JQ0-AMENDMENT-1: path vs regime. Does not overwrite original JQ0 or JQ2A."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from engine.market_judgment_shadow.truth_contract import (
    FORWARD_DOWN,
    FORWARD_MIXED,
    FORWARD_RANGE,
    FORWARD_UP,
    label_forward_window,
    load_jq0_prereg,
)

_AMEND = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "market_judgment" / "jq0_amendment_1.json"

REGIME_DIRECTIONAL = "DIRECTIONAL"
REGIME_MEAN_REVERTING = "MEAN_REVERTING"
REGIME_CHOP = "CHOP"
REGIME_TRANSITION = "TRANSITION"
PATH_QUIET = "QUIET"


def load_jq0_amendment(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else _AMEND
    obj = json.loads(p.read_text(encoding="utf-8"))
    if obj.get("overwrites_original_jq0"):
        raise ValueError("amendment must not overwrite original JQ0")
    if obj.get("rewrites_jq2a_verdict"):
        raise ValueError("amendment must not rewrite JQ2A")
    return obj


def _f(v: Any) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return 0.0
    if x != x:
        return 0.0
    return x


def _i(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


def classify_forward_regime(
    bars: Iterable[dict[str, Any]],
    *,
    as_of_ms: int,
    horizon_ms: int = 7_200_000,
) -> dict[str, Any]:
    rows = sorted(list(bars), key=lambda b: _i(b.get("close_time_ms") or b.get("close_time")))
    as_of = int(as_of_ms)
    past = [b for b in rows if _i(b.get("close_time_ms") or b.get("close_time")) <= as_of]
    future = [b for b in rows if as_of < _i(b.get("close_time_ms") or b.get("close_time")) <= as_of + int(horizon_ms)]
    if not past or not future:
        return {"forward_regime": REGIME_TRANSITION, "path_efficiency": None, "end_recovery_ratio": None}
    entry = _f(past[-1].get("close"))
    closes = [_f(b.get("close")) for b in future]
    highs = [_f(b.get("high")) for b in future]
    lows = [_f(b.get("low")) for b in future]
    path = 0.0
    prev = entry
    vwap_num = 0.0
    vwap_den = 0.0
    crosses = 0
    last_side = 0
    for b, c, h, lo in zip(future, closes, highs, lows):
        path += abs(c - prev)
        vol = _f(b.get("volume")) or 1.0
        typical = (h + lo + c) / 3.0
        vwap_num += typical * vol
        vwap_den += vol
        vwap = vwap_num / vwap_den if vwap_den else entry
        side = 1 if c > vwap else -1 if c < vwap else 0
        if last_side and side and side != last_side:
            crosses += 1
        if side:
            last_side = side
        prev = c
    net = abs(closes[-1] - entry)
    efficiency = net / path if path > 1e-12 else 0.0
    mfe = max(max(highs) - entry, 0.0)
    mae = max(entry - min(lows), 0.0)
    denom = max(mfe, mae, 1e-12)
    recovery = 1.0 - abs(closes[-1] - entry) / denom
    both = mfe > 0 and mae > 0 and min(mfe, mae) / denom >= 0.4
    if both and recovery >= 0.55:
        regime = REGIME_MEAN_REVERTING
    elif both and efficiency < 0.25:
        regime = REGIME_CHOP
    elif efficiency >= 0.35 and not both:
        regime = REGIME_DIRECTIONAL
    else:
        regime = REGIME_TRANSITION
    return {
        "forward_regime": regime,
        "path_efficiency": round(efficiency, 6),
        "end_recovery_ratio": round(recovery, 6),
        "vwap_cross_count": crosses,
        "net_displacement": round(net, 8),
        "path_length": round(path, 8),
        "mfe": round(mfe, 8),
        "mae": round(mae, 8),
        "grants_entry_permission": False,
        "rewrites_jq2a_verdict": False,
    }


def label_path_and_regime(
    bars: Iterable[dict[str, Any]],
    *,
    as_of_ms: int,
    prereg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Original JQ0 path plus amendment regime. Path labels stay frozen."""
    cfg = prereg or load_jq0_prereg()
    path = label_forward_window(bars, as_of_ms=as_of_ms, horizon="2h", prereg=cfg)
    regime = classify_forward_regime(bars, as_of_ms=as_of_ms, horizon_ms=int(cfg["horizons"]["2h"]["ms"]))
    path_name = path.label
    quiet = PATH_QUIET if path_name == FORWARD_RANGE else path_name.replace("FORWARD_", "")
    return {
        "forward_path": {
            FORWARD_UP: "UP",
            FORWARD_DOWN: "DOWN",
            FORWARD_MIXED: "MIXED",
            FORWARD_RANGE: "QUIET",
        }.get(path_name, path_name),
        "forward_path_original": path_name,
        "forward_regime": regime["forward_regime"],
        "original_jq0_unchanged": True,
        "jq2a_verdict_unchanged": True,
        "path": path.to_dict(),
        "regime": regime,
    }
