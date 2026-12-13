"""Batch legal open candidates and prefer BTC-relative leaders/laggards.

The selector is downstream of all signal/permission gates. It cannot create an
open candidate; it only orders candidates that reached the final capacity
boundary on the same decision bar.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class _Candidate:
    symbol: str
    side: str
    priority: tuple[int, int, str]
    detail: str
    slots: int
    future: asyncio.Future[tuple[bool, str]]
    allow_fill: bool = False


@dataclass
class _Batch:
    candidates: dict[str, _Candidate] = field(default_factory=dict)
    task: asyncio.Task[None] | None = None


_LOCK: asyncio.Lock | None = None
_BATCHES: dict[str, _Batch] = {}


def enabled() -> bool:
    return str(os.environ.get("V5_RS_MATRIX_LIVE_SELECTION", "0") or "0").lower() in {
        "1", "true", "yes", "on",
    }


def _load_frame(state_dir: Path) -> dict[str, Any]:
    try:
        raw = json.loads(
            (state_dir / "relative_btc_matrix_1m_latest.json").read_text(encoding="utf-8")
        )
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def priority_from_frame(
    frame: dict[str, Any],
    *,
    symbol: str,
    side: str,
    now_ms: int | None = None,
) -> tuple[tuple[int, int, str], str]:
    """Lower tuple wins. UNKNOWN is neutral and never an independent veto."""
    sym = str(symbol or "").upper()
    direction = str(side or "").upper()
    now = int(now_ms or time.time() * 1000)
    minute_ms = int(frame.get("minute_ms", 0) or 0)
    age_ms = now - minute_ms
    stale = minute_ms <= 0 or age_ms < 0 or age_ms > 180_000
    row = next(
        (
            item for item in (frame.get("rows") or [])
            if isinstance(item, dict) and str(item.get("symbol") or "").upper() == sym
        ),
        None,
    )
    if stale or not row:
        return (2, 9999, sym), "RS_UNKNOWN"
    quality = str((row.get("quality") or {}).get("status") or "MISSING").upper()
    selection = row.get("selection") or {}
    key = "long_priority_rank" if direction == "LONG" else "short_priority_rank"
    rank = selection.get(key)
    if quality not in {"OK", "PARTIAL"}:
        return (2, 9999, sym), f"RS_QUALITY_{quality or 'UNKNOWN'}"
    if rank is None:
        return (1, 9999, sym), f"RS_DIRECTION_NOT_PREFERRED({direction})"
    return (0, int(rank), sym), f"RS_{direction}_RANK_{int(rank)}"


def _record_batch(state_dir: Path, payload: dict[str, Any]) -> None:
    try:
        path = state_dir / "relative_btc_open_selection.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except Exception:
        pass


async def _finalize(key: str, state_dir: Path) -> None:
    try:
        delay = max(
            0.01,
            # on_kline has a 25s hard deadline. Pre-open network and safety
            # checks run before selection, so a 20s batch could never finish
            # reliably and the qualified candidate was cancelled silently.
            min(6.0, float(os.environ.get("V5_RS_SELECTION_BATCH_SEC", "6.0") or 6.0)),
        )
    except (TypeError, ValueError):
        delay = 6.0
    await asyncio.sleep(delay)
    lock = _lock()
    async with lock:
        batch = _BATCHES.pop(key, None)
    if batch is None:
        return
    candidates = list(batch.candidates.values())
    slots = max(1, min(int(c.slots or 1) for c in candidates))
    ordered = sorted(candidates, key=lambda c: c.priority)
    # Universe ranks inside the free-slot count win when they are in this batch.
    # If none of them arrived, take the best ranked candidate already here.
    # Requiring rank<=slots with no fallback left 140 of 152 batches empty:
    # the stronger names were not in the same 20s window, so nobody opened.
    ranked_in_slots = [
        candidate
        for candidate in ordered
        if candidate.priority[0] == 0 and candidate.priority[1] <= slots
    ]
    ranked_any = [
        candidate for candidate in ordered if candidate.priority[0] == 0
    ]
    # A rank outside the first `slots` names is still ranked. Fill those
    # before an unranked opt-in candidate takes the leftover slot.
    seen = {candidate.symbol for candidate in ranked_in_slots}
    pool = list(ranked_in_slots)
    for candidate in ranked_any:
        if candidate.symbol not in seen:
            pool.append(candidate)
            seen.add(candidate.symbol)
    if not pool:
        pool = list(ranked_any)
    chosen = {candidate.symbol for candidate in pool[:slots]}
    # Ranked candidates always win. Only callers that opt in (MR) may fill the
    # slots ranking left empty with direction-not-preferred candidates; RS rank
    # carries no edge for mean reversion. Stale/quality-failed rows never fill.
    fillers = [
        candidate for candidate in ordered
        if candidate.allow_fill and candidate.priority[0] == 1 and candidate.symbol not in chosen
    ][: max(0, slots - len(chosen))]
    filled = {candidate.symbol for candidate in fillers}
    chosen |= filled
    _record_batch(
        state_dir,
        {
            "schema": "relative_btc_open_selection_v1",
            "ts": time.time(),
            "batch_key": key,
            "slots": slots,
            "candidates": [
                {
                    "symbol": c.symbol,
                    "side": c.side,
                    "priority": list(c.priority),
                    "detail": c.detail,
                    "selected": c.symbol in chosen,
                    "fill": c.symbol in filled,
                }
                for c in ordered
            ],
        },
    )
    for candidate in candidates:
        if candidate.future.done():
            continue
        ok = candidate.symbol in chosen
        if candidate.symbol in filled:
            reason = f"RS_SELECTION_FILL({candidate.detail})"
        elif ok:
            reason = f"RS_SELECTION_PRIORITY({candidate.detail})"
        else:
            reason = f"RS_SELECTION_DEFER({candidate.detail})"
        candidate.future.set_result((ok, reason))


def _lock() -> asyncio.Lock:
    global _LOCK
    if _LOCK is None:
        _LOCK = asyncio.Lock()
    return _LOCK


async def choose_open_candidate(
    *,
    state_dir: Path | str,
    symbol: str,
    side: str,
    bar_ts_ms: int,
    slots: int,
    allow_fill: bool = False,
) -> tuple[bool, str]:
    if not enabled():
        return True, "RS_SELECTION_DISABLED"
    root = Path(state_dir)
    frame = _load_frame(root)
    priority, detail = priority_from_frame(
        frame, symbol=symbol, side=side,
    )
    # Live selection is authoritative when enabled. Missing/stale data must
    # fail closed; bypassing it silently disables the selector exactly when
    # the ranking chain is unhealthy.
    if priority[0] >= 2:
        return False, f"RS_SELECTION_DEFER({detail})"
    loop = asyncio.get_running_loop()
    future: asyncio.Future[tuple[bool, str]] = loop.create_future()
    key = f"{int(bar_ts_ms or 0)}:{str(side or '').upper()}"
    candidate = _Candidate(
        symbol=str(symbol or "").upper(),
        side=str(side or "").upper(),
        priority=priority,
        detail=detail,
        slots=max(1, int(slots or 1)),
        future=future,
        allow_fill=bool(allow_fill),
    )
    lock = _lock()
    async with lock:
        batch = _BATCHES.get(key)
        if batch is None:
            batch = _Batch()
            _BATCHES[key] = batch
        previous = batch.candidates.get(candidate.symbol)
        if previous is not None and not previous.future.done():
            previous.future.set_result((False, "RS_SELECTION_SUPERSEDED"))
        batch.candidates[candidate.symbol] = candidate
        if batch.task is None:
            batch.task = asyncio.create_task(_finalize(key, root))
    return await future


def reset_for_tests() -> None:
    global _LOCK
    for batch in _BATCHES.values():
        if batch.task is not None:
            batch.task.cancel()
        for candidate in batch.candidates.values():
            if not candidate.future.done():
                candidate.future.cancel()
    _BATCHES.clear()
    _LOCK = None

