"""Boot-time event_state governance. UNKNOWN ≠ NORMAL. Never mint NORMAL on missing file."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from dashboard.state import EventState

logger = logging.getLogger("engine.live.boot_governance")

EVENT_STATE_FILENAME = "event_state.json"
MODE_UNKNOWN = "UNKNOWN"
REASON_MISSING = "EVENT_STATE_MISSING"
REASON_UNREADABLE = "EVENT_STATE_UNREADABLE"
REASON_UNKNOWN_MODE = "EVENT_STATE_UNKNOWN_MODE"
FAIL_CLOSED_MODES = frozenset({MODE_UNKNOWN, "MISSING", "UNREADABLE", ""})
VALID_EVENT_MODES = frozenset({
    "NORMAL",
    "REDUCE_ONLY",
    "PANIC_EXIT",
    "PANIC",
    "RESTART",
    "FORCE_LONG",
    "FORCE_SHORT",
    "MARK_PARITY_WINDOW",
})


class BootEventStateError(RuntimeError):
    """Live must not enter the main loop."""


def event_state_path(state_dir: Path | str) -> Path:
    return Path(state_dir) / EVENT_STATE_FILENAME


def unknown_event_state(*, reason: str) -> EventState:
    return EventState(
        mode=MODE_UNKNOWN,
        reason=str(reason or REASON_MISSING),
        status="fail_closed",
        requested_by="boot",
        message="UNKNOWN_NE_NORMAL",
    )


def is_known_event_mode(mode: str) -> bool:
    return str(mode or "").upper().strip() in VALID_EVENT_MODES


def is_fail_closed_mode(mode: str) -> bool:
    m = str(mode or "").upper().strip()
    if m in FAIL_CLOSED_MODES:
        return True
    if not is_known_event_mode(m):
        return True
    return False


def assert_p0a_trend_hold_on_boot() -> None:
    from engine.live.exec_safety import fast_trend_entry_enabled, trend_opens_enabled

    entry_on = fast_trend_entry_enabled()
    opens_on = trend_opens_enabled()
    if entry_on != opens_on:
        raise BootEventStateError(
            "TREND flag mismatch: V5_FAST_TREND_ENTRY_ENABLE and "
            "V5_REGIME_ROUTER_TREND_OPENS must match"
        )


def restore_event_state_on_boot(
    *,
    state_dir: Path | str,
    state_writer: Any = None,
) -> EventState:
    """Read existing event_state as-is. Missing/unreadable/UNKNOWN → refuse start.

    Does not write the file. Does not coerce REDUCE_ONLY/PANIC to NORMAL.
    """
    path = event_state_path(state_dir)
    if not path.exists():
        raise BootEventStateError(
            f"{REASON_MISSING}: {path} absent; UNKNOWN != NORMAL; refuse to start"
        )
    from dashboard.state import read_event_state

    es = read_event_state(state_dir=path.parent)
    mode = str(getattr(es, "mode", "") or "").upper().strip()
    if is_fail_closed_mode(mode):
        raise BootEventStateError(
            f"EVENT_STATE_FAIL_CLOSED: mode={mode or 'EMPTY'} reason={getattr(es, 'reason', '')}"
        )
    if state_writer is not None and getattr(state_writer, "_state", None) is not None:
        state_writer._state.event_state = es
    logger.info(
        "[BOOT] event_state restored as-is mode=%s reason=%s requested_by=%s status=%s",
        mode,
        str(getattr(es, "reason", "") or ""),
        str(getattr(es, "requested_by", "") or ""),
        str(getattr(es, "status", "") or ""),
    )
    return es
