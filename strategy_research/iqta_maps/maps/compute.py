"""Real 3m / live-snapshot maps. Missing coverage stays missing — never zero-filled."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from strategy_research.iqta_maps.kline import (
    BAR_3M_MS,
    bar_at_or_after,
    cn_day_id,
    cn_day_iso,
    load_3m_range,
    parquet_span,
)
from strategy_research.iqta_maps.live_reads import load_orthogonal, load_price_history, resample_price_to_3m

LOOKBACK_7D_MS = 7 * 86_400_000
LOOKBACK_VOL_MS = 32 * 86_400_000
SERIES_BARS = 160
MIN_CORR_N = 8
ROLL_CORR = 40


def maps_missing(reason: str) -> dict[str, Any]:
    block = {"status": "MISSING", "value": None, "missing_reason": reason}
    return {
        "btc_resonance": dict(block),
        "volume_push": dict(block),
        "vp_response": dict(block),
        "cn_change": dict(block),
        "prev_day_change": dict(block),
        "horizon_7d": dict(block),
        "horizon_30d": dict(block),
        "series": {"points": [], "live_points": [], "missing_reason": reason, "bar_ms": BAR_3M_MS},
    }


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    n = min(len(xs), len(ys))
    if n < MIN_CORR_N:
        return None
    xs = xs[:n]
    ys = ys[:n]
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = sum((x - mx) ** 2 for x in xs)
    dy = sum((y - my) ** 2 for y in ys)
    if dx <= 0 or dy <= 0:
        return None
    return num / ((dx ** 0.5) * (dy ** 0.5))


def _returns(closes: list[float]) -> list[float]:
    out: list[float] = []
    prev = None
    for c in closes:
        if prev and prev > 0 and c > 0:
            out.append((c - prev) / prev)
        prev = c
    return out


def _median(vals: list[float]) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    mid = len(s) // 2
    if len(s) % 2:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2.0


def _pct(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or a == 0:
        return None
    return (b - a) / a * 100.0


def _align_returns(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> tuple[list[float], list[float]]:
    mb = {int(x["timestamp"]): float(x["close"]) for x in b}
    xs: list[float] = []
    ys: list[float] = []
    prev_a = None
    prev_b = None
    for row in a:
        t = int(row["timestamp"])
        if t not in mb:
            continue
        ca = float(row["close"])
        cb = float(mb[t])
        if prev_a and prev_b and prev_a > 0 and prev_b > 0:
            xs.append((ca - prev_a) / prev_a)
            ys.append((cb - prev_b) / prev_b)
        prev_a, prev_b = ca, cb
    return xs, ys


def _daily_volumes(bars: list[dict[str, Any]]) -> dict[int, float]:
    by_day: dict[int, float] = {}
    for row in bars:
        did = cn_day_id(int(row["timestamp"]))
        by_day[did] = by_day.get(did, 0.0) + float(row.get("volume") or 0.0)
    return by_day


def _vol_z(vols: list[float]) -> list[float | None]:
    if len(vols) < 8:
        return [None] * len(vols)
    mu = sum(vols) / len(vols)
    var = sum((v - mu) ** 2 for v in vols) / len(vols)
    sd = var ** 0.5
    if sd <= 0:
        return [None] * len(vols)
    return [(v - mu) / sd for v in vols]


def _live_beta_corr(ortho: dict[str, Any], symbol: str) -> dict[str, Any]:
    beta = ortho.get("beta") if isinstance(ortho.get("beta"), dict) else {}
    btc = beta.get("btc") if isinstance(beta.get("btc"), list) else []
    coins = beta.get("coins") if isinstance(beta.get("coins"), dict) else {}
    series = coins.get(symbol)
    if not isinstance(series, list) or not btc:
        return {
            "status": "MISSING",
            "value": None,
            "n": 0,
            "missing_reason": "orthogonal_state.beta missing overlapping series",
            "source": "orthogonal_state.json beta",
            "as_of_ms": beta.get("last_btc_ts"),
        }
    xs = [float(x) for x in series if isinstance(x, (int, float))]
    ys = [float(x) for x in btc if isinstance(x, (int, float))]
    n = min(len(xs), len(ys))
    corr = _pearson(xs[-n:], ys[-n:]) if n else None
    if corr is None:
        return {
            "status": "MISSING",
            "value": None,
            "n": n,
            "missing_reason": f"beta series too short n={n}",
            "source": "orthogonal_state.json beta",
            "as_of_ms": beta.get("last_btc_ts"),
        }
    return {
        "status": "OK",
        "value": round(corr, 4),
        "n": n,
        "missing_reason": None,
        "source": "orthogonal_state.json beta (live 3m return window)",
        "as_of_ms": beta.get("last_btc_ts"),
    }


def compute_symbol_maps(
    symbol: str,
    *,
    start_ms: int,
    end_ms: int,
    live_price: float | None,
    price_history: list[tuple[int, float]],
    btc_history: list[tuple[int, float]],
    btc_bars_7d: list[dict[str, Any]],
    ortho: dict[str, Any],
    data_root: Path | None,
) -> dict[str, Any]:
    span = parquet_span(symbol, data_root=data_root)
    missing: list[str] = []
    if not span.get("exists"):
        missing.append("parquet_3m")

    day_open_bar = bar_at_or_after(symbol, start_ms, data_root=data_root) if span.get("exists") else None
    day_open = float(day_open_bar["open"]) if day_open_bar else None
    cn_pct = _pct(day_open, live_price)
    kline_max = span.get("max_ms")
    kline_covers_intraday = bool(kline_max and kline_max >= min(end_ms, start_ms + BAR_3M_MS))
    # Today's 3m volume exists only if parquet has bars after the first day bar.
    kline_has_today_volume = bool(kline_max and kline_max > start_ms)

    cn_change = {
        "status": "OK" if cn_pct is not None else "MISSING",
        "value": round(cn_pct, 4) if cn_pct is not None else None,
        "day_open": day_open,
        "live_price": live_price,
        "source": "parquet 3m day_open + state.json agents.price",
        "missing_reason": None if cn_pct is not None else (
            "missing parquet day_open" if day_open is None else "missing live price"
        ),
    }

    live_res = _live_beta_corr(ortho, symbol)
    corr_7d = None
    n_7d = 0
    if span.get("exists") and btc_bars_7d:
        look_start = max(0, (kline_max or start_ms) - LOOKBACK_7D_MS)
        alt_7d = load_3m_range(symbol, look_start, int(kline_max or start_ms), data_root=data_root)
        xs, ys = _align_returns(alt_7d, btc_bars_7d)
        n_7d = len(xs)
        corr_7d = _pearson(xs, ys)

    if live_res.get("status") == "OK":
        resonance = {
            "status": "OK",
            "value": live_res.get("value"),
            "corr_live_2h": live_res.get("value"),
            "corr_7d": round(corr_7d, 4) if corr_7d is not None else None,
            "n_live": live_res.get("n"),
            "n_7d": n_7d,
            "as_of_ms": live_res.get("as_of_ms") or kline_max,
            "source": live_res.get("source"),
            "parquet_source": "data/*_futures_3m_4y.parquet" if corr_7d is not None else None,
            "missing_reason": None,
        }
    elif corr_7d is not None:
        resonance = {
            "status": "PARTIAL",
            "value": round(corr_7d, 4),
            "corr_live_2h": None,
            "corr_7d": round(corr_7d, 4),
            "n_live": live_res.get("n") or 0,
            "n_7d": n_7d,
            "as_of_ms": kline_max,
            "source": "parquet_3m 7d returns vs BTC",
            "missing_reason": str(live_res.get("missing_reason") or "live beta missing; using 7d parquet"),
        }
    else:
        resonance = {
            "status": "MISSING",
            "value": None,
            "corr_live_2h": None,
            "corr_7d": None,
            "n_live": live_res.get("n") or 0,
            "n_7d": n_7d,
            "as_of_ms": kline_max,
            "source": None,
            "missing_reason": "; ".join(
                x for x in (live_res.get("missing_reason"), "parquet 7d corr unavailable" if not span.get("exists") else None) if x
            ) or "insufficient overlap vs BTC",
        }

    volume_push: dict[str, Any]
    vp_response: dict[str, Any]
    series_points: list[dict[str, Any]] = []
    spark_7d: list[float] = []
    prev_day_change: dict[str, Any] = {
        "status": "MISSING",
        "value": None,
        "missing_reason": "parquet_3m missing",
        "source": None,
    }
    horizon_7d: dict[str, Any] = dict(prev_day_change)
    horizon_30d: dict[str, Any] = dict(prev_day_change)
    if span.get("exists") and kline_max:
        vol_end = int(kline_max)
        vol_start = max(0, vol_end - LOOKBACK_VOL_MS)
        bars = load_3m_range(symbol, vol_start, vol_end, data_root=data_root)
        by_day = _daily_volumes(bars)
        days_sorted = sorted(by_day)
        last_complete = None
        for did in reversed(days_sorted):
            # Exclude research-day id if parquet only has the opening bar.
            if not kline_has_today_volume and did >= cn_day_id(start_ms):
                continue
            last_complete = did
            break
        prior = [by_day[d] for d in days_sorted if last_complete is not None and d < last_complete][-20:]
        med = _median(prior)
        last_vol = by_day.get(last_complete) if last_complete is not None else None
        ratio = (last_vol / med) if (last_vol is not None and med and med > 0) else None
        as_of_day = cn_day_iso(last_complete) if last_complete is not None else None
        volume_push = {
            "status": "OK" if ratio is not None and kline_has_today_volume else ("KLINE_LAG" if ratio is not None else "MISSING"),
            "value": round(ratio, 4) if ratio is not None else None,
            "last_complete_volume": last_vol,
            "median_20d": med,
            "as_of_day": as_of_day,
            "kline_max_ms": kline_max,
            "source": span.get("path"),
            "missing_reason": None
            if ratio is not None
            else "need 20 complete CN days of parquet volume",
            "note": None
            if kline_has_today_volume
            else "研究日盘中 3m 量能未入库；比值用最近完整日，不是今日盘中量能。",
        }

        last_day_bars = [
            r for r in bars if last_complete is not None and cn_day_id(int(r["timestamp"])) == last_complete
        ]
        closes = [float(r["close"]) for r in last_day_bars]
        vols = [float(r.get("volume") or 0.0) for r in last_day_bars]
        rets = _returns(closes)
        z = _vol_z(vols)
        # align ret[i] with vol_z[i+1] (ret from close i-1 -> i)
        pairs_r: list[float] = []
        pairs_z: list[float] = []
        for i, r in enumerate(rets):
            zi = z[i + 1] if i + 1 < len(z) else None
            if zi is None:
                continue
            pairs_r.append(r)
            pairs_z.append(zi)
        vp = _pearson(pairs_r, pairs_z)
        vp_response = {
            "status": "OK" if vp is not None and kline_has_today_volume else ("KLINE_LAG" if vp is not None else "MISSING"),
            "value": round(vp, 4) if vp is not None else None,
            "n": len(pairs_r),
            "as_of_day": as_of_day,
            "source": span.get("path"),
            "missing_reason": None if vp is not None else "last complete day too short for volume-price corr",
            "note": None
            if kline_has_today_volume
            else "量价响应按最近完整日 3m 计算，不是研究日盘中。",
        }

        last_close_by_day: dict[int, float] = {}
        for row in bars:
            last_close_by_day[cn_day_id(int(row["timestamp"]))] = float(row["close"])
        complete_closes = {
            did: last_close_by_day[did]
            for did in last_close_by_day
            if last_complete is not None and did <= last_complete
        }
        for did in sorted(complete_closes)[-7:]:
            spark_7d.append(complete_closes[did])

        yday_id = cn_day_id(start_ms) - 1 if start_ms else None
        yday_bars = [r for r in bars if yday_id is not None and cn_day_id(int(r["timestamp"])) == yday_id]
        if yday_bars:
            yo = float(yday_bars[0]["open"])
            yc = float(yday_bars[-1]["close"])
            yp = _pct(yo, yc)
            prev_day_change = {
                "status": "OK" if yp is not None else "MISSING",
                "value": round(yp, 4) if yp is not None else None,
                "day_open": yo,
                "day_close": yc,
                "as_of_day": cn_day_iso(yday_id),
                "source": span.get("path"),
                "missing_reason": None if yp is not None else "yesterday open/close invalid",
            }

        def _horizon(n_days: int) -> dict[str, Any]:
            ids = sorted(complete_closes)
            if not ids:
                return {"status": "MISSING", "value": None, "missing_reason": "no daily closes"}
            last_id = ids[-1]
            target = last_id - n_days
            prev_c = complete_closes.get(target)
            used = target
            if prev_c is None:
                older = [i for i in ids if i <= target]
                if older:
                    used = older[-1]
                    prev_c = complete_closes[used]
            last_c = complete_closes[last_id]
            pct = _pct(prev_c, last_c) if prev_c is not None else None
            return {
                "status": "OK" if pct is not None else "MISSING",
                "value": round(pct, 4) if pct is not None else None,
                "from_day": cn_day_iso(used) if prev_c is not None else None,
                "as_of_day": cn_day_iso(last_id),
                "source": span.get("path"),
                "note": "按日收盘，截至最近完整K线日，不是研究日盘中。",
                "missing_reason": None if pct is not None else f"need {n_days}d of daily closes",
            }

        horizon_7d = _horizon(7)
        horizon_30d = _horizon(30)

        tail = bars[-SERIES_BARS:] if bars else []
        btc_by_t = {int(x["timestamp"]): float(x["close"]) for x in btc_bars_7d} if btc_bars_7d else {}
        z_all = _vol_z([float(r.get("volume") or 0.0) for r in tail])
        prev_c = None
        prev_b = None
        for i, row in enumerate(tail):
            t = int(row["timestamp"])
            c = float(row["close"])
            btc_c = btc_by_t.get(t)
            ret = ((c - prev_c) / prev_c) if prev_c else None
            btc_ret = ((btc_c - prev_b) / prev_b) if (prev_b and btc_c) else None
            series_points.append(
                {
                    "t": t,
                    "close": c,
                    "vol": float(row.get("volume") or 0.0),
                    "vol_z": z_all[i],
                    "btc_close": btc_c,
                    "ret": ret,
                    "btc_ret": btc_ret,
                }
            )
            prev_c = c
            if btc_c:
                prev_b = btc_c
        for i, pt in enumerate(series_points):
            lo = max(0, i - ROLL_CORR + 1)
            xs: list[float] = []
            ys: list[float] = []
            for j in range(lo, i + 1):
                r0 = series_points[j].get("ret")
                r1 = series_points[j].get("btc_ret")
                if r0 is None or r1 is None:
                    continue
                xs.append(float(r0))
                ys.append(float(r1))
            pt["corr_40"] = None if len(xs) < MIN_CORR_N else _pearson(xs, ys)
    else:
        volume_push = {
            "status": "MISSING",
            "value": None,
            "missing_reason": "parquet_3m missing",
            "source": None,
        }
        vp_response = {
            "status": "MISSING",
            "value": None,
            "missing_reason": "parquet_3m missing",
            "source": None,
        }

    live_pts = resample_price_to_3m(price_history) if price_history else []
    btc_live = {p["t"]: p["close"] for p in resample_price_to_3m(btc_history)} if btc_history else {}
    live_points = []
    for p in live_pts:
        if start_ms and p["t"] < start_ms:
            continue
        if end_ms and p["t"] > end_ms:
            continue
        live_points.append({"t": p["t"], "close": p["close"], "btc_close": btc_live.get(p["t"])})

    quality_bits = [resonance["status"], volume_push["status"], vp_response["status"], cn_change["status"]]
    if all(s == "MISSING" for s in quality_bits) and not live_points:
        quality = "MISSING"
    elif any(s in ("KLINE_LAG", "PARTIAL") for s in quality_bits) or (not kline_has_today_volume):
        quality = "PARTIAL"
    elif any(s == "MISSING" for s in quality_bits):
        quality = "PARTIAL"
    else:
        quality = "OK"

    return {
        "btc_resonance": resonance,
        "volume_push": volume_push,
        "vp_response": vp_response,
        "cn_change": cn_change,
        "prev_day_change": prev_day_change,
        "horizon_7d": horizon_7d,
        "horizon_30d": horizon_30d,
        "kline": {
            "exists": bool(span.get("exists")),
            "path": span.get("path"),
            "min_ms": span.get("min_ms"),
            "max_ms": span.get("max_ms"),
            "covers_intraday_volume": kline_has_today_volume,
            "covers_intraday_bars": kline_covers_intraday,
        },
        "spark_7d": spark_7d,
        "quality": quality,
        "missing_reasons": missing,
        "series": {
            "bar_ms": BAR_3M_MS,
            "points": series_points,
            "points_source": span.get("path"),
            "live_points": live_points[-SERIES_BARS:],
            "live_source": "state.json price_history resampled 3m (price only, no volume)",
            "missing_reason": None if (series_points or live_points) else "no series",
        },
    }


def compute_universe_maps(
    symbols: list[str],
    *,
    start_ms: int,
    end_ms: int,
    state_dir: Path,
    data_root: Path | None = None,
    agents: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    from strategy_research.iqta_maps.live_reads import load_agents

    agents = agents if agents is not None else load_agents(state_dir)
    hist = load_price_history(state_dir)
    ortho = load_orthogonal(state_dir)
    btc_span = parquet_span("BTCUSDT", data_root=data_root)
    btc_max = int(btc_span.get("max_ms") or start_ms)
    btc_7d = load_3m_range("BTCUSDT", max(0, btc_max - LOOKBACK_7D_MS), btc_max, data_root=data_root) if btc_span.get("exists") else []
    btc_hist = hist.get("BTCUSDT") or []
    out: dict[str, dict[str, Any]] = {}
    for sym in symbols:
        ag = agents.get(sym) or {}
        live_px = ag.get("price")
        try:
            live_px_f = float(live_px) if live_px is not None else None
        except (TypeError, ValueError):
            live_px_f = None
        out[sym] = compute_symbol_maps(
            sym,
            start_ms=start_ms,
            end_ms=end_ms,
            live_price=live_px_f,
            price_history=hist.get(sym) or [],
            btc_history=btc_hist,
            btc_bars_7d=btc_7d,
            ortho=ortho,
            data_root=data_root,
        )
    return out
