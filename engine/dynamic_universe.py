from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass
class DailyUniverseEntry:
    date: str
    rank: int
    coin: str
    score: float
    edge_score: float
    turnover_score: float
    atr_score: float
    omega_score: float
    selected: bool


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, float(x)))


def _safe_last(arr: np.ndarray, idx: int, default: float = 0.0) -> float:
    if idx < 0 or idx >= len(arr):
        return float(default)
    val = arr[idx]
    if isinstance(val, (np.floating, float, int)):
        try:
            fv = float(val)
            if np.isnan(fv):
                return float(default)
            return fv
        except Exception:
            return float(default)
    return float(default)


def _score_snapshot(snapshot: dict[str, Any]) -> tuple[float, dict[str, float]]:
    close = float(snapshot.get("close", 0.0) or 0.0)
    h_max = float(snapshot.get("h_max_4h", 0.0) or 0.0)
    l_min = float(snapshot.get("l_min_4h", 0.0) or 0.0)
    vol_ratio = float(snapshot.get("vol_ratio", 0.0) or 0.0)
    atr_pct = float(snapshot.get("atr_pct", 0.0) or 0.0)
    omega = float(snapshot.get("omega", 0.0) or 0.0)

    edge_score = 0.0
    if close > 0 and h_max > 0 and l_min > 0:
        dist_high = abs(close - h_max) / close
        dist_low = abs(close - l_min) / close
        best_dist = min(dist_high, dist_low)
        edge_score = _clip01(1.0 - min(best_dist / 0.02, 1.0))

    turnover_score = _clip01(vol_ratio / 2.0)

    if atr_pct <= 0:
        atr_score = 0.0
    elif atr_pct < 0.003:
        atr_score = _clip01(atr_pct / 0.003)
    elif atr_pct <= 0.02:
        atr_score = 1.0
    else:
        atr_score = _clip01(1.0 - min((atr_pct - 0.02) / 0.03, 1.0))

    omega_score = 0.0
    if omega > 0:
        omega_score = _clip01(omega / 5.0)

    score = (
        0.35 * edge_score
        + 0.25 * turnover_score
        + 0.20 * atr_score
        + 0.20 * omega_score
    )
    return score, {
        "edge_score": edge_score,
        "turnover_score": turnover_score,
        "atr_score": atr_score,
        "omega_score": omega_score,
    }


def score_snapshot(snapshot: dict[str, Any]) -> tuple[float, dict[str, float]]:
    return _score_snapshot(snapshot)


def build_daily_top_n_universe(
    coin_inputs: dict[str, dict[str, Any]],
    top_n: int,
) -> tuple[dict[str, set[str]], dict[str, list[DailyUniverseEntry]]]:
    snapshots_by_coin: dict[str, dict[str, dict[str, Any]]] = {}
    all_dates: set[str] = set()

    for coin, payload in coin_inputs.items():
        timestamps = np.asarray(payload["timestamps_ms"], dtype=np.int64)
        close = np.asarray(payload["close"], dtype=np.float64)
        h_max = np.asarray(payload["h_max_4h"], dtype=np.float64)
        l_min = np.asarray(payload["l_min_4h"], dtype=np.float64)
        vol_ratio = np.asarray(payload["vol_ratio"], dtype=np.float64)
        omega = np.asarray(payload["omega"], dtype=np.float64)
        atr = np.asarray(payload["atr"], dtype=np.float64)

        coin_daily: dict[str, dict[str, Any]] = {}
        for i in range(len(timestamps)):
            ts = int(timestamps[i])
            date = np.datetime_as_string(np.datetime64(ts, "ms"), unit="D")
            all_dates.add(str(date))
            c_val = _safe_last(close, i)
            atr_val = _safe_last(atr, i)
            coin_daily[str(date)] = {
                "close": c_val,
                "h_max_4h": _safe_last(h_max, i),
                "l_min_4h": _safe_last(l_min, i),
                "vol_ratio": _safe_last(vol_ratio, i),
                "omega": _safe_last(omega, i),
                "atr_pct": (atr_val / c_val) if c_val > 0 and atr_val > 0 else 0.0,
            }
        snapshots_by_coin[coin] = coin_daily

    ordered_dates = sorted(all_dates)
    selected_by_date: dict[str, set[str]] = {}
    diag_by_date: dict[str, list[DailyUniverseEntry]] = {}

    for idx in range(1, len(ordered_dates)):
        trade_date = ordered_dates[idx]
        score_date = ordered_dates[idx - 1]
        ranked: list[DailyUniverseEntry] = []
        for coin, coin_daily in snapshots_by_coin.items():
            snap = coin_daily.get(score_date)
            if not snap:
                continue
            score, parts = _score_snapshot(snap)
            ranked.append(
                DailyUniverseEntry(
                    date=trade_date,
                    rank=0,
                    coin=coin,
                    score=score,
                    edge_score=parts["edge_score"],
                    turnover_score=parts["turnover_score"],
                    atr_score=parts["atr_score"],
                    omega_score=parts["omega_score"],
                    selected=False,
                )
            )
        ranked.sort(key=lambda x: (-x.score, x.coin))
        keep = set()
        for rank, item in enumerate(ranked, start=1):
            item.rank = rank
            item.selected = rank <= int(top_n)
            if item.selected:
                keep.add(item.coin)
        selected_by_date[trade_date] = keep
        diag_by_date[trade_date] = ranked

    return selected_by_date, diag_by_date


def filter_signals_by_daily_universe(
    sig_r: np.ndarray,
    sig_s: np.ndarray,
    timestamps_ms: np.ndarray,
    coin: str,
    selected_by_date: dict[str, set[str]],
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    kept_r: list[int] = []
    kept_s: list[int] = []
    filtered = 0
    passed = 0

    for j in range(len(sig_r)):
        idx = int(sig_r[j])
        if idx < 0 or idx >= len(timestamps_ms):
            continue
        trade_date = str(np.datetime_as_string(np.datetime64(int(timestamps_ms[idx]), "ms"), unit="D"))
        allowed = selected_by_date.get(trade_date)
        if allowed is None:
            filtered += 1
            continue
        if coin in allowed:
            kept_r.append(idx)
            kept_s.append(int(sig_s[j]))
            passed += 1
        else:
            filtered += 1

    diag = {
        "input_signals": int(len(sig_r)),
        "kept_signals": int(passed),
        "universe_filtered": int(filtered),
    }
    return np.asarray(kept_r, dtype=np.int64), np.asarray(kept_s, dtype=np.int64), diag
