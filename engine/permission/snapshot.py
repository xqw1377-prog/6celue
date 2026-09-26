"""Live fact extractors. They do not mint ALLOW. Used outside the producer."""
from __future__ import annotations

import hashlib
from typing import Any

from engine.permission.family import classify_open_family
from engine.permission.types import OpenCandidate, PolicyContext, MarketSnapshot


def _sha(parts: list[str]) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]


def config_revision_from_policy(
    *,
    aligned_mr_enabled: bool,
    trend_policy_frozen: bool = True,
    fast_probe_entry_disabled: bool = True,
) -> str:
    return _sha(
        [
            "open_permission/p0b2a-r1",
            f"aligned={int(bool(aligned_mr_enabled))}",
            f"trend_frozen={int(bool(trend_policy_frozen))}",
            f"probe_off={int(bool(fast_probe_entry_disabled))}",
        ]
    )


def build_policy_context(*, aligned_mr_enabled: bool | None = None) -> PolicyContext:
    if aligned_mr_enabled is None:
        try:
            from engine.orthogonal.directional_guard import aligned_mr_enabled as _aln

            aligned_mr_enabled = bool(_aln())
        except Exception:
            aligned_mr_enabled = False
    frozen = True
    probe_off = True
    return PolicyContext(
        config_revision=config_revision_from_policy(
            aligned_mr_enabled=bool(aligned_mr_enabled),
            trend_policy_frozen=frozen,
            fast_probe_entry_disabled=probe_off,
        ),
        aligned_mr_enabled=bool(aligned_mr_enabled),
        trend_policy_frozen=frozen,
        fast_probe_entry_disabled=probe_off,
    )


def snapshot_id_from_facts(
    *,
    guard_state: str,
    mr_premise: str,
    mr_lean: str,
    blocked_side: str,
    mr_long_supported: bool,
    mr_short_supported: bool,
    event_mode: str,
    disable_new_opens: bool,
    grants_trend_candidate: bool,
    quality_ok: bool = True,
    quality_reason: str = "",
    capacity_ok: bool = True,
    capacity_reason: str = "",
    portfolio_ok: bool = True,
    portfolio_reason: str = "",
    max_notional: float = 0.0,
    max_leverage: float = 0.0,
    size_multiplier: float = 1.0,
    position_slots: int = 0,
) -> str:
    return _sha(
        [
            str(guard_state or ""),
            str(mr_premise or ""),
            str(mr_lean or ""),
            str(blocked_side or ""),
            f"L={int(bool(mr_long_supported))}",
            f"S={int(bool(mr_short_supported))}",
            str(event_mode or "NORMAL"),
            f"dno={int(bool(disable_new_opens))}",
            f"tcand={int(bool(grants_trend_candidate))}",
            f"q={int(bool(quality_ok))}",
            str(quality_reason or ""),
            f"c={int(bool(capacity_ok))}",
            str(capacity_reason or ""),
            f"p={int(bool(portfolio_ok))}",
            str(portfolio_reason or ""),
            f"{float(max_notional or 0.0):.8g}",
            f"{float(max_leverage or 0.0):.8g}",
            f"{float(size_multiplier or 1.0):.8g}",
            str(int(position_slots or 0)),
        ]
    )


def _parse_bar_ts_ms(evt: Any) -> int:
    for attr in ("bar_ts_ms", "timestamp_ms"):
        try:
            n = int(getattr(evt, attr, 0) or 0)
        except (TypeError, ValueError):
            n = 0
        if n > 10_000_000_000:
            return n
        if n > 1_000_000_000:
            return int(n * 1000)
        if n > 0:
            return n
    raw = getattr(evt, "timestamp", None)
    if raw is None or str(raw).strip() == "":
        return 0
    s = str(raw).strip()
    try:
        n = int(float(s))
    except (TypeError, ValueError):
        return 0
    if n > 10_000_000_000:
        return n
    if n > 1_000_000_000:
        return int(n * 1000)
    return n


def _signal_identity(evt: Any) -> str:
    for attr in ("signal_id", "trend_event_id", "decision_revision"):
        v = str(getattr(evt, attr, "") or "").strip()
        if v:
            return v
    return ""


def candidate_id_from(
    *,
    symbol: str,
    side: str,
    engine_source: str,
    entry_mode: str,
    bar_ts_ms: int = 0,
    bar_index: int = 0,
    signal_id: str = "",
) -> str:
    family = classify_open_family(engine_source=engine_source, entry_mode=entry_mode)
    ident = str(signal_id or "").strip()
    ts = int(bar_ts_ms or 0)
    idx = int(bar_index or 0)
    if not ident:
        if ts > 0 or idx > 0:
            ident = f"{ts}:{idx}"
        else:
            ident = "UNIDENTIFIED"
    if ident in {"0", "0:0"}:
        ident = "UNIDENTIFIED"
    return "|".join(
        [
            str(symbol or "").upper(),
            family,
            str(side or "").upper(),
            str(engine_source or "").upper() or "-",
            str(entry_mode or "").upper() or "-",
            ident,
        ]
    )


def market_snapshot_from_guard(
    guard: Any,
    *,
    event_mode: str = "NORMAL",
    disable_new_opens: bool = False,
    quality_ok: bool = True,
    quality_reason: str = "",
    capacity_ok: bool = True,
    capacity_reason: str = "",
    portfolio_ok: bool = True,
    portfolio_reason: str = "",
    size_multiplier: float = 1.0,
    max_leverage: float = 0.0,
    max_notional: float = 0.0,
    position_slots: int = 0,
) -> MarketSnapshot:
    """Copy facts. mr_*_permission fields are evidence, not OPEN tokens."""
    long_ok = str(getattr(guard, "mr_long_permission", "") or "").upper() == "ALLOW"
    short_ok = str(getattr(guard, "mr_short_permission", "") or "").upper() == "ALLOW"
    grants = bool(getattr(guard, "grants_trend_entry", False))
    em = str(event_mode or "NORMAL").upper().strip() or "NORMAL"
    dno = bool(disable_new_opens)
    sid = snapshot_id_from_facts(
        guard_state=str(getattr(guard, "guard_state", "") or ""),
        mr_premise=str(getattr(guard, "mr_premise", "") or ""),
        mr_lean=str(getattr(guard, "mr_lean", "") or ""),
        blocked_side=str(getattr(guard, "blocked_side", "") or ""),
        mr_long_supported=long_ok,
        mr_short_supported=short_ok,
        event_mode=em,
        disable_new_opens=dno,
        grants_trend_candidate=grants,
        quality_ok=bool(quality_ok),
        quality_reason=str(quality_reason or ""),
        capacity_ok=bool(capacity_ok),
        capacity_reason=str(capacity_reason or ""),
        portfolio_ok=bool(portfolio_ok),
        portfolio_reason=str(portfolio_reason or ""),
        max_notional=float(max_notional or 0.0),
        max_leverage=float(max_leverage or 0.0),
        size_multiplier=float(size_multiplier or 1.0),
        position_slots=int(position_slots or 0),
    )
    return MarketSnapshot(
        snapshot_id=sid,
        guard_state=str(getattr(guard, "guard_state", "") or "STALE"),
        mr_premise=str(getattr(guard, "mr_premise", "") or "UNKNOWN"),
        mr_lean=str(getattr(guard, "mr_lean", "") or "NONE"),
        blocked_side=str(getattr(guard, "blocked_side", "") or ""),
        mr_long_supported=long_ok,
        mr_short_supported=short_ok,
        grants_trend_candidate=grants,
        event_mode=em,
        disable_new_opens=dno,
        quality_ok=bool(quality_ok),
        quality_reason=str(quality_reason or ""),
        capacity_ok=bool(capacity_ok),
        capacity_reason=str(capacity_reason or ""),
        portfolio_ok=bool(portfolio_ok),
        portfolio_reason=str(portfolio_reason or ""),
        max_notional=float(max_notional or 0.0),
        max_leverage=float(max_leverage or 0.0),
        size_multiplier=float(size_multiplier or 1.0),
        position_slots=int(position_slots or 0),
    )


def open_candidate_from_event(evt: Any, *, symbol: str = "", side: str = "") -> OpenCandidate:
    src = str(getattr(evt, "engine_source", "") or "")
    mode = str(getattr(evt, "entry_mode", "") or "")
    sd = str(side or getattr(evt, "side", "") or "")
    if hasattr(sd, "value"):
        sd = str(getattr(sd, "value", sd) or "")
    sym = str(symbol or getattr(evt, "symbol", "") or "")
    bar_ts = _parse_bar_ts_ms(evt)
    try:
        bar_index = int(getattr(evt, "bar_index", 0) or 0)
    except (TypeError, ValueError):
        bar_index = 0
    sig = _signal_identity(evt)
    return OpenCandidate(
        candidate_id=candidate_id_from(
            symbol=sym,
            side=sd,
            engine_source=src,
            entry_mode=mode,
            bar_ts_ms=bar_ts,
            bar_index=bar_index,
            signal_id=sig,
        ),
        symbol=sym,
        side=sd,
        engine_source=src,
        entry_mode=mode,
        trend_candidate=str(src or "").upper() in {"TREND", "FAST_PROBE", "MAJOR_TREND"},
        trend_strength=str(getattr(evt, "trend_strength", "") or ""),
    )
