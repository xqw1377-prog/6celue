"""MP1 PIT evidence. Reads only bars at or before t0. No scores. No outcomes."""
from __future__ import annotations

from typing import Any

import numpy as np

from engine.mr_premise_shadow.mp1_series import (
    assert_no_future,
    atr_at,
    idx_ago,
    idx_at_or_before,
    load_mp1_prereg,
    premise_sign,
    quality,
    rolling_bands,
    slice_at_or_before,
    to_arrays,
)

FORBIDDEN_EVIDENCE_FIELDS = frozenset({
    "score", "total", "composite", "gate", "boundary_score", "structure_score",
    "premise_path_outcome", "native_strategy_outcome",
})


def _round(x: float | None, n: int = 6) -> float | None:
    if x is None:
        return None
    if x != x:
        return None
    return round(float(x), n)


def _on_edge(close: float, h_max: float, l_min: float, side: str, thr: float) -> bool:
    if any(v != v for v in (close, h_max, l_min)):
        return False
    if side == "LONG":
        return close <= l_min * (1.0 + thr)
    return close >= h_max * (1.0 - thr)


def find_t_touch(
    ts: np.ndarray,
    close: np.ndarray,
    h_max: np.ndarray,
    l_min: np.ndarray,
    *,
    i0: int,
    side: str,
    thr: float,
) -> tuple[int | None, str]:
    if i0 < 0:
        return None, "NOT_EVALUABLE"
    if not _on_edge(float(close[i0]), float(h_max[i0]), float(l_min[i0]), side, thr):
        return int(ts[i0]), "PARTIAL"
    i = i0
    while i > 0:
        prev = i - 1
        if np.isnan(h_max[prev]) or not _on_edge(float(close[prev]), float(h_max[prev]), float(l_min[prev]), side, thr):
            return int(ts[i]), "AVAILABLE" if i < i0 else "PARTIAL"
        i = prev
    return int(ts[i]), "PARTIAL"


def _delta_atr(now: float, then: float, atr: float | None) -> float | None:
    if atr is None or atr <= 0 or now != now or then != then:
        return None
    return (now - then) / atr


def build_boundary_motion(
    arr: dict[str, np.ndarray],
    *,
    i0: int,
    side: str,
    atr: float | None,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    h_max, l_min = rolling_bands(arr["h"], arr["l"], int(cfg["band_lookback_bars"]))
    mid = (h_max + l_min) / 2.0
    edge = l_min if side == "LONG" else h_max
    px = float(arr["c"][i0])
    sign = premise_sign(side)
    windows = cfg["windows_ms"]
    raw: dict[str, float | None] = {}
    have = 0
    for name, ms in windows.items():
        j = idx_ago(arr["t"], i0, int(ms))
        if j is None or np.isnan(mid[i0]) or np.isnan(mid[j]):
            raw[f"mid_move_{name}_atr"] = None
            raw[f"edge_move_{name}_atr"] = None
            continue
        have += 1
        raw[f"mid_move_{name}_atr"] = _round(_delta_atr(float(mid[i0]), float(mid[j]), atr))
        raw[f"edge_move_{name}_atr"] = _round(_delta_atr(float(edge[i0]), float(edge[j]), atr))
        raw[f"price_vs_mid_move_{name}_atr"] = _round(
            _delta_atr(px - float(mid[i0]), float(arr["c"][j]) - float(mid[j]), atr)
        )
    for name in ("30m", "60m"):
        j = idx_ago(arr["t"], i0, int(windows[name]))
        if j is None or np.isnan(h_max[i0]) or np.isnan(h_max[j]):
            raw[f"bandwidth_change_{name}"] = None
            continue
        bw0 = float(h_max[i0] - l_min[i0])
        bw1 = float(h_max[j] - l_min[j])
        raw[f"bandwidth_change_{name}"] = _round(_delta_atr(bw0, bw1, atr))
    q = quality(3, have, min_partial=1)
    dead = float(cfg["descriptive_deadzone_atr"])
    mid60 = raw.get("mid_move_60m_atr")
    edge60 = raw.get("edge_move_60m_atr")
    if q == "NOT_EVALUABLE" or mid60 is None or edge60 is None:
        motion = "INSUFFICIENT"
    elif abs(mid60) < dead and abs(edge60) < dead:
        motion = "STABLE"
    else:
        j60 = idx_ago(arr["t"], i0, int(windows["60m"]))
        if j60 is None:
            motion = "INSUFFICIENT"
        else:
            price_dir = float(arr["c"][i0] - arr["c"][j60])
            edge_dir = float(edge[i0] - edge[j60])
            if (price_dir > 0) == (edge_dir > 0):
                motion = "DRIFTING_WITH_PRICE"
            else:
                motion = "DRIFTING_AGAINST_PRICE"
    bw60 = raw.get("bandwidth_change_60m")
    if bw60 is None:
        width = "INSUFFICIENT"
    elif bw60 > dead:
        width = "EXPANDING"
    elif bw60 < -dead:
        width = "CONTRACTING"
    else:
        width = "STEADY"
    signed = {k: _round(v * sign) if v is not None else None for k, v in raw.items()}
    return {
        "quality": q,
        "motion_state": motion,
        "width_state": width,
        "descriptive_labels_are_not_gates": True,
        "raw": raw,
        "direction_normalized": signed,
        "required_bars": int(cfg["band_lookback_bars"]) + 20,
        "available_bars": int(i0 + 1),
        "px_vs_mid_atr": _round(((px - float(mid[i0])) / atr) if atr and not np.isnan(mid[i0]) else None),
    }


def build_reclaim(
    arr: dict[str, np.ndarray],
    *,
    i0: int,
    i_touch: int | None,
    side: str,
    h_max: np.ndarray,
    l_min: np.ndarray,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    if i_touch is None or i_touch < 0 or i0 < i_touch:
        return {
            "quality": "NOT_EVALUABLE",
            "reclaim_fraction": None,
            "reason": "NO_TOUCH",
            "required_bars": 1,
            "available_bars": 0,
            "uses_post_t0": False,
        }
    edge_t = l_min[i_touch] if side == "LONG" else h_max[i_touch]
    if np.isnan(edge_t):
        return {
            "quality": "NOT_EVALUABLE", "reclaim_fraction": None, "reason": "EDGE_NAN",
            "required_bars": 1, "available_bars": 0, "uses_post_t0": False,
        }
    sl = slice(i_touch, i0 + 1)
    lows = arr["l"][sl]
    highs = arr["h"][sl]
    closes = arr["c"][sl]
    bar_ms = int(cfg["bar_ms"])
    if side == "LONG":
        extreme = float(np.min(lows))
        beyond = float(edge_t) - extreme
        reclaim = float(arr["c"][i0]) - extreme
        inside = closes >= float(edge_t)
        latest_vs_edge = float(arr["c"][i0]) - float(l_min[i0] if not np.isnan(l_min[i0]) else edge_t)
        failed = 0
        was_inside = False
        for c in closes:
            now = float(c) >= float(edge_t)
            if was_inside and not now:
                failed += 1
            was_inside = now
    else:
        extreme = float(np.max(highs))
        beyond = extreme - float(edge_t)
        reclaim = extreme - float(arr["c"][i0])
        inside = closes <= float(edge_t)
        failed = 0
        was_inside = False
        for c in closes:
            now = float(c) <= float(edge_t)
            if was_inside and not now:
                failed += 1
            was_inside = now
        latest_vs_edge = float(h_max[i0] if not np.isnan(h_max[i0]) else edge_t) - float(arr["c"][i0])
    n = len(closes)
    frac = None if beyond <= 1e-12 else max(0.0, min(reclaim / beyond, 4.0))
    return {
        "quality": quality(3, n, min_partial=1),
        "max_excursion_beyond_edge": _round(beyond),
        "max_reclaim_from_extreme": _round(reclaim),
        "reclaim_fraction": _round(frac),
        "time_outside_band_ms": int((n - int(np.sum(inside))) * bar_ms),
        "time_back_inside_band_ms": int(int(np.sum(inside)) * bar_ms),
        "inside_band_ratio_since_touch": _round(float(np.mean(inside)) if n else None),
        "close_back_inside_count": int(np.sum(inside)),
        "failed_reclaim_count": int(failed),
        "latest_position_vs_edge": _round(latest_vs_edge),
        "touch_to_signal_ms": int(arr["t"][i0] - arr["t"][i_touch]),
        "required_bars": 3,
        "available_bars": n,
        "window": "t_touch_to_t0",
        "uses_post_t0": False,
    }


def build_local_structure(
    arr: dict[str, np.ndarray],
    *,
    i0: int,
    i_touch: int | None,
    side: str,
    atr: float | None,
) -> dict[str, Any]:
    if i_touch is None or i0 < i_touch:
        return {"quality": "NOT_EVALUABLE", "auction_state": "INSUFFICIENT", "required_bars": 3, "available_bars": 0}
    sl = slice(i_touch, i0 + 1)
    lows, highs, closes = arr["l"][sl], arr["h"][sl], arr["c"][sl]
    n = len(closes)
    if n < 3:
        return {"quality": "NOT_EVALUABLE", "auction_state": "INSUFFICIENT", "required_bars": 3, "available_bars": n}
    new_ext = 0
    hl = 0
    ll = 0
    running = float(lows[0]) if side == "LONG" else float(highs[0])
    prev_low = float(lows[0])
    prev_high = float(highs[0])
    for i in range(1, n):
        if side == "LONG":
            if float(lows[i]) < running - 1e-12:
                new_ext += 1
                running = float(lows[i])
                ll += 1
            elif float(lows[i]) > prev_low:
                hl += 1
        else:
            if float(highs[i]) > running + 1e-12:
                new_ext += 1
                running = float(highs[i])
                ll += 1
            elif float(highs[i]) < prev_high:
                hl += 1
        prev_low = float(lows[i])
        prev_high = float(highs[i])
    ext_atr = None
    if atr and atr > 0:
        if side == "LONG":
            ext_atr = (float(np.min(lows)) - float(lows[0])) / atr
        else:
            ext_atr = (float(highs[0]) - float(np.max(highs))) / atr
    clv = []
    for i in range(n):
        w = float(highs[i] - lows[i])
        if w <= 1e-12:
            continue
        if side == "LONG":
            clv.append((float(closes[i]) - float(lows[i])) / w)
        else:
            clv.append((float(highs[i]) - float(closes[i])) / w)
    first_rng = float(highs[0] - lows[0])
    last_rng = float(highs[-1] - lows[-1])
    if new_ext >= 2 and hl <= new_ext:
        state = "ACCEPTANCE"
    elif hl > new_ext and new_ext <= 1:
        state = "REJECTION"
    else:
        state = "UNCLEAR"
    return {
        "quality": quality(5, n, min_partial=3),
        "auction_state": state,
        "descriptive_labels_are_not_gates": True,
        "not_a_direction_classifier": True,
        "lower_low_count": int(ll) if side == "LONG" else int(hl),
        "higher_low_count": int(hl) if side == "LONG" else int(ll),
        "new_extreme_count": int(new_ext),
        "extreme_extension_atr": _round(ext_atr),
        "close_location_value": _round(float(np.mean(clv)) if clv else None),
        "wick_rejection_ratio": _round(float(np.mean(clv)) if clv else None),
        "micro_range_expansion": _round((last_rng - first_rng) / atr if atr and atr > 0 else None),
        "range_since_touch": _round(float(np.max(highs) - np.min(lows))),
        "direction_normalized_extension": _round((ext_atr * premise_sign(side)) if ext_atr is not None else None),
        "required_bars": 5,
        "available_bars": n,
    }


def _ret_at(arr: dict[str, np.ndarray], i: int, ms: int) -> float | None:
    j = idx_ago(arr["t"], i, int(ms))
    if j is None or arr["c"][j] == 0:
        return None
    return float(arr["c"][i] / arr["c"][j] - 1.0)


def build_market_synchrony(
    *,
    symbol: str,
    side: str,
    t0: int,
    pool: dict[str, list[dict[str, Any]]],
    cfg: dict[str, Any],
    burst_size: int | None,
) -> dict[str, Any]:
    thr = float(cfg["edge_thr_default"])
    look = int(cfg["band_lookback_bars"])
    windows = cfg["windows_ms"]
    on_edge = 0
    rets: dict[str, list[float]] = {k: [] for k in windows}
    n_cov = 0
    for _sym, bars in pool.items():
        past = slice_at_or_before(bars, t0)
        if len(past) < look + 2:
            continue
        n_cov += 1
        arr = to_arrays(past)
        i = idx_at_or_before(arr["t"], t0)
        if i is None:
            continue
        hm, lm = rolling_bands(arr["h"], arr["l"], look)
        if _on_edge(float(arr["c"][i]), float(hm[i]), float(lm[i]), side, thr):
            on_edge += 1
        for name, ms in windows.items():
            r = _ret_at(arr, i, int(ms))
            if r is not None:
                rets[name].append(r)
    q = quality(8, n_cov, min_partial=3)
    med = {f"market_median_return_{k}": _round(float(np.median(v)) if v else None) for k, v in rets.items()}
    pos = sum(1 for x in rets.get("30m") or [] if x > 0)
    neg = sum(1 for x in rets.get("30m") or [] if x < 0)
    n_r = max(1, len(rets.get("30m") or []))
    return {
        "quality": q,
        "same_direction_edge_count": int(on_edge),
        "same_direction_edge_ratio": _round(on_edge / n_cov if n_cov else None),
        "same_direction_burst_size": burst_size,
        "burst_count_is_index_not_invalidity_threshold": True,
        "isolated_edge": bool(on_edge <= 1 and n_cov >= 2),
        "marketwide_edge_migration": bool(on_edge >= 2),
        **med,
        "breadth_positive": int(pos),
        "breadth_negative": int(neg),
        "market_dispersion": _round(float(np.std(rets["30m"])) if len(rets["30m"]) >= 2 else None),
        "market_directional_coherence": _round(max(pos, neg) / n_r if rets.get("30m") else None),
        "cross_section_coverage": n_cov,
        "required_bars": look + 20,
        "available_bars": n_cov,
        "query_symbol": symbol,
    }


def build_relative_strength(
    arr: dict[str, np.ndarray],
    *,
    i0: int,
    side: str,
    pool: dict[str, list[dict[str, Any]]],
    symbol: str,
    t0: int,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    windows = cfg["windows_ms"]
    sign = premise_sign(side)
    own = {name: _ret_at(arr, i0, int(ms)) for name, ms in windows.items()}
    btc_bars = pool.get("BTCUSDT") or []
    btc_arr = to_arrays(slice_at_or_before(btc_bars, t0)) if btc_bars else None
    bi = idx_at_or_before(btc_arr["t"], t0) if btc_arr is not None and len(btc_arr["t"]) else None
    peer: dict[str, list[float]] = {k: [] for k in windows}
    for sym, bars in pool.items():
        if str(sym) == str(symbol):
            continue
        past = slice_at_or_before(bars, t0)
        if len(past) < 25:
            continue
        a = to_arrays(past)
        ii = idx_at_or_before(a["t"], t0)
        if ii is None:
            continue
        for name, ms in windows.items():
            r = _ret_at(a, ii, int(ms))
            if r is not None:
                peer[name].append(r)
    have = sum(1 for v in own.values() if v is not None)
    q = quality(3, have, min_partial=1)
    if bi is None:
        q = "PARTIAL" if have else "NOT_EVALUABLE"
    out: dict[str, Any] = {
        "quality": q,
        "beta_adjusted_residual": None,
        "beta_adjusted_residual_status": "NOT_IN_MP1",
        "benchmarks": ["broad_market_BTC", "peer_pool_median"],
        "mp1_does_not_choose_benchmark": True,
        "required_bars": 20,
        "available_bars": have,
    }
    for name in windows:
        sr = own.get(name)
        br = _ret_at(btc_arr, bi, int(windows[name])) if btc_arr is not None and bi is not None else None
        pr = float(np.median(peer[name])) if peer[name] else None
        out[f"symbol_return_{name}"] = _round(sr)
        out[f"broad_return_{name}"] = _round(br)
        out[f"peer_return_{name}"] = _round(pr)
        out[f"residual_vs_broad_{name}"] = _round((sr - br) if sr is not None and br is not None else None)
        out[f"residual_vs_peer_{name}"] = _round((sr - pr) if sr is not None and pr is not None else None)
        out[f"direction_normalized_residual_peer_{name}"] = _round(
            ((sr - pr) * sign) if sr is not None and pr is not None else None
        )
    if own.get("30m") is not None and peer["30m"]:
        valid = [own["30m"], *peer["30m"]]
        out["cross_section_rank"] = 1 + sum(1 for x in valid if x < own["30m"] - 1e-15)
        out["cross_section_n"] = len(valid)
    else:
        out["cross_section_rank"] = None
        out["cross_section_n"] = 0
    r15, r60 = own.get("15m"), own.get("60m")
    out["relative_strength_slope"] = _round((r15 - r60) if r15 is not None and r60 is not None else None)
    return out


def build_evidence(
    *,
    episode_id: str,
    symbol: str,
    side: str,
    t0: int,
    bars: list[dict[str, Any]],
    pool: dict[str, list[dict[str, Any]]] | None = None,
    burst_size: int | None = None,
    edge_thr: float | None = None,
    prereg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg = prereg or load_mp1_prereg()
    past = slice_at_or_before(bars, t0)
    assert_no_future(past, t0)
    arr = to_arrays(past)
    i0 = idx_at_or_before(arr["t"], t0)
    dq = {
        "overall": "NOT_EVALUABLE",
        "required_bars": int(cfg["band_lookback_bars"]) + 20,
        "available_bars": len(past),
        "fill_missing_with_zero": False,
    }
    empty = {
        "episode_id": episode_id,
        "t0": int(t0),
        "t_touch": None,
        "feature_observed_at_max": int(t0),
        "boundary_motion": {"quality": "NOT_EVALUABLE", "motion_state": "INSUFFICIENT"},
        "reclaim": {"quality": "NOT_EVALUABLE", "uses_post_t0": False},
        "local_structure": {"quality": "NOT_EVALUABLE", "auction_state": "INSUFFICIENT"},
        "market_synchrony": {"quality": "NOT_EVALUABLE"},
        "relative_strength": {"quality": "NOT_EVALUABLE"},
        "data_quality": dq,
        "grants_entry_permission": False,
        "execution_order_id": "",
    }
    if i0 is None:
        return empty
    look = int(cfg["band_lookback_bars"])
    h_max, l_min = rolling_bands(arr["h"], arr["l"], look)
    atr = atr_at(arr["h"], arr["l"], arr["c"], i0, int(cfg["atr_lookback_bars"]))
    thr = float(edge_thr if edge_thr is not None else cfg["edge_thr_default"])
    sd = str(side).upper()
    t_touch, touch_q = find_t_touch(arr["t"], arr["c"], h_max, l_min, i0=i0, side=sd, thr=thr)
    i_touch = idx_at_or_before(arr["t"], t_touch) if t_touch is not None else None
    boundary = build_boundary_motion(arr, i0=i0, side=sd, atr=atr, cfg=cfg)
    reclaim = build_reclaim(arr, i0=i0, i_touch=i_touch, side=sd, h_max=h_max, l_min=l_min, cfg=cfg)
    structure = build_local_structure(arr, i0=i0, i_touch=i_touch, side=sd, atr=atr)
    mkt = build_market_synchrony(
        symbol=symbol, side=sd, t0=t0, pool=pool or {symbol: past}, cfg=cfg, burst_size=burst_size,
    )
    rel = build_relative_strength(arr, i0=i0, side=sd, pool=pool or {symbol: past}, symbol=symbol, t0=t0, cfg=cfg)
    qualities = [boundary["quality"], reclaim["quality"], structure["quality"], mkt["quality"], rel["quality"]]
    if all(q == "AVAILABLE" for q in qualities):
        dq["overall"] = "AVAILABLE"
    elif any(q in {"AVAILABLE", "PARTIAL"} for q in qualities):
        dq["overall"] = "PARTIAL"
    dq["touch_quality"] = touch_q
    dq["atr_at_t0"] = _round(atr)
    ev = {
        "episode_id": episode_id,
        "symbol": symbol,
        "side": sd,
        "premise_direction_sign": premise_sign(sd),
        "t0": int(t0),
        "t_touch": t_touch,
        "feature_observed_at_max": int(t0),
        "boundary_motion": boundary,
        "reclaim": reclaim,
        "local_structure": structure,
        "market_synchrony": mkt,
        "relative_strength": rel,
        "pre_signal_reclaim": reclaim,
        "data_quality": dq,
        "provenance": {
            "mp1_version": str(cfg.get("version")),
            "pit_safe": True,
            "uses_bars_after_t0": False,
            "descriptive_labels_are_not_gates": True,
        },
        "grants_entry_permission": False,
        "execution_order_id": "",
    }
    leaked = FORBIDDEN_EVIDENCE_FIELDS.intersection(ev.keys())
    if leaked:
        raise RuntimeError(f"evidence leaked {leaked}")
    return ev


build_mp1_evidence = build_evidence
