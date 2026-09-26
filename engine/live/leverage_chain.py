"""Plan → request → setLeverage → readback. Screenshot leverage is not proof."""
from __future__ import annotations

from typing import Any


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(float(v or 0) or 0)
    except (TypeError, ValueError):
        return int(default)


def leverage_from_response(resp: Any) -> int:
    if isinstance(resp, dict):
        for key in ("leverage", "actual_leverage", "leverageUsed"):
            n = _int(resp.get(key), 0)
            if n > 0:
                return n
    try:
        n = _int(resp, 0)
    except (TypeError, ValueError):
        n = 0
    return n if n > 0 else 0


def assert_leverage_within_cap(
    *,
    planned: int = 0,
    requested: int = 0,
    actual: int = 0,
    cap: int = 0,
) -> tuple[bool, str]:
    """Fail closed only when a positive actual/request exceeds an explicit cap."""
    cap_i = _int(cap, 0)
    if cap_i <= 0:
        return True, "NO_CAP"
    actual_i = _int(actual, 0) or _int(requested, 0) or _int(planned, 0)
    if actual_i <= 0:
        return False, "LEVERAGE_UNKNOWN"
    if actual_i > cap_i:
        return False, f"LEVERAGE_OVER_CAP({actual_i}>{cap_i})"
    return True, f"OK:{actual_i}<={cap_i}"
