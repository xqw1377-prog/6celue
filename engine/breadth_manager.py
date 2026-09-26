from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from engine.cn_session_breadth import CnSessionBreadth, classify_cn_session_breadth, reverse_omega_mult


# 广度阈值常量 (可通过环境变量覆盖)
BULLISH_THRESHOLD: float = float(os.environ.get("BREADTH_BULLISH_THRESHOLD", "0.90") or 0.90)
BEARISH_THRESHOLD: float = float(os.environ.get("BREADTH_BEARISH_THRESHOLD", "0.10") or 0.10)


@dataclass
class BreadthSnapshot:
    ts: float = 0.0
    ref_midnight_ms: int = 0
    mode: str = "UNKNOWN"  # BULLISH|BEARISH|MIXED|UNKNOWN
    up_ratio: float = 0.0  # 0..1
    change_pct: dict[str, float] = field(default_factory=dict)  # symbol -> % since CN midnight
    btc_dir: str = "FLAT"
    btc_change_pct: float = 0.0
    n_valid: int = 0
    n_up: int = 0
    n_down: int = 0
    n_flat: int = 0
    n_same: int = 0
    consensus: bool = False
    consensus_mode: str = "UNKNOWN"
    date_cn: str = ""


class BreadthManager:
    _instance: BreadthManager | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._mu = threading.Lock()
        self._snap = BreadthSnapshot(ts=time.time())

    @classmethod
    def get_instance(cls) -> "BreadthManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = BreadthManager()
            return cls._instance

    def _pack(
        self,
        *,
        now_ts: float,
        ref_midnight_ms: int,
        mode: str,
        up_ratio: float,
        ch: dict[str, float],
        date_cn: str = "",
    ) -> BreadthSnapshot:
        cons = classify_cn_session_breadth(
            ch, ref_midnight_ms=int(ref_midnight_ms or 0), date_cn=str(date_cn or ""),
        )
        return BreadthSnapshot(
            ts=now_ts,
            ref_midnight_ms=int(ref_midnight_ms or 0),
            mode=str(mode),
            up_ratio=float(up_ratio),
            change_pct=ch,
            btc_dir=str(cons.btc_dir),
            btc_change_pct=float(cons.btc_change_pct),
            n_valid=int(cons.n_valid),
            n_up=int(cons.n_up),
            n_down=int(cons.n_down),
            n_flat=int(cons.n_flat),
            n_same=int(cons.n_same),
            consensus=bool(cons.consensus),
            consensus_mode=str(cons.mode),
            date_cn=str(cons.date_cn or date_cn or ""),
        )

    def update(
        self,
        *,
        ts: float | None = None,
        ref_midnight_ms: int = 0,
        change_pct: dict[str, float] | None = None,
        date_cn: str = "",
    ) -> None:
        now_ts = float(ts) if ts is not None else time.time()
        ch = {str(k).upper(): float(v) for k, v in (change_pct or {}).items()}
        valid = [v for v in ch.values() if isinstance(v, (int, float))]
        min_valid = int(os.environ.get("V5_BREADTH_MIN_VALID", "8") or 8)
        if len(valid) < max(0, min_valid):
            snap = self._pack(
                now_ts=now_ts,
                ref_midnight_ms=int(ref_midnight_ms or 0),
                mode="UNKNOWN",
                up_ratio=0.0,
                ch=ch,
                date_cn=date_cn,
            )
            with self._mu:
                self._snap = snap
            return
        up = [v for v in valid if float(v) > 0.0]
        up_ratio = (len(up) / len(valid)) if valid else 0.0
        mode = "UNKNOWN"
        if valid:
            if up_ratio >= BULLISH_THRESHOLD:
                mode = "BULLISH"
            elif up_ratio <= BEARISH_THRESHOLD:
                mode = "BEARISH"
            else:
                mode = "MIXED"
        snap = self._pack(
            now_ts=now_ts,
            ref_midnight_ms=int(ref_midnight_ms or 0),
            mode=str(mode),
            up_ratio=float(up_ratio),
            ch=ch,
            date_cn=date_cn,
        )
        with self._mu:
            self._snap = snap

    def snapshot(self) -> BreadthSnapshot:
        with self._mu:
            s = self._snap
            return BreadthSnapshot(
                ts=float(s.ts),
                ref_midnight_ms=int(s.ref_midnight_ms),
                mode=str(s.mode),
                up_ratio=float(s.up_ratio),
                change_pct=dict(s.change_pct),
                btc_dir=str(s.btc_dir),
                btc_change_pct=float(s.btc_change_pct),
                n_valid=int(s.n_valid),
                n_up=int(s.n_up),
                n_down=int(s.n_down),
                n_flat=int(s.n_flat),
                n_same=int(s.n_same),
                consensus=bool(s.consensus),
                consensus_mode=str(s.consensus_mode),
                date_cn=str(s.date_cn or ""),
            )

    def consensus(self) -> CnSessionBreadth:
        s = self.snapshot()
        return CnSessionBreadth(
            date_cn=str(s.date_cn or ""),
            ref_midnight_ms=int(s.ref_midnight_ms),
            btc_dir=str(s.btc_dir),
            btc_change_pct=float(s.btc_change_pct),
            n_valid=int(s.n_valid),
            n_up=int(s.n_up),
            n_down=int(s.n_down),
            n_flat=int(s.n_flat),
            n_same=int(s.n_same),
            consensus=bool(s.consensus),
            mode=str(s.consensus_mode),
            change_pct=dict(s.change_pct),
        )

    def try_change_pct(self, symbol: str) -> float | None:
        s = str(symbol or "").upper().strip()
        with self._mu:
            if s not in self._snap.change_pct:
                return None
            return float(self._snap.change_pct.get(s, 0.0) or 0.0)

    def get_mode(self) -> str:
        with self._mu:
            return str(self._snap.mode)

    def get_up_ratio(self) -> float:
        with self._mu:
            return float(self._snap.up_ratio)

    def get_change_pct(self, symbol: str) -> float:
        s = str(symbol or "").upper().strip()
        with self._mu:
            return float(self._snap.change_pct.get(s, 0.0) or 0.0)

    def to_dict(self) -> dict[str, Any]:
        s = self.snapshot()
        return {
            "ts": s.ts,
            "ref_midnight_ms": s.ref_midnight_ms,
            "mode": s.mode,
            "up_ratio": s.up_ratio,
            "change_pct": dict(s.change_pct),
            "btc_dir": s.btc_dir,
            "btc_change_pct": s.btc_change_pct,
            "n_valid": s.n_valid,
            "n_up": s.n_up,
            "n_down": s.n_down,
            "n_flat": s.n_flat,
            "n_same": s.n_same,
            "consensus": s.consensus,
            "consensus_mode": s.consensus_mode,
            "date_cn": s.date_cn,
            "reverse_omega_mult": reverse_omega_mult(),
        }
