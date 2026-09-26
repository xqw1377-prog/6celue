"""Open-gate consumers must refuse stale directional / reversal snapshots."""
from __future__ import annotations

import os
import time
from typing import Any


def fact_snapshot_ttl_s() -> float:
    try:
        v = float(os.environ.get("V5_FACT_SNAPSHOT_TTL_S", "180") or 180)
    except (TypeError, ValueError):
        v = 180.0
    return v if v > 0 else 180.0


def _as_unix_seconds(ts: float) -> float:
    t = float(ts or 0.0)
    if t > 1e12:
        return t / 1000.0
    return t


def snapshot_is_fresh(
    snap: Any,
    *,
    now: float | None = None,
    ttl_s: float | None = None,
    expected_version: int | None = None,
) -> tuple[bool, str]:
    """Validate event time, TTL, and optional version. Fail-closed on missing ts."""
    if snap is None:
        return False, "SNAPSHOT_MISSING"
    try:
        raw_ts = float(getattr(snap, "ts", 0.0) or 0.0)
    except (TypeError, ValueError):
        return False, "SNAPSHOT_TS_MISSING"
    ts = _as_unix_seconds(raw_ts)
    if ts <= 0:
        return False, "SNAPSHOT_TS_MISSING"
    clock = float(now if now is not None else time.time())
    age = clock - ts
    limit = float(ttl_s if ttl_s is not None else fact_snapshot_ttl_s())
    if age < -5.0:
        return False, "SNAPSHOT_FUTURE"
    if age > limit:
        return False, f"SNAPSHOT_STALE(age={age:.0f}s>ttl={limit:.0f}s)"
    ver_raw = getattr(snap, "version", None)
    if ver_raw is not None:
        try:
            ver = int(ver_raw)
        except (TypeError, ValueError):
            return False, "SNAPSHOT_VERSION_INVALID"
        if ver < 0:
            return False, "SNAPSHOT_VERSION_INVALID"
        if expected_version is not None and ver != int(expected_version):
            return False, f"SNAPSHOT_VERSION_MISMATCH({ver}!={expected_version})"
    return True, "OK"
