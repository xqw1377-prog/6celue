"""MP1R diagnostics. Separation / earliness / stability. No scores. No gates. No live."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

import numpy as np

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.mr_premise_shadow.mp1_corpus import (
    MANIFEST,
    load_mp1r_prereg,
    make_book,
    market_snapshot,
    relative_snapshot,
    sha_canonical,
)
from engine.mr_premise_shadow.mp1_evidence import (
    build_boundary_motion,
    build_local_structure,
    build_reclaim,
    find_t_touch,
)
from engine.mr_premise_shadow.mp1_series import idx_at_or_before, load_mp1_prereg
from engine.three_early_shadow.p36_data import load_symbol_3m

ROOT = Path(__file__).resolve().parents[2]
CORPUS = ROOT / "analysis" / "mr_premise_mp1c_20260912"
FORBIDDEN_OUTPUT = frozenset({
    "score", "cutoff", "threshold", "weight", "gate", "recommended_threshold",
    "composite", "classifier",
})
PRIMARY_A = "PREMISE_BROKEN"
PRIMARY_B = "REVERSION_VALID"
NATIVE_A = "HARMFUL_COUNTER_MR"
NATIVE_B = "BENEFICIAL_COUNTER_MR"
EARLY_GRID_LABEL = {
    -3600000: "t0-60m",
    -1800000: "t0-30m",
    -900000: "t0-15m",
    0: "t0",
}

NUMERIC_FIELDS: list[dict[str, Any]] = [
    {"id": "bm.mid_move_15m_atr", "domain": "boundary_motion", "hypo": -1,
     "path": ["boundary_motion", "direction_normalized", "mid_move_15m_atr"]},
    {"id": "bm.mid_move_30m_atr", "domain": "boundary_motion", "hypo": -1,
     "path": ["boundary_motion", "direction_normalized", "mid_move_30m_atr"]},
    {"id": "bm.mid_move_60m_atr", "domain": "boundary_motion", "hypo": -1,
     "path": ["boundary_motion", "direction_normalized", "mid_move_60m_atr"]},
    {"id": "bm.edge_move_15m_atr", "domain": "boundary_motion", "hypo": -1,
     "path": ["boundary_motion", "direction_normalized", "edge_move_15m_atr"]},
    {"id": "bm.edge_move_30m_atr", "domain": "boundary_motion", "hypo": -1,
     "path": ["boundary_motion", "direction_normalized", "edge_move_30m_atr"]},
    {"id": "bm.edge_move_60m_atr", "domain": "boundary_motion", "hypo": -1,
     "path": ["boundary_motion", "direction_normalized", "edge_move_60m_atr"]},
    {"id": "bm.px_vs_mid_atr", "domain": "boundary_motion", "hypo": -1,
     "path": ["boundary_motion", "px_vs_mid_atr"]},
    {"id": "bm.bandwidth_change_60m", "domain": "boundary_motion", "hypo": 0,
     "path": ["boundary_motion", "raw", "bandwidth_change_60m"]},
    {"id": "rc.reclaim_fraction", "domain": "pre_signal_reclaim", "hypo": -1,
     "path": ["reclaim", "reclaim_fraction"]},
    {"id": "rc.inside_band_ratio", "domain": "pre_signal_reclaim", "hypo": -1,
     "path": ["reclaim", "inside_band_ratio_since_touch"]},
    {"id": "rc.failed_reclaim_count", "domain": "pre_signal_reclaim", "hypo": 1,
     "path": ["reclaim", "failed_reclaim_count"]},
    {"id": "rc.latest_position_vs_edge", "domain": "pre_signal_reclaim", "hypo": -1,
     "path": ["reclaim", "latest_position_vs_edge"]},
    {"id": "st.new_extreme_count", "domain": "local_structure", "hypo": 1,
     "path": ["local_structure", "new_extreme_count"]},
    {"id": "st.direction_normalized_extension", "domain": "local_structure", "hypo": -1,
     "path": ["local_structure", "direction_normalized_extension"]},
    {"id": "st.close_location_value", "domain": "local_structure", "hypo": -1,
     "path": ["local_structure", "close_location_value"]},
    {"id": "sy.same_direction_edge_ratio", "domain": "market_synchrony", "hypo": 1,
     "path": ["market_synchrony", "same_direction_edge_ratio"]},
    {"id": "sy.same_direction_edge_count", "domain": "market_synchrony", "hypo": 1,
     "path": ["market_synchrony", "same_direction_edge_count"]},
    {"id": "sy.burst_size_t0", "domain": "market_synchrony", "hypo": 1, "t0_only": True,
     "path": ["market_synchrony", "same_direction_burst_size"]},
    {"id": "sy.signed_market_ret_15m", "domain": "market_synchrony", "hypo": -1, "signed_market": "market_median_return_15m"},
    {"id": "sy.signed_market_ret_30m", "domain": "market_synchrony", "hypo": -1, "signed_market": "market_median_return_30m"},
    {"id": "sy.signed_market_ret_60m", "domain": "market_synchrony", "hypo": -1, "signed_market": "market_median_return_60m"},
    {"id": "sy.directional_coherence", "domain": "market_synchrony", "hypo": 1,
     "path": ["market_synchrony", "market_directional_coherence"]},
    {"id": "rs.residual_peer_15m", "domain": "relative_strength", "hypo": -1,
     "path": ["relative_strength", "direction_normalized_residual_peer_15m"]},
    {"id": "rs.residual_peer_30m", "domain": "relative_strength", "hypo": -1,
     "path": ["relative_strength", "direction_normalized_residual_peer_30m"]},
    {"id": "rs.residual_peer_60m", "domain": "relative_strength", "hypo": -1,
     "path": ["relative_strength", "direction_normalized_residual_peer_60m"]},
]

CATEGORICAL_FIELDS: list[dict[str, Any]] = [
    {"id": "bm.motion_state", "domain": "boundary_motion", "path": ["boundary_motion", "motion_state"]},
    {"id": "bm.width_state", "domain": "boundary_motion", "path": ["boundary_motion", "width_state"]},
    {"id": "st.auction_state", "domain": "local_structure", "path": ["local_structure", "auction_state"]},
    {"id": "sy.isolated_edge", "domain": "market_synchrony", "path": ["market_synchrony", "isolated_edge"],
     "hypo_true": -1},
    {"id": "sy.marketwide_edge_migration", "domain": "market_synchrony", "path": ["market_synchrony", "marketwide_edge_migration"],
     "hypo_true": 1},
]

DOMAINS = [
    "boundary_motion",
    "pre_signal_reclaim",
    "local_structure",
    "market_synchrony",
    "relative_strength",
]


def _finite(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x != x or x in (float("inf"), float("-inf")):
        return None
    return x


def _get(obj: Any, path: list[str]) -> Any:
    cur = obj
    for k in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def flatten_numeric(ev: dict[str, Any]) -> dict[str, float | None]:
    sign = ev.get("premise_direction_sign")
    if sign is None:
        side = str(ev.get("side") or "").upper()
        sign = 1 if side == "LONG" else -1 if side == "SHORT" else None
    reclaim = ev.get("reclaim") or ev.get("pre_signal_reclaim") or {}
    wrapped = dict(ev)
    wrapped["reclaim"] = reclaim
    out: dict[str, float | None] = {}
    for spec in NUMERIC_FIELDS:
        if spec.get("signed_market"):
            raw = _finite(_get(wrapped, ["market_synchrony", spec["signed_market"]]))
            out[spec["id"]] = (raw * float(sign)) if raw is not None and sign is not None else None
            continue
        out[spec["id"]] = _finite(_get(wrapped, spec["path"]))
    return out


def flatten_categorical(ev: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for spec in CATEGORICAL_FIELDS:
        out[spec["id"]] = _get(ev, spec["path"])
    return out


def cliffs_delta(a: np.ndarray, b: np.ndarray) -> float | None:
    x = np.asarray(a, dtype=np.float64)
    y = np.asarray(b, dtype=np.float64)
    x = x[np.isfinite(x)]
    y = y[np.isfinite(y)]
    n0, n1 = int(x.size), int(y.size)
    if n0 < 20 or n1 < 20:
        return None
    y_sorted = np.sort(y)
    gt = np.searchsorted(y_sorted, x, side="left")
    lt = n1 - np.searchsorted(y_sorted, x, side="right")
    return float((gt.sum() - lt.sum()) / (n0 * n1))


def cohens_d(a: np.ndarray, b: np.ndarray) -> float | None:
    x = np.asarray(a, dtype=np.float64)
    y = np.asarray(b, dtype=np.float64)
    x = x[np.isfinite(x)]
    y = y[np.isfinite(y)]
    if x.size < 20 or y.size < 20:
        return None
    vx = float(np.var(x, ddof=1))
    vy = float(np.var(y, ddof=1))
    den = (((x.size - 1) * vx + (y.size - 1) * vy) / (x.size + y.size - 2)) ** 0.5
    if den <= 1e-18:
        return None
    return float((float(np.mean(x)) - float(np.mean(y))) / den)


def iqr_overlap(a: np.ndarray, b: np.ndarray) -> float | None:
    x = np.asarray(a, dtype=np.float64)
    y = np.asarray(b, dtype=np.float64)
    x = x[np.isfinite(x)]
    y = y[np.isfinite(y)]
    if x.size < 20 or y.size < 20:
        return None
    a25, a75 = float(np.percentile(x, 25)), float(np.percentile(x, 75))
    b25, b75 = float(np.percentile(y, 25)), float(np.percentile(y, 75))
    lo, hi = max(a25, b25), min(a75, b75)
    overlap = max(0.0, hi - lo)
    denom = 0.5 * ((a75 - a25) + (b75 - b25))
    if denom <= 1e-18:
        return None
    return float(overlap / denom)


def effect_label(delta: float | None, cfg: dict[str, Any]) -> str:
    if delta is None:
        return "INSUFFICIENT_N"
    ad = abs(float(delta))
    if ad >= float(cfg["effect_size"]["large"]):
        return "LARGE"
    if ad >= float(cfg["effect_size"]["medium"]):
        return "MEDIUM"
    if ad >= float(cfg["effect_size"]["weak_min"]):
        return "SMALL"
    return "NEGLIGIBLE"


def _quant(xs: np.ndarray) -> dict[str, float | None]:
    x = np.asarray(xs, dtype=np.float64)
    x = x[np.isfinite(x)]
    if x.size == 0:
        return {"n": 0, "median": None, "p25": None, "p75": None}
    return {
        "n": int(x.size),
        "median": float(np.median(x)),
        "p25": float(np.percentile(x, 25)),
        "p75": float(np.percentile(x, 75)),
    }


def univariate_numeric(a: list[float], b: list[float], *, hypo: int, cfg: dict[str, Any]) -> dict[str, Any]:
    xa, yb = np.asarray(a, float), np.asarray(b, float)
    qa, qb = _quant(xa), _quant(yb)
    d = cliffs_delta(xa, yb)
    shift = None if qa["median"] is None or qb["median"] is None else float(qa["median"] - qb["median"])
    sign_obs = 0 if d is None else (1 if d > 0 else -1 if d < 0 else 0)
    hypo_ok = bool(hypo == 0 or d is None or sign_obs == 0 or sign_obs == int(hypo))
    return {
        "broken": qa,
        "valid": qb,
        "median_shift_broken_minus_valid": shift,
        "cliffs_delta": d,
        "cohens_d": cohens_d(xa, yb),
        "iqr_overlap": iqr_overlap(xa, yb),
        "effect": effect_label(d, cfg),
        "hypothesized_sign": int(hypo),
        "observed_sign": sign_obs,
        "direction_matches_hypothesis": hypo_ok if hypo != 0 else None,
        "unsigned_diagnostic": hypo == 0,
    }


def load_joined(corpus_dir: str | Path | None = None) -> list[dict[str, Any]]:
    d = Path(corpus_dir) if corpus_dir else CORPUS
    oc: dict[str, dict[str, Any]] = {}
    with (d / "mr_premise_outcome_v1.jsonl").open(encoding="utf-8") as f:
        for line in f:
            o = json.loads(line)
            oc[str(o["episode_id"])] = o
    rows: list[dict[str, Any]] = []
    with (d / "mr_premise_evidence_v1.jsonl").open(encoding="utf-8") as f:
        for line in f:
            ev = json.loads(line)
            o = oc.get(str(ev.get("episode_id")))
            if o is None:
                continue
            if ev.get("reclaim") is None and ev.get("pre_signal_reclaim"):
                ev["reclaim"] = ev["pre_signal_reclaim"]
            rows.append({
                "episode_id": ev.get("episode_id"),
                "symbol": ev.get("symbol"),
                "side": str(ev.get("side") or "").upper(),
                "t0": int(ev.get("t0") or 0),
                "t_touch": ev.get("t_touch"),
                "atr": _finite((ev.get("data_quality") or {}).get("atr_at_t0")),
                "path": o.get("premise_path_outcome"),
                "native": o.get("native_strategy_outcome"),
                "numeric": flatten_numeric(ev),
                "categorical": flatten_categorical(ev),
                "motion_state": _get(ev, ["boundary_motion", "motion_state"]),
                "inside_band_ratio": _finite(_get(ev, ["reclaim", "inside_band_ratio_since_touch"]))
                if ev.get("reclaim") else _finite(_get(ev, ["pre_signal_reclaim", "inside_band_ratio_since_touch"])),
                "marketwide": bool(_get(ev, ["market_synchrony", "marketwide_edge_migration"])),
            })
    return rows


def _arm(rows: Iterable[dict[str, Any]], label_key: str, a: str, b: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    aa = [r for r in rows if r.get(label_key) == a]
    bb = [r for r in rows if r.get(label_key) == b]
    return aa, bb


def _vals(rows: list[dict[str, Any]], fid: str) -> list[float]:
    out = []
    for r in rows:
        v = _finite((r.get("numeric") or {}).get(fid))
        if v is not None:
            out.append(v)
    return out


def r1_numeric_table(rows: list[dict[str, Any]], *, label_key: str, a: str, b: str, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    broken, valid = _arm(rows, label_key, a, b)
    table = []
    for spec in NUMERIC_FIELDS:
        row = univariate_numeric(_vals(broken, spec["id"]), _vals(valid, spec["id"]), hypo=int(spec["hypo"]), cfg=cfg)
        row.update({"id": spec["id"], "domain": spec["domain"], "t0_only": bool(spec.get("t0_only"))})
        table.append(row)
    return table


def r1_categorical_table(rows: list[dict[str, Any]], *, label_key: str, a: str, b: str, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    broken, valid = _arm(rows, label_key, a, b)
    gap_min = float(cfg["effect_size"]["categorical_rate_gap_min"])
    out = []
    for spec in CATEGORICAL_FIELDS:
        levels: set[str] = set()
        for grp in (broken, valid):
            for r in grp:
                v = (r.get("categorical") or {}).get(spec["id"])
                if v is None:
                    continue
                levels.add(str(v))
        rates = {}
        for lv in sorted(levels):
            def rate(grp: list[dict[str, Any]]) -> float | None:
                xs = [(r.get("categorical") or {}).get(spec["id"]) for r in grp]
                xs = [x for x in xs if x is not None]
                if len(xs) < int(cfg["min_n_arm"]):
                    return None
                return float(sum(1 for x in xs if str(x) == lv) / len(xs))
            rb, rv = rate(broken), rate(valid)
            delta = None if rb is None or rv is None else rb - rv
            rates[lv] = {"broken": rb, "valid": rv, "delta": delta}
        notable = [
            lv for lv, st in rates.items()
            if st["delta"] is not None and abs(st["delta"]) >= gap_min
        ]
        out.append({"id": spec["id"], "domain": spec["domain"], "rates": rates, "notable_gaps": notable})
    return out


def preregistered_combo_rates(rows: list[dict[str, Any]]) -> dict[str, Any]:
    broken, valid = _arm(rows, "path", PRIMARY_A, PRIMARY_B)

    def hit(r: dict[str, Any]) -> bool:
        mig = str(r.get("motion_state") or "") in {"DRIFTING_WITH_PRICE", "DRIFTING_AGAINST_PRICE"}
        norec = r.get("inside_band_ratio") == 0.0
        syn = bool(r.get("marketwide"))
        return bool(mig and norec and syn)

    def rate(grp: list[dict[str, Any]]) -> dict[str, Any]:
        if not grp:
            return {"n": 0, "rate": None}
        h = sum(1 for r in grp if hit(r))
        return {"n": len(grp), "hits": h, "rate": h / len(grp)}

    rb, rv = rate(broken), rate(valid)
    return {
        "definition": "boundary_migrating AND inside_band_ratio==0 AND marketwide_edge_migration",
        "role": "DESCRIPTION_ONLY_NOT_A_GATE",
        "broken": rb,
        "valid": rv,
        "delta": None if rb["rate"] is None or rv["rate"] is None else rb["rate"] - rv["rate"],
    }


def tertile_labels(values: list[tuple[Any, float]]) -> dict[Any, str]:
    xs = sorted(v for _, v in values)
    if len(xs) < 9:
        return {k: "ALL" for k, _ in values}
    q1, q2 = float(np.percentile(xs, 100 / 3)), float(np.percentile(xs, 200 / 3))
    out = {}
    for k, v in values:
        out[k] = "LOW" if v <= q1 else "HIGH" if v > q2 else "MID"
    return out


def r3_stability(rows: list[dict[str, Any]], field_id: str, cfg: dict[str, Any]) -> dict[str, Any]:
    spec = next(s for s in NUMERIC_FIELDS if s["id"] == field_id)
    broken, valid = _arm(rows, "path", PRIMARY_A, PRIMARY_B)
    by_side = {}
    for side in ("LONG", "SHORT"):
        br = [r for r in broken if r.get("side") == side]
        va = [r for r in valid if r.get("side") == side]
        by_side[side] = univariate_numeric(_vals(br, field_id), _vals(va, field_id), hypo=int(spec["hypo"]), cfg=cfg)
    tmap = tertile_labels([(r["episode_id"], float(r["t0"])) for r in rows if r.get("t0")])
    amap = tertile_labels([(r["episode_id"], r["atr"]) for r in rows if r.get("atr") is not None])
    slices: dict[str, Any] = {"side": by_side, "period": {}, "atr": {}, "symbol": {}}
    for name, smap in (("period", tmap), ("atr", amap)):
        for lab in ("LOW", "MID", "HIGH"):
            sub = [r for r in rows if smap.get(r["episode_id"]) == lab]
            br, va = _arm(sub, "path", PRIMARY_A, PRIMARY_B)
            slices[name][lab] = univariate_numeric(_vals(br, field_id), _vals(va, field_id), hypo=int(spec["hypo"]), cfg=cfg)
    symbols = sorted({str(r.get("symbol") or "") for r in rows if r.get("symbol")})
    counts = defaultdict(int)
    for r in broken:
        counts[str(r.get("symbol") or "")] += 1
    for sym in symbols:
        sub = [r for r in rows if r.get("symbol") == sym]
        br, va = _arm(sub, "path", PRIMARY_A, PRIMARY_B)
        slices["symbol"][sym] = univariate_numeric(_vals(br, field_id), _vals(va, field_id), hypo=int(spec["hypo"]), cfg=cfg)
    top = max(counts, key=lambda s: counts[s]) if counts else ""
    holdout = [r for r in rows if r.get("symbol") != top]
    hb, hv = _arm(holdout, "path", PRIMARY_A, PRIMARY_B)
    slices["leave_top_symbol"] = {
        "dropped": top,
        "dropped_broken_n": counts.get(top, 0),
        **univariate_numeric(_vals(hb, field_id), _vals(hv, field_id), hypo=int(spec["hypo"]), cfg=cfg),
    }
    return slices


def _repeatable_numeric(row: dict[str, Any], cfg: dict[str, Any]) -> bool:
    if row.get("unsigned_diagnostic"):
        return False
    d = row.get("cliffs_delta")
    if d is None:
        return False
    if abs(float(d)) < float(cfg["effect_size"]["repeatable_min"]):
        return False
    if row.get("direction_matches_hypothesis") is False:
        return False
    n0 = int((row.get("broken") or {}).get("n") or 0)
    n1 = int((row.get("valid") or {}).get("n") or 0)
    return n0 >= int(cfg["min_n_arm_go"]) and n1 >= int(cfg["min_n_arm_go"])


def _weak_numeric(row: dict[str, Any], cfg: dict[str, Any]) -> bool:
    d = row.get("cliffs_delta")
    if d is None or row.get("unsigned_diagnostic"):
        return False
    if row.get("direction_matches_hypothesis") is False:
        return False
    return abs(float(d)) >= float(cfg["effect_size"]["weak_min"])


def domain_verdicts(num_table: list[dict[str, Any]], cat_table: list[dict[str, Any]], cfg: dict[str, Any]) -> dict[str, str]:
    out = {}
    for dom in DOMAINS:
        nums = [r for r in num_table if r["domain"] == dom]
        cats = [r for r in cat_table if r["domain"] == dom]
        if any(_repeatable_numeric(r, cfg) for r in nums):
            out[dom] = "REPEATABLE"
        elif any(_weak_numeric(r, cfg) for r in nums) or any(r.get("notable_gaps") for r in cats):
            out[dom] = "WEAK"
        else:
            out[dom] = "NO STABLE SEPARATION"
    return out


def _arr_from_book(book: dict[str, Any], lo: int, hi: int) -> dict[str, np.ndarray]:
    sl = slice(max(0, lo), hi + 1)
    return {"t": book["t"][sl], "o": book["o"][sl], "h": book["h"][sl], "l": book["l"][sl], "c": book["c"][sl]}


def _bar_key(books: dict[str, dict[str, Any]], t_obs: int) -> int:
    for book in books.values():
        i = idx_at_or_before(book["t"], t_obs)
        if i is not None:
            return int(book["t"][i])
    return int(t_obs)


def observe_at(
    books: dict[str, dict[str, Any]],
    *,
    symbol: str,
    side: str,
    t_obs: int,
    t0: int,
    cfg1: dict[str, Any],
    burst_size: int | None,
    mkt_cache: dict[tuple[int, str], dict[str, Any]] | None = None,
    rel_cache: dict[tuple[int, str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if int(t_obs) > int(t0):
        raise ValueError("post-t0 observation is forbidden")
    book = books.get(symbol)
    if book is None:
        return {"t0": int(t0), "feature_observed_at_max": int(t_obs), "side": side,
                "boundary_motion": {}, "reclaim": {}, "local_structure": {},
                "market_synchrony": {}, "relative_strength": {}}
    i0 = idx_at_or_before(book["t"], t_obs)
    bar_t = _bar_key(books, t_obs)
    if mkt_cache is not None:
        mk = mkt_cache.get((bar_t, side))
        if mk is None:
            mk = market_snapshot(books, t_obs, side, None)
            mkt_cache[(bar_t, side)] = mk
        mkt = mk
    else:
        mkt = market_snapshot(books, t_obs, side, burst_size)
    if rel_cache is not None:
        rk = (bar_t, symbol, side)
        rel = rel_cache.get(rk)
        if rel is None:
            rel = relative_snapshot(books, symbol, side, t_obs)
            rel_cache[rk] = rel
    else:
        rel = relative_snapshot(books, symbol, side, t_obs)
    if i0 is None:
        return {"t0": int(t0), "feature_observed_at_max": int(t_obs), "side": side,
                "boundary_motion": {}, "reclaim": {}, "local_structure": {},
                "market_synchrony": mkt, "relative_strength": rel}
    tail = int(cfg1["band_lookback_bars"]) + 80
    arr = _arr_from_book(book, i0 - tail + 1, i0)
    i_local = len(arr["t"]) - 1
    atr = _finite(book["atr"][i0])
    boundary = build_boundary_motion(arr, i0=i_local, side=side, atr=atr, cfg=cfg1)
    h_max = book["h_max"][max(0, i0 - tail + 1): i0 + 1]
    l_min = book["l_min"][max(0, i0 - tail + 1): i0 + 1]
    t_touch, _q = find_t_touch(arr["t"], arr["c"], h_max, l_min, i0=i_local, side=side, thr=float(cfg1["edge_thr_default"]))
    i_touch = idx_at_or_before(arr["t"], t_touch) if t_touch is not None else None
    reclaim = build_reclaim(arr, i0=i_local, i_touch=i_touch, side=side, h_max=h_max, l_min=l_min, cfg=cfg1)
    structure = build_local_structure(arr, i0=i_local, i_touch=i_touch, side=side, atr=atr)
    return {
        "episode_id": "",
        "symbol": symbol,
        "side": side,
        "premise_direction_sign": 1 if side == "LONG" else -1,
        "t0": int(t0),
        "t_touch": t_touch,
        "feature_observed_at_max": int(t_obs),
        "boundary_motion": boundary,
        "reclaim": reclaim,
        "local_structure": structure,
        "market_synchrony": mkt,
        "relative_strength": rel,
    }


def load_books(start_ms: int, end_ms: int, cfg1: dict[str, Any]) -> dict[str, dict[str, Any]]:
    books: dict[str, dict[str, Any]] = {}
    edge_thr = float(cfg1["edge_thr_default"])
    for sym in list(DEFAULT_SYMBOLS_ORDER):
        fr = load_symbol_3m(sym, start_ms, end_ms)
        if fr is None or getattr(fr, "empty", False) or len(fr) < 200:
            print(f"MP1R skip book {sym}", flush=True)
            continue
        books[sym] = make_book(
            sym, fr, edge_thr=edge_thr,
            atr_n=int(cfg1["atr_lookback_bars"]),
            band_n=int(cfg1["band_lookback_bars"]),
        )
        print(f"MP1R book {sym} n={len(books[sym]['t'])}", flush=True)
    return books


def r2_earliness(
    rows: list[dict[str, Any]],
    books: dict[str, dict[str, Any]],
    cfg: dict[str, Any],
    cfg1: dict[str, Any],
    *,
    t0_numeric: list[dict[str, Any]],
) -> dict[str, Any]:
    grid = [int(x) for x in cfg["earliness_grid_ms"]]
    if any(x > 0 for x in grid):
        raise ValueError("post-t0 grid forbidden")
    by_lag: dict[str, list[dict[str, Any]]] = {EARLY_GRID_LABEL[g]: [] for g in grid}
    mkt_cache: dict[tuple[int, str], dict[str, Any]] = {}
    rel_cache: dict[tuple[int, str, str], dict[str, Any]] = {}
    n = 0
    for r in rows:
        if r.get("path") not in {PRIMARY_A, PRIMARY_B}:
            continue
        t0 = int(r["t0"])
        sym = str(r.get("symbol") or "")
        side = str(r.get("side") or "")
        for lag in grid:
            t_obs = t0 + lag
            label = EARLY_GRID_LABEL[lag]
            if lag == 0:
                feat = dict(r)
                by_lag[label].append(feat)
                continue
            burst = None
            ev = observe_at(
                books, symbol=sym, side=side, t_obs=t_obs, t0=t0, cfg1=cfg1, burst_size=burst,
                mkt_cache=mkt_cache, rel_cache=rel_cache,
            )
            feat = {
                "episode_id": r["episode_id"],
                "symbol": sym,
                "side": side,
                "t0": t0,
                "path": r["path"],
                "native": r["native"],
                "numeric": flatten_numeric(ev),
                "categorical": flatten_categorical(ev),
            }
            by_lag[label].append(feat)
        n += 1
        if n % 2000 == 0:
            print(f"MP1R earliness {n} episodes", flush=True)
    lags = {}
    for label, grp in by_lag.items():
        skip_t0_only = label != "t0"
        table = r1_numeric_table(grp, label_key="path", a=PRIMARY_A, b=PRIMARY_B, cfg=cfg)
        if skip_t0_only:
            table = [r for r in table if not r.get("t0_only")]
        lags[label] = table
        lags[f"{label}_n"] = len(grp)
    first_seen: dict[str, str | None] = {}
    order = ["t0-60m", "t0-30m", "t0-15m", "t0"]
    t0_map = {r["id"]: r for r in t0_numeric}
    for spec in NUMERIC_FIELDS:
        fid = spec["id"]
        first = None
        t0_row = t0_map.get(fid) or {}
        t0_sign = int(t0_row.get("observed_sign") or 0)
        for lab in order:
            rec = next((x for x in lags.get(lab) or [] if x["id"] == fid), None)
            if rec is None or rec.get("cliffs_delta") is None:
                continue
            if abs(float(rec["cliffs_delta"])) < float(cfg["effect_size"]["weak_min"]):
                continue
            if t0_sign and int(rec.get("observed_sign") or 0) != t0_sign:
                continue
            first = lab
            break
        first_seen[fid] = first
    present_by_t0 = [
        fid for fid, lab in first_seen.items()
        if lab is not None
    ]
    present_before = [fid for fid, lab in first_seen.items() if lab in {"t0-60m", "t0-30m", "t0-15m"}]
    return {
        "grid": order,
        "first_small_effect": first_seen,
        "present_by_t0": present_by_t0,
        "present_before_t0": present_before,
        "lags": {k: lags[k] for k in order},
        "lag_n": {lab: lags[f"{lab}_n"] for lab in order},
    }


def _side_stable(stab: dict[str, Any], cfg: dict[str, Any]) -> bool:
    sides = stab.get("side") or {}
    signs = []
    for side in ("LONG", "SHORT"):
        d = (sides.get(side) or {}).get("cliffs_delta")
        if d is None:
            return False
        if abs(float(d)) < float(cfg["effect_size"]["weak_min"]):
            return False
        signs.append(1 if d > 0 else -1)
    return len(set(signs)) == 1


def _period_stable(stab: dict[str, Any], cfg: dict[str, Any]) -> bool:
    ok = 0
    signs = []
    for lab in ("LOW", "MID", "HIGH"):
        row = (stab.get("period") or {}).get(lab) or {}
        d = row.get("cliffs_delta")
        if d is None:
            continue
        if abs(float(d)) >= float(cfg["effect_size"]["weak_min"]):
            ok += 1
            signs.append(1 if d > 0 else -1)
    return ok >= 2 and len(set(signs)) == 1


def _not_one_symbol(stab: dict[str, Any], cfg: dict[str, Any]) -> bool:
    lo = stab.get("leave_top_symbol") or {}
    d = lo.get("cliffs_delta")
    if d is None:
        return False
    return abs(float(d)) >= float(cfg["effect_size"]["weak_min"])


def apply_go(
    *,
    domain: dict[str, str],
    num_table: list[dict[str, Any]],
    r2: dict[str, Any],
    stability: dict[str, dict[str, Any]],
    cfg: dict[str, Any],
) -> dict[str, Any]:
    candidates = [r for r in num_table if _repeatable_numeric(r, cfg)]
    checks = {
        "at_least_one_mp1_domain_repeatable_pit_separation": any(v == "REPEATABLE" for v in domain.values()),
        "premise_path_outcome_separation_is_primary": True,
        "effect_direction_stable_across_long_short_or_explainable_asymmetry": False,
        "signal_present_by_t0_preferably_before": False,
        "not_driven_by_one_symbol_one_period_or_missingness": False,
    }
    passing: list[str] = []
    before = set(r2.get("present_before_t0") or [])
    by_t0 = set(r2.get("present_by_t0") or [])
    for row in candidates:
        fid = row["id"]
        stab = stability.get(fid) or {}
        side_ok = _side_stable(stab, cfg)
        per_ok = _period_stable(stab, cfg)
        sym_ok = _not_one_symbol(stab, cfg)
        present = fid in by_t0 or _weak_numeric(row, cfg)
        if side_ok and per_ok and sym_ok and present:
            passing.append(fid)
    if passing:
        checks["effect_direction_stable_across_long_short_or_explainable_asymmetry"] = True
        checks["not_driven_by_one_symbol_one_period_or_missingness"] = True
        checks["signal_present_by_t0_preferably_before"] = True
    go = all(checks.values())
    if go:
        info, mp2 = "EVIDENCE", "GO"
    else:
        info, mp2 = cfg["otherwise"]["early_premise_information"], cfg["otherwise"]["mp2"]
    return {
        "go": go,
        "checks": checks,
        "passing_fields": passing,
        "prefer_before_t0": [f for f in passing if f in before],
        "early_premise_information": info,
        "mp2": mp2,
        "implement_abc_gate": False,
        "grants_entry_permission": False,
        "live": "DENIED",
    }


def json_safe(x: Any) -> Any:
    if isinstance(x, dict):
        if FORBIDDEN_OUTPUT.intersection(x.keys()):
            raise RuntimeError("MP1R output leaked a forbidden field")
        return {k: json_safe(v) for k, v in x.items()}
    if isinstance(x, list):
        return [json_safe(v) for v in x]
    if isinstance(x, (np.floating, np.integer)):
        return float(x)
    if isinstance(x, np.bool_):
        return bool(x)
    return x


def run_mp1r(*, corpus_dir: str | Path | None = None, out_dir: str | Path, with_earliness: bool = True) -> dict[str, Any]:
    from engine.mr_premise_shadow.mp0_truth import load_mp_program

    prog = load_mp_program()
    if str(prog.get("status") or "") == "CLOSED":
        raise ValueError("MP program CLOSED; MP1R must not be rerun to reopen MP2")
    cfg = load_mp1r_prereg()
    cfg1 = load_mp1_prereg()
    if cfg.get("threshold_search") or cfg.get("combination_search") or cfg.get("machine_learning"):
        raise ValueError("MP1R forbids search / ML")
    print("MP1R loading frozen corpus", flush=True)
    rows = load_joined(corpus_dir)
    primary_rows = [r for r in rows if r.get("path") in {PRIMARY_A, PRIMARY_B}]
    print(f"MP1R joined={len(rows)} primary={len(primary_rows)}", flush=True)
    r1_num = r1_numeric_table(primary_rows, label_key="path", a=PRIMARY_A, b=PRIMARY_B, cfg=cfg)
    r1_cat = r1_categorical_table(primary_rows, label_key="path", a=PRIMARY_A, b=PRIMARY_B, cfg=cfg)
    r1_native = r1_numeric_table(
        [r for r in rows if r.get("native") in {NATIVE_A, NATIVE_B}],
        label_key="native", a=NATIVE_A, b=NATIVE_B, cfg=cfg,
    )
    combo = preregistered_combo_rates(primary_rows)
    domains = domain_verdicts(r1_num, r1_cat, cfg)
    candidates = [r["id"] for r in r1_num if _repeatable_numeric(r, cfg) or _weak_numeric(r, cfg)]
    if not candidates:
        # still inspect the largest |delta| per domain for stability narrative
        by_dom: dict[str, dict[str, Any]] = {}
        for r in r1_num:
            if r.get("cliffs_delta") is None or r.get("unsigned_diagnostic"):
                continue
            cur = by_dom.get(r["domain"])
            if cur is None or abs(r["cliffs_delta"]) > abs(cur["cliffs_delta"]):
                by_dom[r["domain"]] = r
        candidates = [r["id"] for r in by_dom.values()]
    stability = {fid: r3_stability(primary_rows, fid, cfg) for fid in candidates}
    r2: dict[str, Any]
    if with_earliness:
        man = json.loads(MANIFEST.read_text(encoding="utf-8"))
        print("MP1R loading books for earliness", flush=True)
        books = load_books(int(man["span_start_ms"]), int(man["span_end_ms"]), cfg1)
        r2 = r2_earliness(primary_rows, books, cfg, cfg1, t0_numeric=r1_num)
    else:
        r2 = {
            "grid": ["t0"],
            "first_small_effect": {r["id"]: ("t0" if _weak_numeric(r, cfg) else None) for r in r1_num},
            "present_by_t0": [r["id"] for r in r1_num if _weak_numeric(r, cfg)],
            "present_before_t0": [],
            "lags": {"t0": r1_num},
            "skipped": True,
        }
    verdict = apply_go(domain=domains, num_table=r1_num, r2=r2, stability=stability, cfg=cfg)
    counts = {
        "episode_count": len(rows),
        "primary_broken": sum(1 for r in rows if r["path"] == PRIMARY_A),
        "primary_valid": sum(1 for r in rows if r["path"] == PRIMARY_B),
        "primary_mixed": sum(1 for r in rows if r["path"] == "MIXED"),
        "primary_not_evaluable": sum(1 for r in rows if r["path"] == "NOT_EVALUABLE"),
        "native_harmful": sum(1 for r in rows if r["native"] == NATIVE_A),
        "native_beneficial": sum(1 for r in rows if r["native"] == NATIVE_B),
    }
    audit = {
        "jq_step": "MP1R_DIAGNOSTIC",
        "mp1r": "COMPLETE",
        "corpus": str(Path(corpus_dir) if corpus_dir else CORPUS),
        "counts": counts,
        "domain_verdicts": domains,
        "preregistered_combo": combo,
        "early_premise_information": verdict["early_premise_information"],
        "mp2": verdict["mp2"],
        "implement_abc_gate": False,
        "threshold_search": False,
        "combination_search": False,
        "grants_entry_permission": False,
        "live": "DENIED",
        "production_authority": "P0_ONLY",
        "digest": sha_canonical({
            "r1": [(r["id"], r.get("cliffs_delta"), r.get("effect")) for r in r1_num],
            "domains": domains,
            "verdict": verdict["early_premise_information"],
        }),
    }
    outp = Path(out_dir)
    outp.mkdir(parents=True, exist_ok=True)
    payload = {
        "r1_primary_numeric": r1_num,
        "r1_primary_categorical": r1_cat,
        "r1_native_numeric_diagnostic_only": r1_native,
        "r2_earliness": r2,
        "r3_stability": stability,
        "verdict": verdict,
        "audit": audit,
    }
    safe = json_safe(payload)
    (outp / "mp1r_r1_univariate.json").write_text(
        json.dumps({"numeric": safe["r1_primary_numeric"], "categorical": safe["r1_primary_categorical"],
                    "combo": combo, "native_diagnostic_only": safe["r1_native_numeric_diagnostic_only"]},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (outp / "mp1r_r2_earliness.json").write_text(json.dumps(safe["r2_earliness"], ensure_ascii=False, indent=2), encoding="utf-8")
    (outp / "mp1r_r3_stability.json").write_text(json.dumps(safe["r3_stability"], ensure_ascii=False, indent=2), encoding="utf-8")
    (outp / "mp1r_verdict.json").write_text(json.dumps(safe["verdict"], ensure_ascii=False, indent=2), encoding="utf-8")
    (outp / "mp1r_audit.json").write_text(json.dumps(safe["audit"], ensure_ascii=False, indent=2), encoding="utf-8")
    return safe["audit"]
