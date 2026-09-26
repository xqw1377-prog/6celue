from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class MomentumPoint:
    ts_ms: int
    close: float


@dataclass
class SymbolMomentum:
    symbol: str = ""
    ref_midnight_ms: int = 0
    dir_8h: str = "FLAT"   # UP|DOWN|FLAT
    mom_8h: float = 0.0    # signed
    strength_8h: float = 0.0  # 0-100
    dir_1d: str = "FLAT"
    mom_1d: float = 0.0
    strength_1d: float = 0.0
    score: float = 0.0     # 0-100 combined strength
    dir: str = "FLAT"      # combined direction


@dataclass
class MomentumSnapshot:
    ts: float = 0.0
    ref_midnight_ms: int = 0
    symbols: dict[str, SymbolMomentum] = field(default_factory=dict)


def _ema(vals: list[float], span: int) -> float:
    if not vals or span <= 1:
        return float(vals[-1]) if vals else 0.0
    k = 2.0 / (float(span) + 1.0)
    e = float(vals[0])
    for v in vals[1:]:
        e = e + k * (float(v) - e)
    return float(e)


def _dir_from(v: float, eps: float) -> str:
    if v > eps:
        return "UP"
    if v < -eps:
        return "DOWN"
    return "FLAT"


def _strength_from(mom_pct: float, *, cap_pct: float = 2.5) -> float:
    x = abs(float(mom_pct))
    cap = float(cap_pct)
    if cap <= 1e-9:
        return 0.0
    return max(0.0, min(100.0, x / cap * 100.0))


def compute_symbol_momentum(
    *,
    symbol: str,
    points_1h: list[MomentumPoint],
    ref_midnight_ms: int,
) -> SymbolMomentum | None:
    pts = [p for p in points_1h if p.ts_ms > 0 and p.close > 0]
    if len(pts) < 48:
        return None

    closes_1h = [float(p.close) for p in pts]

    closes_8h: list[float] = []
    ts_8h: list[int] = []
    for i in range(0, len(pts), 8):
        p = pts[i]
        closes_8h.append(float(p.close))
        ts_8h.append(int(p.ts_ms))

    closes_1d: list[float] = []
    ts_1d: list[int] = []
    for i in range(0, len(pts), 24):
        p = pts[i]
        closes_1d.append(float(p.close))
        ts_1d.append(int(p.ts_ms))

    def _mom_series(vals: list[float]) -> tuple[float, float]:
        if len(vals) < 10:
            return 0.0, 0.0
        v = vals[-90:] if len(vals) > 90 else vals[:]
        e_fast = _ema(v, 8)
        e_slow = _ema(v, 21)
        if e_slow <= 0:
            return 0.0, 0.0
        mom = (e_fast - e_slow) / e_slow * 100.0
        strength = _strength_from(mom, cap_pct=2.5)
        return float(mom), float(strength)

    mom8, s8 = _mom_series(closes_8h)
    mom1d, s1d = _mom_series(closes_1d)

    dir8 = _dir_from(mom8, 0.15)
    dir1d = _dir_from(mom1d, 0.15)

    score = 0.65 * float(s8) + 0.35 * float(s1d)
    dir0 = dir8 if dir8 != "FLAT" else dir1d
    if dir8 != "FLAT" and dir1d != "FLAT" and dir8 != dir1d:
        dir0 = "FLAT"

    return SymbolMomentum(
        symbol=str(symbol).upper(),
        ref_midnight_ms=int(ref_midnight_ms or 0),
        dir_8h=str(dir8),
        mom_8h=float(mom8),
        strength_8h=float(s8),
        dir_1d=str(dir1d),
        mom_1d=float(mom1d),
        strength_1d=float(s1d),
        score=float(max(0.0, min(100.0, score))),
        dir=str(dir0),
    )


class MomentumManager:
    _instance: MomentumManager | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._snap = MomentumSnapshot()

    @classmethod
    def get_instance(cls) -> "MomentumManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = MomentumManager()
            return cls._instance

    def update(self, *, ts: float | None = None, ref_midnight_ms: int = 0, symbols: dict[str, SymbolMomentum] | None = None) -> None:
        now_ts = float(ts) if ts is not None else time.time()
        sm = {str(k).upper(): v for k, v in (symbols or {}).items()}
        with self._mu:
            self._snap = MomentumSnapshot(ts=now_ts, ref_midnight_ms=int(ref_midnight_ms or 0), symbols=sm)

    def snapshot(self) -> MomentumSnapshot:
        with self._mu:
            return MomentumSnapshot(
                ts=float(self._snap.ts),
                ref_midnight_ms=int(self._snap.ref_midnight_ms),
                symbols=dict(self._snap.symbols),
            )

    def get_symbol(self, symbol: str) -> SymbolMomentum | None:
        s = str(symbol or "").upper().strip()
        with self._mu:
            return self._snap.symbols.get(s)

    def to_dict(self) -> dict[str, Any]:
        s = self.snapshot()
        return {
            "ts": s.ts,
            "ref_midnight_ms": s.ref_midnight_ms,
            "symbols": {k: v.__dict__ for k, v in s.symbols.items()},
        }

