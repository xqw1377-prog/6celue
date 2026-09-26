"""逐 symbol/side 保护单缺口汇总（影子风险接线，不接 ENFORCE 平仓）。"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Iterable

_LOCK = threading.Lock()
_PENDING: list[ProtectionGap] = []


@dataclass(frozen=True)
class ProtectionGap:
    symbol: str
    side: str  # LONG | SHORT
    reason: str = "MISSING_STOP"


def reset_protection_gaps_for_tick() -> None:
    with _LOCK:
        _PENDING.clear()


def record_protection_gap(symbol: str, side: str, *, reason: str = "MISSING_STOP") -> None:
    sym = str(symbol or "").upper().strip()
    sd = str(side or "").upper().strip()
    if sd in {"BUY"}:
        sd = "LONG"
    elif sd in {"SELL"}:
        sd = "SHORT"
    if not sym or sd not in {"LONG", "SHORT"}:
        return
    gap = ProtectionGap(symbol=sym, side=sd, reason=str(reason or "MISSING_STOP"))
    with _LOCK:
        for g in _PENDING:
            if g.symbol == gap.symbol and g.side == gap.side:
                return
        _PENDING.append(gap)


def drain_protection_gaps() -> list[ProtectionGap]:
    with _LOCK:
        out = list(_PENDING)
        _PENDING.clear()
        return out


def merge_protection_gaps(
    explicit: Iterable[ProtectionGap] | None,
) -> list[ProtectionGap]:
    drained = drain_protection_gaps()
    if not explicit:
        return drained
    seen = {(g.symbol, g.side) for g in drained}
    out = list(drained)
    for g in explicit:
        key = (g.symbol, g.side)
        if key in seen:
            continue
        seen.add(key)
        out.append(g)
    return out
