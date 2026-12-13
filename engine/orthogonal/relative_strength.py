"""Relative-strength shadow versus BTC.

Four separate readings. Insufficient samples stay UNKNOWN (None), never zero.
This module does not grant opens, change Omega, change leverage, or close positions.
MR does not read it. A higher rank does not exit an existing position.
"""
from __future__ import annotations

import json
import math
import threading
from collections import deque
from pathlib import Path
from typing import Any

from engine.orthogonal.constants import is_btc_symbol

BAR_MS = 180_000
BARS_15M = 5
BARS_1H = 20
BARS_4H = 80
MIN_BETA_N = 8
MIN_EPISODES = 3
DEADZONE = 0.001
_KEEP_BARS = 160
_KEEP_EPISODES = 40

UNKNOWN = "UNKNOWN"
STRONG = "STRONG"
WEAK = "WEAK"
NEUTRAL = "NEUTRAL"
CONFLICT = "CONFLICT_OR_UNKNOWN"

BUILDING = "BUILDING"
PERSISTENT = "PERSISTENT"
FADING = "FADING"
DEEPENING = "DEEPENING"

PRIORITY = "PRIORITY"
UNCHANGED = "UNCHANGED"
DEFER = "DEFER"
NO_PRIORITY = "NO_PRIORITY"

_LOCK = threading.Lock()
_BTC: deque[tuple[int, float]] = deque(maxlen=_KEEP_BARS)
_COINS: dict[str, deque[tuple[int, float]]] = {}
_EPISODES: dict[str, deque[dict[str, float]]] = {}
_LAST_EPISODE_TS: dict[str, int] = {}


def reset_for_tests() -> None:
    with _LOCK:
        _BTC.clear()
        _COINS.clear()
        _EPISODES.clear()
        _LAST_EPISODE_TS.clear()


def to_persist() -> dict[str, Any]:
    """Serialize the rolling inputs so a process restart does not erase rank."""
    with _LOCK:
        return {
            "version": 1,
            "btc": [[int(ts), float(px)] for ts, px in _BTC],
            "coins": {
                str(symbol): [[int(ts), float(px)] for ts, px in rows]
                for symbol, rows in _COINS.items()
            },
            "episodes": {
                str(symbol): [dict(row) for row in rows]
                for symbol, rows in _EPISODES.items()
            },
            "last_episode_ts": {
                str(symbol): int(ts) for symbol, ts in _LAST_EPISODE_TS.items()
            },
        }


def load_persist(raw: dict[str, Any] | None) -> None:
    """Restore only valid, ordered observations; malformed state stays UNKNOWN."""
    data = raw if isinstance(raw, dict) else {}

    def _bars(values: Any) -> deque[tuple[int, float]]:
        out: deque[tuple[int, float]] = deque(maxlen=_KEEP_BARS)
        last = 0
        for item in values if isinstance(values, list) else []:
            try:
                ts, px = int(item[0]), float(item[1])
            except (IndexError, TypeError, ValueError):
                continue
            if ts <= last or ts <= 0 or px <= 0 or not math.isfinite(px):
                continue
            out.append((ts, px))
            last = ts
        return out

    with _LOCK:
        _BTC.clear()
        _BTC.extend(_bars(data.get("btc")))
        _COINS.clear()
        for symbol, values in (data.get("coins") or {}).items():
            rows = _bars(values)
            if rows:
                _COINS[str(symbol).upper()] = rows
        _EPISODES.clear()
        for symbol, values in (data.get("episodes") or {}).items():
            rows: deque[dict[str, float]] = deque(maxlen=_KEEP_EPISODES)
            for item in values if isinstance(values, list) else []:
                try:
                    row = {
                        "btc": float(item["btc"]),
                        "coin": float(item["coin"]),
                        "ts": float(item["ts"]),
                    }
                except (KeyError, TypeError, ValueError):
                    continue
                if all(math.isfinite(v) for v in row.values()) and row["ts"] > 0:
                    rows.append(row)
            if rows:
                _EPISODES[str(symbol).upper()] = rows
        _LAST_EPISODE_TS.clear()
        for symbol, value in (data.get("last_episode_ts") or {}).items():
            try:
                ts = int(value)
            except (TypeError, ValueError):
                continue
            if ts > 0:
                _LAST_EPISODE_TS[str(symbol).upper()] = ts


def open_filter(symbol: str, side: str, *, enabled: bool = False) -> tuple[bool, str]:
    """Veto direction/relative-strength mismatches without ever granting an open."""
    if not enabled:
        return True, "RS_FILTER_DISABLED"
    snap = snapshot(symbol)
    priority = trend_priority(str(snap.get("portrait") or UNKNOWN), side)
    if priority == DEFER:
        return False, (
            f"RELATIVE_STRENGTH_DEFER(side={str(side or '').upper()},"
            f"portrait={snap.get('portrait')},rel_1h={snap.get('rel_1h')},"
            f"rel_4h={snap.get('rel_4h')})"
        )
    return True, f"RS_{priority}"


def seed_history(symbol: str, bars: list[tuple[int, float]]) -> int:
    """Seed closed 3m bars from startup history without emitting shadow rows."""
    sym = str(symbol or "").upper().strip()
    if not sym:
        return 0
    cleaned: deque[tuple[int, float]] = deque(maxlen=_KEEP_BARS)
    last = 0
    for raw_ts, raw_px in sorted(bars, key=lambda item: int(item[0] or 0)):
        try:
            ts, px = int(raw_ts), float(raw_px)
        except (TypeError, ValueError):
            continue
        if ts <= last or ts <= 0 or px <= 0 or not math.isfinite(px):
            continue
        cleaned.append((ts, px))
        last = ts
    if not cleaned:
        return 0
    with _LOCK:
        if is_btc_symbol(sym):
            _BTC.clear()
            _BTC.extend(cleaned)
        else:
            _COINS[sym] = cleaned
            _EPISODES.pop(sym, None)
            _LAST_EPISODE_TS.pop(sym, None)
            btc_px = _map_of(_BTC)
            # Rebuild non-overlapping 1h behavior episodes from the retained
            # startup window; rates remain UNKNOWN if BTC was not seeded yet.
            for _ in range(max(1, len(cleaned) // BARS_1H)):
                before = int(_LAST_EPISODE_TS.get(sym, 0) or 0)
                _maybe_episode(sym, cleaned, btc_px)
                if int(_LAST_EPISODE_TS.get(sym, 0) or 0) == before:
                    break
    return len(cleaned)


def estimate_beta(btc_rets: list[float], coin_rets: list[float]) -> float | None:
    """Beta of coin on BTC. None when the sample is short or the BTC variance is unusable."""
    n = min(len(btc_rets), len(coin_rets))
    if n < MIN_BETA_N:
        return None
    xs = [float(x) for x in btc_rets[-n:]]
    ys = [float(y) for y in coin_rets[-n:]]
    mx = sum(xs) / n
    my = sum(ys) / n
    vxx = sum((a - mx) ** 2 for a in xs)
    if vxx <= 1e-18 or not math.isfinite(vxx):
        return None
    vxy = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    beta = vxy / vxx
    if not math.isfinite(beta):
        return None
    return float(beta)


def trend_priority(portrait: str, side: str) -> str:
    """Sort label only. Callers must not treat this as an open grant or an exit."""
    picture = str(portrait or UNKNOWN).upper()
    want = str(side or "").upper()
    if picture in {CONFLICT, UNKNOWN, ""}:
        return NO_PRIORITY
    if picture == NEUTRAL:
        return UNCHANGED
    if want == "LONG" and picture == STRONG:
        return PRIORITY
    if want == "LONG" and picture == WEAK:
        return DEFER
    if want == "SHORT" and picture == WEAK:
        return PRIORITY
    if want == "SHORT" and picture == STRONG:
        return DEFER
    return NO_PRIORITY


def _finite(v: float | None) -> float | None:
    if v is None:
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x):
        return None
    return x


def _map_of(rows: deque[tuple[int, float]]) -> dict[int, float]:
    return {int(ts): float(px) for ts, px in rows if int(ts) > 0 and float(px) > 0}


def _window_return(rows: deque[tuple[int, float]], bars: int, other: dict[int, float] | None = None) -> float | None:
    if len(rows) < bars + 1:
        return None
    start_ts, start_px = rows[-(bars + 1)]
    end_ts, end_px = rows[-1]
    if int(end_ts) - int(start_ts) != bars * BAR_MS:
        return None
    if float(start_px) <= 0 or float(end_px) <= 0:
        return None
    if other is not None:
        if int(start_ts) not in other or int(end_ts) not in other:
            return None
    return float(end_px) / float(start_px) - 1.0


def _paired_returns_before(coin: deque[tuple[int, float]], btc_px: dict[int, float], start_ts: int) -> tuple[list[float], list[float]]:
    btc_rets: list[float] = []
    coin_rets: list[float] = []
    prev_ts = 0
    prev_px = 0.0
    for ts, px in coin:
        ts_i = int(ts)
        if prev_ts and ts_i - prev_ts == BAR_MS and ts_i <= int(start_ts):
            b0 = btc_px.get(prev_ts)
            b1 = btc_px.get(ts_i)
            if b0 and b1 and prev_px > 0 and float(px) > 0 and b0 > 0 and b1 > 0:
                btc_rets.append(float(b1) / float(b0) - 1.0)
                coin_rets.append(float(px) / float(prev_px) - 1.0)
        prev_ts = ts_i
        prev_px = float(px)
    return btc_rets, coin_rets


def _change(rel_15: float | None, rel_1h: float | None, coin_ret_15: float | None) -> str:
    if rel_15 is None or rel_1h is None or coin_ret_15 is None:
        return UNKNOWN
    if coin_ret_15 > 0 and rel_15 < rel_1h:
        return FADING
    if rel_15 < 0 and rel_1h < 0 and rel_15 < rel_1h:
        return DEEPENING
    if rel_15 > rel_1h and rel_15 > 0:
        return BUILDING
    if (rel_15 > 0 and rel_1h > 0) or (rel_15 < 0 and rel_1h < 0):
        return PERSISTENT
    return NEUTRAL


def _portrait(rel_1h: float | None, rel_4h: float | None) -> str:
    if rel_1h is None or rel_4h is None:
        return CONFLICT
    up_1 = rel_1h > DEADZONE
    up_4 = rel_4h > DEADZONE
    dn_1 = rel_1h < -DEADZONE
    dn_4 = rel_4h < -DEADZONE
    if up_1 and up_4:
        return STRONG
    if dn_1 and dn_4:
        return WEAK
    if (not up_1 and not dn_1) and (not up_4 and not dn_4):
        return NEUTRAL
    return CONFLICT


def _rate(hits: int, n: int) -> float | None:
    if n < MIN_EPISODES:
        return None
    return float(hits) / float(n)


def _episode_stats(symbol: str) -> dict[str, Any]:
    rows = list(_EPISODES.get(symbol) or [])
    up = [r for r in rows if float(r["btc"]) > DEADZONE]
    down = [r for r in rows if float(r["btc"]) < -DEADZONE]
    up_lead = sum(1 for r in up if float(r["coin"]) > float(r["btc"]))
    down_resilient = sum(1 for r in down if float(r["coin"]) > float(r["btc"]))
    down_amplified = sum(1 for r in down if float(r["coin"]) < float(r["btc"]))
    up_lag = sum(1 for r in up if float(r["coin"]) < float(r["btc"]))
    return {
        "up_events": len(up),
        "up_lead_rate": _rate(up_lead, len(up)),
        "up_lag_rate": _rate(up_lag, len(up)),
        "down_events": len(down),
        "down_resilient_rate": _rate(down_resilient, len(down)),
        "down_amplified_rate": _rate(down_amplified, len(down)),
    }


def _maybe_episode(symbol: str, coin: deque[tuple[int, float]], btc_px: dict[int, float]) -> None:
    if len(coin) < BARS_1H + 1:
        return
    end_ts = int(coin[-1][0])
    prev = int(_LAST_EPISODE_TS.get(symbol, 0) or 0)
    if prev and end_ts - prev < BARS_1H * BAR_MS:
        return
    start_ts = int(coin[-(BARS_1H + 1)][0])
    if end_ts - start_ts != BARS_1H * BAR_MS:
        return
    c0 = float(coin[-(BARS_1H + 1)][1])
    c1 = float(coin[-1][1])
    b0 = btc_px.get(start_ts)
    b1 = btc_px.get(end_ts)
    if not b0 or not b1 or c0 <= 0 or c1 <= 0:
        return
    coin_ret = c1 / c0 - 1.0
    btc_ret = float(b1) / float(b0) - 1.0
    if abs(btc_ret) <= DEADZONE:
        _LAST_EPISODE_TS[symbol] = end_ts
        return
    buf = _EPISODES.get(symbol)
    if buf is None:
        buf = deque(maxlen=_KEEP_EPISODES)
        _EPISODES[symbol] = buf
    buf.append({"btc": float(btc_ret), "coin": float(coin_ret), "ts": float(end_ts)})
    _LAST_EPISODE_TS[symbol] = end_ts


def snapshot(symbol: str) -> dict[str, Any]:
    """Current four readings. Numeric fields are None when UNKNOWN."""
    sym = str(symbol or "").upper()
    coin = _COINS.get(sym) or deque()
    btc_px = _map_of(_BTC)
    rel: dict[str, float | None] = {}
    coin_rets: dict[str, float | None] = {}
    for name, bars in (("15m", BARS_15M), ("1h", BARS_1H), ("4h", BARS_4H)):
        coin_ret = _window_return(coin, bars, btc_px)
        coin_rets[name] = coin_ret
        if coin_ret is None or len(coin) < bars + 1:
            rel[name] = None
            continue
        start_ts = int(coin[-(bars + 1)][0])
        end_ts = int(coin[-1][0])
        b0 = btc_px.get(start_ts)
        b1 = btc_px.get(end_ts)
        if not b0 or not b1:
            rel[name] = None
            continue
        btc_ret = float(b1) / float(b0) - 1.0
        rel[name] = float(coin_ret) - btc_ret

    residual = None
    beta = None
    beta_status = UNKNOWN
    if len(coin) >= BARS_1H + 1:
        start_ts = int(coin[-(BARS_1H + 1)][0])
        btc_rets, pre_coin = _paired_returns_before(coin, btc_px, start_ts)
        beta = estimate_beta(btc_rets, pre_coin)
        if beta is None:
            beta_status = UNKNOWN
        else:
            beta_status = "OK"
            if rel["1h"] is not None and coin_rets["1h"] is not None:
                # residual uses the same 1h window: coin - beta * btc
                end_ts = int(coin[-1][0])
                b0 = btc_px.get(start_ts)
                b1 = btc_px.get(end_ts)
                if b0 and b1:
                    btc_ret = float(b1) / float(b0) - 1.0
                    residual = float(coin_rets["1h"]) - float(beta) * btc_ret

    episodes = _episode_stats(sym)
    picture = _portrait(rel["1h"], rel["4h"])
    change = _change(rel["15m"], rel["1h"], coin_rets["15m"])
    return {
        "symbol": sym,
        "rel_15m": _finite(rel["15m"]),
        "rel_1h": _finite(rel["1h"]),
        "rel_4h": _finite(rel["4h"]),
        "residual_1h": _finite(residual),
        "beta_1h": _finite(beta),
        "beta_status": beta_status,
        "change": change,
        "portrait": picture,
        "priority_long": trend_priority(picture, "LONG"),
        "priority_short": trend_priority(picture, "SHORT"),
        "shadow": True,
        "opens_affected": False,
        **episodes,
    }


def note_completed_bar(symbol: str, bar_ts_ms: int, close: float, *, state_dir: Path | str | None = None) -> dict[str, Any] | None:
    """Record one completed 3m close. Returns a coin snapshot, or None for BTC / duplicates."""
    sym = str(symbol or "").upper().strip()
    ts = int(bar_ts_ms or 0)
    px = _finite(close)
    if not sym or ts <= 0 or px is None or px <= 0:
        return None
    wrote: dict[str, Any] | None = None
    with _LOCK:
        if is_btc_symbol(sym):
            if _BTC and int(_BTC[-1][0]) == ts:
                return None
            if _BTC and ts < int(_BTC[-1][0]):
                return None
            _BTC.append((ts, float(px)))
            return None
        buf = _COINS.get(sym)
        if buf is None:
            buf = deque(maxlen=_KEEP_BARS)
            _COINS[sym] = buf
        if buf and int(buf[-1][0]) == ts:
            return None
        if buf and ts < int(buf[-1][0]):
            return None
        buf.append((ts, float(px)))
        _maybe_episode(sym, buf, _map_of(_BTC))
        wrote = snapshot(sym)
        wrote["bar_ts_ms"] = ts
    if wrote is not None and state_dir:
        _append_shadow(Path(state_dir), wrote)
    return wrote


def _append_shadow(state_dir: Path, row: dict[str, Any]) -> None:
    path = state_dir / "relative_strength_shadow.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
