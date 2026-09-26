"""MP1-C real corpus. Completeness and digests only. No separation. No gates."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.market_judgment_shadow.jq2_real_replay import build_mr_universe
from engine.mr_premise_shadow.mp0_truth import (
    cluster_portfolio_premise_bursts,
    cluster_symbol_premise_episodes,
)
from engine.mr_premise_shadow.mp1_evidence import build_mp1_evidence
from engine.mr_premise_shadow.mp1_outcome import build_mp0_outcome
from engine.mr_premise_shadow.mp1_series import idx_at_or_before, load_mp1_prereg
from engine.three_early_shadow.p36_data import load_symbol_3m

ROOT = Path(__file__).resolve().parents[2]
_MP1C = ROOT / "tests" / "fixtures" / "mr_premise" / "mp1c_preregistration.json"
MANIFEST = ROOT / "analysis" / "market_judgment_jq2a_real_20260912" / "jq2a_episode_manifest.json"


def load_mp1c_prereg(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else _MP1C
    obj = json.loads(p.read_text(encoding="utf-8"))
    if obj.get("grants_entry_permission"):
        raise ValueError("MP1-C must not grant entry")
    if "separation_analysis" not in (obj.get("mp1c_is_not") or []):
        raise ValueError("MP1-C must not do separation")
    return obj


def load_mp1r_prereg() -> dict[str, Any]:
    p = ROOT / "tests" / "fixtures" / "mr_premise" / "mp1r_preregistration.json"
    obj = json.loads(p.read_text(encoding="utf-8"))
    if obj.get("forward_regime_may_be_feature"):
        raise ValueError("forward_regime cannot be a feature")
    if obj.get("threshold_search"):
        raise ValueError("MP1R forbids threshold search")
    if obj.get("combination_search"):
        raise ValueError("MP1R forbids combination search")
    if obj.get("machine_learning"):
        raise ValueError("MP1R forbids machine learning")
    if obj.get("grants_entry_permission"):
        raise ValueError("MP1R must not grant entry")
    return obj


def sha_canonical(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _roll_prev(x: np.ndarray, w: int, fn) -> np.ndarray:
    n = len(x)
    out = np.full(n, np.nan)
    if n <= w:
        return out
    view = np.lib.stride_tricks.sliding_window_view(x, w)
    out[w:] = fn(view[: n - w], axis=1)
    return out


def make_book(symbol: str, frame: Any, *, edge_thr: float, atr_n: int, band_n: int) -> dict[str, Any]:
    t = frame["close_time"].to_numpy().astype(np.int64)
    o = frame["open"].to_numpy().astype(np.float64)
    h = frame["high"].to_numpy().astype(np.float64)
    lo = frame["low"].to_numpy().astype(np.float64)
    c = frame["close"].to_numpy().astype(np.float64)
    h_max = _roll_prev(h, band_n, np.max)
    l_min = _roll_prev(lo, band_n, np.min)
    tr = np.empty(len(c))
    tr[0] = h[0] - lo[0]
    for i in range(1, len(c)):
        tr[i] = max(h[i] - lo[i], abs(h[i] - c[i - 1]), abs(lo[i] - c[i - 1]))
    atr = np.full(len(c), np.nan)
    if len(c) >= atr_n:
        atr[atr_n - 1 :] = np.lib.stride_tricks.sliding_window_view(tr, atr_n).mean(axis=1)
    bars15, bars30, bars60 = 5, 10, 20
    ret = {}
    for name, k in (("15m", bars15), ("30m", bars30), ("60m", bars60)):
        r = np.full(len(c), np.nan)
        if len(c) > k:
            prev = c[:-k]
            now = c[k:]
            r[k:] = np.where(prev != 0, now / prev - 1.0, np.nan)
        ret[name] = r
    on_long = (c <= l_min * (1.0 + edge_thr)) & np.isfinite(l_min)
    on_short = (c >= h_max * (1.0 - edge_thr)) & np.isfinite(h_max)
    return {
        "symbol": symbol, "t": t, "o": o, "h": h, "l": lo, "c": c,
        "h_max": h_max, "l_min": l_min, "atr": atr,
        "on_long": on_long, "on_short": on_short, **{f"ret_{k}": v for k, v in ret.items()},
    }


def _dicts(book: dict[str, Any], lo: int, hi_incl: int) -> list[dict[str, Any]]:
    rows = []
    lo = max(0, lo)
    hi = min(len(book["t"]) - 1, hi_incl)
    for i in range(lo, hi + 1):
        rows.append({
            "close_time_ms": int(book["t"][i]),
            "open": float(book["o"][i]),
            "high": float(book["h"][i]),
            "low": float(book["l"][i]),
            "close": float(book["c"][i]),
            "volume": 1.0,
        })
    return rows


def _finite(x: float) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if v != v:
        return None
    return v


def market_snapshot(books: dict[str, dict[str, Any]], t0: int, side: str, burst_size: int | None) -> dict[str, Any]:
    on_edge = 0
    n_cov = 0
    rets: dict[str, list[float]] = {"15m": [], "30m": [], "60m": []}
    for book in books.values():
        i = idx_at_or_before(book["t"], t0)
        if i is None:
            continue
        n_cov += 1
        flag = bool(book["on_long"][i]) if side == "LONG" else bool(book["on_short"][i])
        if flag:
            on_edge += 1
        for name in rets:
            v = _finite(book[f"ret_{name}"][i])
            if v is not None:
                rets[name].append(v)
    pos = sum(1 for x in rets["30m"] if x > 0)
    neg = sum(1 for x in rets["30m"] if x < 0)
    n_r = max(1, len(rets["30m"]))
    q = "AVAILABLE" if n_cov >= 8 else "PARTIAL" if n_cov >= 3 else "NOT_EVALUABLE"
    return {
        "quality": q,
        "same_direction_edge_count": on_edge,
        "same_direction_edge_ratio": (on_edge / n_cov) if n_cov else None,
        "same_direction_burst_size": burst_size,
        "burst_count_is_index_not_invalidity_threshold": True,
        "isolated_edge": bool(on_edge <= 1 and n_cov >= 2),
        "marketwide_edge_migration": bool(on_edge >= 2),
        "market_median_return_15m": float(np.median(rets["15m"])) if rets["15m"] else None,
        "market_median_return_30m": float(np.median(rets["30m"])) if rets["30m"] else None,
        "market_median_return_60m": float(np.median(rets["60m"])) if rets["60m"] else None,
        "breadth_positive": pos,
        "breadth_negative": neg,
        "market_dispersion": float(np.std(rets["30m"])) if len(rets["30m"]) >= 2 else None,
        "market_directional_coherence": max(pos, neg) / n_r if rets["30m"] else None,
        "cross_section_coverage": n_cov,
        "available_bars": n_cov,
        "required_bars": 8,
    }


def relative_snapshot(books: dict[str, dict[str, Any]], symbol: str, side: str, t0: int) -> dict[str, Any]:
    book = books.get(symbol)
    if book is None:
        return {"quality": "NOT_EVALUABLE", "beta_adjusted_residual_status": "NOT_IN_MP1"}
    i0 = idx_at_or_before(book["t"], t0)
    if i0 is None:
        return {"quality": "NOT_EVALUABLE", "beta_adjusted_residual_status": "NOT_IN_MP1"}
    sign = 1 if side == "LONG" else -1
    own = {k: _finite(book[f"ret_{k}"][i0]) for k in ("15m", "30m", "60m")}
    btc = books.get("BTCUSDT")
    bi = idx_at_or_before(btc["t"], t0) if btc is not None else None
    peer: dict[str, list[float]] = {k: [] for k in own}
    for sym, b in books.items():
        if sym == symbol:
            continue
        ii = idx_at_or_before(b["t"], t0)
        if ii is None:
            continue
        for k in peer:
            v = _finite(b[f"ret_{k}"][ii])
            if v is not None:
                peer[k].append(v)
    have = sum(v is not None for v in own.values())
    q = "AVAILABLE" if have == 3 and bi is not None else "PARTIAL" if have else "NOT_EVALUABLE"
    out: dict[str, Any] = {
        "quality": q,
        "beta_adjusted_residual": None,
        "beta_adjusted_residual_status": "NOT_IN_MP1",
        "benchmarks": ["broad_market_BTC", "peer_pool_median"],
        "mp1_does_not_choose_benchmark": True,
    }
    for k in own:
        sr = own[k]
        br = _finite(btc[f"ret_{k}"][bi]) if btc is not None and bi is not None else None
        pr = float(np.median(peer[k])) if peer[k] else None
        out[f"symbol_return_{k}"] = sr
        out[f"broad_return_{k}"] = br
        out[f"peer_return_{k}"] = pr
        out[f"residual_vs_broad_{k}"] = (sr - br) if sr is not None and br is not None else None
        out[f"residual_vs_peer_{k}"] = (sr - pr) if sr is not None and pr is not None else None
        out[f"direction_normalized_residual_peer_{k}"] = (
            (sr - pr) * sign if sr is not None and pr is not None else None
        )
    return out


def recompute_overall(ev: dict[str, Any]) -> None:
    qualities = [
        (ev.get("boundary_motion") or {}).get("quality"),
        (ev.get("pre_signal_reclaim") or ev.get("reclaim") or {}).get("quality"),
        (ev.get("local_structure") or {}).get("quality"),
        (ev.get("market_synchrony") or {}).get("quality"),
        (ev.get("relative_strength") or {}).get("quality"),
    ]
    dq = ev.setdefault("data_quality", {})
    if all(q == "AVAILABLE" for q in qualities):
        dq["overall"] = "AVAILABLE"
    elif any(q in {"AVAILABLE", "PARTIAL"} for q in qualities):
        dq["overall"] = "PARTIAL"
    else:
        dq["overall"] = "NOT_EVALUABLE"


def build_mp1c_corpus(*, out_dir: str | Path) -> dict[str, Any]:
    cfg_c = load_mp1c_prereg()
    cfg1 = load_mp1_prereg()
    load_mp1r_prereg()
    man = json.loads(MANIFEST.read_text(encoding="utf-8"))
    start_ms = int(man["span_start_ms"])
    end_ms = int(man["span_end_ms"])
    expected = int(cfg_c["input"]["expected_raw_signal_count"])
    symbols = list(DEFAULT_SYMBOLS_ORDER)
    mr_syms = [s for s in symbols if s != "BTCUSDT"]
    print("MP1-C rebuilding frozen kernel universe", flush=True)
    signals = build_mr_universe(mr_syms, start_ms, end_ms)
    raw_n = len(signals)
    print(f"MP1-C raw_signal_count={raw_n} expected={expected}", flush=True)
    episodes = cluster_symbol_premise_episodes(signals)
    bursts = cluster_portfolio_premise_bursts(episodes)
    burst_size = {}
    for b in bursts:
        n = int(b["n_symbols"])
        for eid in b.get("episode_ids") or []:
            burst_size[eid] = n
    print("MP1-C loading books", flush=True)
    books: dict[str, dict[str, Any]] = {}
    edge_thr = float(cfg1["edge_thr_default"])
    for sym in symbols:
        fr = load_symbol_3m(sym, start_ms, end_ms)
        if fr is None or getattr(fr, "empty", False) or len(fr) < 200:
            print(f"MP1-C skip book {sym}", flush=True)
            continue
        books[sym] = make_book(
            sym, fr, edge_thr=edge_thr,
            atr_n=int(cfg1["atr_lookback_bars"]),
            band_n=int(cfg1["band_lookback_bars"]),
        )
        print(f"MP1-C book {sym} n={len(books[sym]['t'])}", flush=True)
    outp = Path(out_dir)
    outp.mkdir(parents=True, exist_ok=True)
    ev_path = outp / "mr_premise_evidence_v1.jsonl"
    oc_path = outp / "mr_premise_outcome_v1.jsonl"
    ep_path = outp / "mr_premise_episode_v1.jsonl"
    tail_n = int(cfg1["band_lookback_bars"]) + 80 + 20
    horizon_ms = int(cfg1["horizon_ms"])
    q_av = q_part = q_ne = 0
    oc_ok = 0
    long_n = short_n = 0
    symbols_used: dict[str, int] = {}
    t_min = None
    t_max = None
    ev_rows = []
    oc_rows = []
    ep_rows = []
    with ev_path.open("w", encoding="utf-8") as evf, oc_path.open("w", encoding="utf-8") as ocf, ep_path.open("w", encoding="utf-8") as epf:
        for n, ep in enumerate(episodes, 1):
            t0 = int(ep["primary_signal_time"])
            sym = str(ep["symbol"])
            side = str(ep["side"]).upper()
            book = books.get(sym)
            i0 = idx_at_or_before(book["t"], t0) if book is not None else None
            if i0 is None:
                ev = {
                    "episode_id": ep["episode_id"], "t0": t0, "t_touch": None,
                    "feature_observed_at_max": t0,
                    "boundary_motion": {"quality": "NOT_EVALUABLE"},
                    "reclaim": {"quality": "NOT_EVALUABLE", "uses_post_t0": False},
                    "pre_signal_reclaim": {"quality": "NOT_EVALUABLE", "uses_post_t0": False},
                    "local_structure": {"quality": "NOT_EVALUABLE"},
                    "market_synchrony": {"quality": "NOT_EVALUABLE"},
                    "relative_strength": {"quality": "NOT_EVALUABLE"},
                    "data_quality": {"overall": "NOT_EVALUABLE", "fill_missing_with_zero": False},
                    "grants_entry_permission": False,
                }
                oc = build_mp0_outcome(
                    episode_id=str(ep["episode_id"]), side=side, t0=t0, bars=[],
                    entry_price=0.0, h_max_4h=None, l_min_4h=None, atr=None,
                    primary_signal=ep.get("primary_signal") or {},
                )
            else:
                if int(book["t"][i0]) > t0:
                    raise RuntimeError("evidence saw a bar after t0")
                ev_bars = _dicts(book, i0 - tail_n + 1, i0)
                ev = build_mp1_evidence(
                    episode_id=str(ep["episode_id"]), symbol=sym, side=side, t0=t0,
                    bars=ev_bars, pool=None, burst_size=burst_size.get(ep["episode_id"]),
                )
                if ev.get("feature_observed_at_max", 0) > t0:
                    raise RuntimeError("PIT leak")
                ev["market_synchrony"] = market_snapshot(books, t0, side, burst_size.get(ep["episode_id"]))
                ev["relative_strength"] = relative_snapshot(books, sym, side, t0)
                ev["pre_signal_reclaim"] = ev.get("reclaim")
                recompute_overall(ev)
                i1 = idx_at_or_before(book["t"], t0 + horizon_ms)
                oc_bars = _dicts(book, i0, i1 if i1 is not None else i0)
                entry = float(book["c"][i0])
                hm = _finite(book["h_max"][i0])
                lm = _finite(book["l_min"][i0])
                atr = _finite(book["atr"][i0])
                sig = dict(ep.get("primary_signal") or {})
                sig.setdefault("entry_price", entry)
                oc = build_mp0_outcome(
                    episode_id=str(ep["episode_id"]), side=side, t0=t0, bars=oc_bars,
                    entry_price=entry, h_max_4h=hm, l_min_4h=lm, atr=atr, primary_signal=sig,
                )
            overall = str((ev.get("data_quality") or {}).get("overall") or "NOT_EVALUABLE")
            if overall == "AVAILABLE":
                q_av += 1
            elif overall == "PARTIAL":
                q_part += 1
            else:
                q_ne += 1
            if str(oc.get("premise_path_outcome") or "") != "NOT_EVALUABLE":
                oc_ok += 1
            if side == "LONG":
                long_n += 1
            else:
                short_n += 1
            symbols_used[sym] = symbols_used.get(sym, 0) + 1
            t_min = t0 if t_min is None else min(t_min, t0)
            t_max = t0 if t_max is None else max(t_max, t0)
            eprow = {
                "episode_id": ep["episode_id"],
                "symbol": sym,
                "direction": side,
                "touch_started_at": ev.get("t_touch"),
                "first_signal_at": t0,
                "native_signal_count": int(ep.get("n_raw_signals") or 1),
                "table": "mr_premise_episode_v1",
                "grants_entry_permission": False,
            }
            evf.write(json.dumps(ev, ensure_ascii=False) + "\n")
            ocf.write(json.dumps(oc, ensure_ascii=False) + "\n")
            epf.write(json.dumps(eprow, ensure_ascii=False) + "\n")
            ev_rows.append((ep["episode_id"], ev.get("t_touch"), overall, (ev.get("boundary_motion") or {}).get("motion_state")))
            oc_rows.append((ep["episode_id"], oc.get("premise_path_outcome"), oc.get("native_strategy_outcome")))
            ep_rows.append((ep["episode_id"], sym, side, t0, int(ep.get("n_raw_signals") or 1)))
            if n % 2000 == 0:
                print(f"MP1-C episodes {n}/{len(episodes)}", flush=True)
    (outp / "portfolio_premise_burst_v1.json").write_text(json.dumps(bursts, ensure_ascii=False), encoding="utf-8")
    by_sym = {}
    for s in signals:
        by_sym[s["symbol"]] = by_sym.get(s["symbol"], 0) + 1
    input_digest = sha_canonical({
        "span_start_ms": start_ms, "span_end_ms": end_ms,
        "raw_signal_count": raw_n, "per_symbol": dict(sorted(by_sym.items())),
        "mr_universe": "FROZEN_KERNEL_ALL_ELIGIBLE_NOT_FILLS_ONLY",
    })
    episode_digest = sha_canonical(ep_rows)
    evidence_digest = sha_canonical(ev_rows)
    outcome_digest = sha_canonical(oc_rows)
    rebuild_digest = sha_canonical({
        "input_digest": input_digest,
        "episode_digest": episode_digest,
        "evidence_digest": evidence_digest,
        "outcome_digest": outcome_digest,
        "mp0": "mp0-20260912",
        "mp1": "mp1-20260912",
        "mp1c": "mp1c-20260912",
    })
    audit = {
        "jq_step": "MP1C_REAL_CORPUS_BUILD",
        "raw_signal_count": raw_n,
        "expected_raw_signal_count": expected,
        "raw_signal_count_match": raw_n == expected,
        "episode_count": len(episodes),
        "duplicate_signal_count": raw_n - len(episodes),
        "burst_count": len(bursts),
        "evidence_complete_count": q_av,
        "evidence_partial_count": q_part,
        "evidence_not_evaluable_count": q_ne,
        "outcome_evaluable_count": oc_ok,
        "LONG_episode_count": long_n,
        "SHORT_episode_count": short_n,
        "symbol_coverage": dict(sorted(symbols_used.items())),
        "date_coverage": {"min_t0_ms": t_min, "max_t0_ms": t_max},
        "rebuild_digest": rebuild_digest,
        "input_digest": input_digest,
        "episode_digest": episode_digest,
        "evidence_digest": evidence_digest,
        "outcome_digest": outcome_digest,
        "mp1r": "NOT-STARTED",
        "mp2": "HOLD",
        "separation_analysis": False,
        "grants_entry_permission": False,
        "live": "DENIED",
        "out_dir": str(outp),
    }
    (outp / "mp1c_audit.json").write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")
    return audit
