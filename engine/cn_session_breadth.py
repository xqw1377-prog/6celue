"""Asia/Shanghai midnight session change + 24-coin same-side consensus.

涨跌幅锚点：东八区当天 0:00 开盘。BTC 带领且同向票数达标时，只抬反向开仓 Omega。
同向门槛不变，禁止把顺势打低。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

BTC_SYMBOL = "BTCUSDT"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)) or default)
    except (TypeError, ValueError):
        return float(default)


def _env_int(name: str, default: int, *, min_v: int = 0) -> int:
    try:
        n = int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        n = int(default)
    return max(min_v, n)


def _env_truthy(name: str, default: str = "1") -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def session_pct_enabled() -> bool:
    return _env_truthy("V5_CN_SESSION_PCT", "1")


def breadth_gate_enabled() -> bool:
    return _env_truthy("V5_CN_BREADTH_ENABLE", "1")


def dead_pct() -> float:
    return max(0.0, _env_float("V5_CN_BREADTH_DEAD_PCT", 0.20))


def min_same() -> int:
    return _env_int("V5_CN_BREADTH_MIN_SAME", 19, min_v=1)


def min_valid() -> int:
    return _env_int("V5_CN_BREADTH_MIN_VALID", 20, min_v=1)


def reverse_omega_mult() -> float:
    """Opposite-side floor multiplier. Never below 1.0 (follow stays unchanged)."""
    v = _env_float("V5_CN_BREADTH_REVERSE_OMEGA_MULT", 1.5)
    return max(1.0, v)


def bar_ts_ms(bar: Any) -> int:
    try:
        ms = int(getattr(bar, "timestamp_ms", 0) or 0)
        if ms > 0:
            return ms
    except (TypeError, ValueError):
        pass
    raw = getattr(bar, "timestamp", None)
    try:
        t = float(raw or 0)
    except (TypeError, ValueError):
        return 0
    if t > 1e12:
        t /= 1000.0
    if t > 1e11:
        return int(t)
    if t > 1e9:
        return int(t * 1000.0)
    return 0


def cn_session_ref_open(
    bars_1h: list[Any] | None,
    *,
    bars_3m: list[Any] | None = None,
    midnight_ms: int,
) -> float:
    """First open at/after CN midnight. Never fall back to a pre-midnight bar."""
    mid = int(midnight_ms or 0)
    if mid <= 0:
        return 0.0
    for b in bars_1h or []:
        if bar_ts_ms(b) < mid:
            continue
        try:
            o = float(getattr(b, "open", 0.0) or 0.0)
        except (TypeError, ValueError):
            o = 0.0
        if o > 0:
            return o
        break
    for b in bars_3m or []:
        if bar_ts_ms(b) < mid:
            continue
        try:
            o = float(getattr(b, "open", 0.0) or 0.0)
        except (TypeError, ValueError):
            o = 0.0
        if o > 0:
            return o
        break
    return 0.0


def session_change_pct(last_px: float, ref_open: float) -> float | None:
    try:
        px = float(last_px or 0.0)
        op = float(ref_open or 0.0)
    except (TypeError, ValueError):
        return None
    if px <= 0 or op <= 0:
        return None
    return (px - op) / op * 100.0


def vote_dir(pct: float, dead: float | None = None) -> str:
    band = float(dead if dead is not None else dead_pct())
    try:
        v = float(pct)
    except (TypeError, ValueError):
        return "FLAT"
    if v > band:
        return "UP"
    if v < -band:
        return "DOWN"
    return "FLAT"


def _norm_side(side: str) -> str:
    s = str(side or "").upper().strip()
    if s in {"BUY", "LONG"}:
        return "LONG"
    if s in {"SELL", "SHORT"}:
        return "SHORT"
    return s


@dataclass
class CnSessionBreadth:
    date_cn: str = ""
    ref_midnight_ms: int = 0
    btc_dir: str = "FLAT"
    btc_change_pct: float = 0.0
    n_valid: int = 0
    n_up: int = 0
    n_down: int = 0
    n_flat: int = 0
    n_same: int = 0
    consensus: bool = False
    mode: str = "UNKNOWN"
    change_pct: dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "date_cn": self.date_cn,
            "ref_midnight_ms": int(self.ref_midnight_ms),
            "btc_dir": self.btc_dir,
            "btc_change_pct": float(self.btc_change_pct),
            "n_valid": int(self.n_valid),
            "n_up": int(self.n_up),
            "n_down": int(self.n_down),
            "n_flat": int(self.n_flat),
            "n_same": int(self.n_same),
            "consensus": bool(self.consensus),
            "mode": self.mode,
            "change_pct": dict(self.change_pct),
        }


def classify_cn_session_breadth(
    change_pct: dict[str, float] | None,
    *,
    ref_midnight_ms: int = 0,
    date_cn: str = "",
    dead: float | None = None,
    same_need: int | None = None,
    valid_need: int | None = None,
) -> CnSessionBreadth:
    ch: dict[str, float] = {}
    for k, v in (change_pct or {}).items():
        try:
            ch[str(k).upper().strip()] = float(v)
        except (TypeError, ValueError):
            continue
    band = float(dead if dead is not None else dead_pct())
    need_same = int(same_need if same_need is not None else min_same())
    need_valid = int(valid_need if valid_need is not None else min_valid())

    btc_pct = float(ch.get(BTC_SYMBOL, 0.0) or 0.0) if BTC_SYMBOL in ch else 0.0
    btc_dir = vote_dir(btc_pct, band) if BTC_SYMBOL in ch else "FLAT"

    n_up = n_down = n_flat = 0
    for pct in ch.values():
        d = vote_dir(pct, band)
        if d == "UP":
            n_up += 1
        elif d == "DOWN":
            n_down += 1
        else:
            n_flat += 1
    n_valid = n_up + n_down + n_flat
    if btc_dir == "UP":
        n_same = n_up
    elif btc_dir == "DOWN":
        n_same = n_down
    else:
        n_same = 0

    consensus = (
        btc_dir in {"UP", "DOWN"}
        and n_valid >= need_valid
        and n_same >= need_same
    )
    if n_valid < need_valid:
        mode = "UNKNOWN"
    elif consensus and btc_dir == "UP":
        mode = "BULL"
    elif consensus and btc_dir == "DOWN":
        mode = "BEAR"
    else:
        mode = "MIXED"

    return CnSessionBreadth(
        date_cn=str(date_cn or ""),
        ref_midnight_ms=int(ref_midnight_ms or 0),
        btc_dir=btc_dir,
        btc_change_pct=btc_pct,
        n_valid=n_valid,
        n_up=n_up,
        n_down=n_down,
        n_flat=n_flat,
        n_same=n_same,
        consensus=bool(consensus),
        mode=mode,
        change_pct=ch,
    )


def open_alignment(side: str, snap: CnSessionBreadth) -> str:
    """none | same | reverse. Follow never gets a easier-than-1.0 path."""
    if snap is None or not snap.consensus:
        return "none"
    sd = _norm_side(side)
    if sd not in {"LONG", "SHORT"}:
        return "none"
    if snap.btc_dir == "UP":
        return "same" if sd == "LONG" else "reverse"
    if snap.btc_dir == "DOWN":
        return "same" if sd == "SHORT" else "reverse"
    return "none"
