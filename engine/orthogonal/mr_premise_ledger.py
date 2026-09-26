"""Live ledger for the unvalidated MR premise veto.

Records each native 4H MR candidate that P0 sees, whether blocked or allowed.
Resolves a 4h counterfactual later: did price revert to the 4H mid, or continue.

Does not grant TREND. Does not score the gate as production-valid.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from engine.orthogonal.constants import env_int, env_truthy
from engine.orthogonal.directional_guard import last_directional_guard

logger = logging.getLogger("engine.orthogonal.mr_premise_ledger")

_LOCK = threading.Lock()
_PENDING: dict[str, dict[str, Any]] = {}
EVAL_BARS = 80
BAR_MS = 180_000


def _state_dir() -> Path:
    import os
    raw = str(os.environ.get("V5_STATE_DIR") or "").strip()
    if raw:
        return Path(raw)
    return Path("state_live")


def _jsonl() -> Path:
    return _state_dir() / "mr_premise_ledger.jsonl"


def _pending_path() -> Path:
    return _state_dir() / "mr_premise_pending.json"


def ledger_enabled() -> bool:
    return env_truthy("V5_P0_MR_PREMISE_LEDGER", "1")


def _append(row: dict[str, Any]) -> None:
    p = _jsonl()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _save_pending() -> None:
    p = _pending_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(list(_PENDING.values()), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def record_attempt(
    *,
    symbol: str,
    side: str,
    blocked: bool,
    reason: str,
    entry: float,
    h4: float,
    l4: float,
    bar_ts_ms: int = 0,
    engine_source: str = "",
    omega: float = 0.0,
) -> None:
    """One native MR candidate. Blocked rows wait 4h for a counterfactual."""
    if not ledger_enabled():
        return
    src = str(engine_source or "").upper().strip()
    if src == "TREND":
        return
    sd = str(side or "").upper().strip()
    if sd in {"BUY"}:
        sd = "LONG"
    if sd in {"SELL"}:
        sd = "SHORT"
    if sd not in {"LONG", "SHORT"}:
        return
    try:
        snap = last_directional_guard()
    except Exception:
        snap = None
    mid = 0.0
    try:
        hm = float(h4 or 0.0)
        lm = float(l4 or 0.0)
        if hm > 0 and lm > 0:
            mid = 0.5 * (hm + lm)
    except (TypeError, ValueError):
        mid = 0.0
    ts = int(bar_ts_ms or 0) or int(time.time() * 1000)
    row = {
        "event": "MR_CANDIDATE",
        "ts_ms": ts,
        "symbol": str(symbol or "").upper(),
        "side": sd,
        "blocked": bool(blocked),
        "reason": str(reason or ""),
        "entry": round(float(entry or 0.0), 8),
        "h4": round(float(h4 or 0.0), 8),
        "l4": round(float(l4 or 0.0), 8),
        "mid": round(float(mid or 0.0), 8),
        "omega": round(float(omega or 0.0), 6),
        "guard_state": str(getattr(snap, "guard_state", "") or ""),
        "mr_premise": str(getattr(snap, "mr_premise", "") or ""),
        "mr_lean": str(getattr(snap, "mr_lean", "") or ""),
        "mr_close_policy": str(getattr(snap, "mr_close_policy", "") or ""),
        "witnesses": list(getattr(snap, "mr_witnesses", ()) or []),
        "windows": list(getattr(snap, "mr_windows", ()) or []),
        "direction_ratio": float(getattr(snap, "direction_ratio", 0.0) or 0.0),
        "median_return": float(getattr(snap, "median_return", 0.0) or 0.0),
        "breadth_window": str(getattr(snap, "breadth_window", "") or ""),
        "btc_ret_4h": float(getattr(snap, "btc_ret_4h", 0.0) or 0.0),
        "btc_ret_24h": float(getattr(snap, "btc_ret_24h", 0.0) or 0.0),
        "chop_4h": bool(getattr(snap, "chop_4h", False)),
        "judgment_verified": False,
        "grants_trend_entry": False,
    }
    key = f"{row['symbol']}|{sd}|{ts}"
    with _LOCK:
        try:
            _append(row)
        except Exception as exc:
            logger.debug("mr premise ledger append failed: %s", exc)
            return
        if blocked and row["entry"] > 0 and mid > 0:
            pend = dict(row)
            pend["event"] = "PENDING"
            pend["key"] = key
            _PENDING[key] = pend
            try:
                _save_pending()
            except Exception:
                pass


def resolve_on_bar(
    symbol: str,
    ts_ms: int,
    close: float,
    high: float,
    low: float,
) -> None:
    """Fill 4h counterfactual for blocked candidates of this coin."""
    if not ledger_enabled():
        return
    sym = str(symbol or "").upper()
    t = int(ts_ms or 0)
    px = float(close or 0.0)
    hi = float(high or 0.0)
    lo = float(low or 0.0)
    if not sym or t <= 0 or px <= 0:
        return
    need = max(20, env_int("V5_P0_MR_LEDGER_BARS", EVAL_BARS))
    horizon = need * BAR_MS
    done: list[str] = []
    with _LOCK:
        for key, rec in list(_PENDING.items()):
            if str(rec.get("symbol") or "") != sym:
                continue
            t0 = int(rec.get("ts_ms") or 0)
            if t < t0 + horizon:
                continue
            entry = float(rec.get("entry") or 0.0)
            mid = float(rec.get("mid") or 0.0)
            side = str(rec.get("side") or "")
            if entry <= 0 or mid <= 0:
                done.append(key)
                continue
            toward_mid = (side == "LONG" and px >= mid) or (side == "SHORT" and px <= mid)
            continued = (side == "LONG" and px < entry) or (side == "SHORT" and px > entry)
            if toward_mid:
                path = "REVERSION"
            elif continued:
                path = "CONTINUED"
            else:
                path = "MIXED"
            out = {
                "event": "MR_COUNTERFACTUAL",
                "key": key,
                "ts_ms": t,
                "symbol": sym,
                "side": side,
                "entry": entry,
                "mid": mid,
                "h4": rec.get("h4"),
                "l4": rec.get("l4"),
                "resolve_close": round(px, 8),
                "resolve_high": round(hi, 8),
                "resolve_low": round(lo, 8),
                "path": path,
                "blocked_was_harmful_if_continued": path == "CONTINUED",
                "blocked_was_costly_if_reversion": path == "REVERSION",
                "mr_premise": rec.get("mr_premise"),
                "mr_lean": rec.get("mr_lean"),
                "windows": rec.get("windows"),
                "judgment_verified": False,
            }
            try:
                _append(out)
            except Exception as exc:
                logger.debug("mr premise counterfactual append failed: %s", exc)
            done.append(key)
        for key in done:
            _PENDING.pop(key, None)
        if done:
            try:
                _save_pending()
            except Exception:
                pass


def reset_for_tests() -> None:
    with _LOCK:
        _PENDING.clear()
