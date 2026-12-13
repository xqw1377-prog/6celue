"""Atomic restricted-live boot contract (RESTRICTED_BOOT=1).

When enabled, the process must not start adding risk unless the frozen
triple is present. Mismatch → fail closed (REDUCE_ONLY) or hard exit.
"""
from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RESTRICTED_BOOT_ENV = "RESTRICTED_BOOT"
ON_MISMATCH_ENV = "V5_RESTRICTED_BOOT_ON_MISMATCH"  # reduce_only | exit

CONTRACT: tuple[tuple[str, str], ...] = (
    ("DISABLE_NEW_OPENS", "1"),
    ("V5_FAST_TREND_SEARCH_SHADOW", "1"),
    ("V5_FAST_TREND_ENTRY_ENABLE", "0"),
    ("V5_REGIME_ROUTER_TREND_OPENS", "0"),
)


def _truthy(name: str) -> bool:
    return str(os.environ.get(name, "") or "").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def restricted_boot_enabled() -> bool:
    return _truthy(RESTRICTED_BOOT_ENV)


def _norm_val(name: str) -> str:
    return str(os.environ.get(name, "") or "").strip().lower()


def validate_restricted_boot_contract(environ: dict[str, str] | None = None) -> list[str]:
    """Return list of human-readable violations (empty = OK or boot disabled)."""
    env = environ if environ is not None else os.environ
    boot_on = str(env.get(RESTRICTED_BOOT_ENV, "") or os.environ.get(RESTRICTED_BOOT_ENV, "")).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }
    if not boot_on:
        return []
    issues: list[str] = []
    for key, want in CONTRACT:
        got = str(env.get(key, "") or "").strip().lower()
        if got != want.lower():
            issues.append(f"{key}={got or '<unset>'} expected {want}")
    return issues


def apply_restricted_boot_contract(environ: dict[str, str] | None = None) -> None:
    """Force contract values into os.environ (idempotent)."""
    env = environ if environ is not None else os.environ
    for key, want in CONTRACT:
        os.environ[key] = want
        env[key] = want


def enforce_restricted_boot(
    *,
    state_dir: Path | str | None = None,
    state_writer: Any = None,
) -> list[str]:
    """
    If RESTRICTED_BOOT=1: validate contract; on failure REDUCE_ONLY or exit.
    On success: force-set contract env vars.
    Returns violations (empty if OK or boot not enabled).
    """
    if not restricted_boot_enabled():
        return []

    issues = validate_restricted_boot_contract()
    if not issues:
        apply_restricted_boot_contract()
        logger.info("[RestrictedBoot] contract OK: %s", ", ".join(f"{k}={v}" for k, v in CONTRACT))
        return []

    mode = str(os.environ.get(ON_MISMATCH_ENV, "reduce_only") or "reduce_only").strip().lower()
    logger.error("[RestrictedBoot] contract violation (%d): %s", len(issues), "; ".join(issues))

    if mode == "exit":
        raise RuntimeError(f"RESTRICTED_BOOT contract failed: {issues}")

    apply_restricted_boot_contract()
    os.environ["DISABLE_NEW_OPENS"] = "1"
    try:
        from dashboard.state import EventState, write_event_state

        sd = Path(state_dir) if state_dir else None
        if sd is None and state_writer is not None:
            sd = Path(getattr(state_writer, "_dir", "") or "")
        es = EventState(
            mode="REDUCE_ONLY",
            reason="RestrictedBoot:contract_mismatch",
            requested_by="restricted_boot",
            updated_at=time.time(),
        )
        if sd and str(sd):
            write_event_state(es, state_dir=sd)
        if state_writer is not None and getattr(state_writer, "_state", None) is not None:
            state_writer._state.event_state = es
    except Exception as e:
        logger.warning("[RestrictedBoot] failed to persist REDUCE_ONLY: %s", e)

    logger.warning("[RestrictedBoot] forced DISABLE_NEW_OPENS=1 and REDUCE_ONLY")
    return issues
