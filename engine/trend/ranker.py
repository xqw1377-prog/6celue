"""TrendUniverseRanker: hard gate + TrendFitScore + role split.

Does not call 4H MR coin selection.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable

from engine.orthogonal.constants import is_btc_symbol
from engine.orthogonal.rolling_book import SymbolWindow
from engine.trend.mandate import TrendMandate

ANCHOR = "BTCUSDT"
CORE = frozenset({"ETHUSDT", "BNBUSDT", "SOLUSDT"})
OVEREXTEND = 0.085


@dataclass(frozen=True)
class RankedCoin:
    symbol: str
    role: str  # ANCHOR / CORE / LEADER
    score: float
    ret_180s: float
    vol_180: float
    reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _dir_sign(direction: str) -> float:
    return 1.0 if str(direction).upper() in {"LONG", "UP"} else -1.0


def hard_admit(
    win: SymbolWindow,
    *,
    direction: str,
    btc_ret: float,
    btc_vol: float = 0.0,
    role: str = "",
) -> tuple[bool, str]:
    if win is None or not win.ready:
        return False, "not_ready"
    if win.price_now <= 0:
        return False, "no_price"
    sign = _dir_sign(direction)
    if win.ret * sign <= 0:
        return False, "not_aligned"
    if abs(win.ret) >= OVEREXTEND and not is_btc_symbol(win.symbol):
        return False, "overextended"
    # Isolated opposite vs BTC: already filtered by sign; extra: lagging flip
    if btc_ret * sign > 0 and win.ret * sign < 0.15 * abs(btc_ret) and not is_btc_symbol(win.symbol):
        if abs(win.ret) < 0.001:
            return False, "no_follow"
    if (not bool(getattr(win, "vol_known", True)) or win.vol_180 <= 0) and not is_btc_symbol(win.symbol):
        return False, "no_volume"
    role_u = str(role or "").upper()
    # 20x floor: ETH/core and leaders must already be liquid enough.
    if role_u == "CORE" and btc_vol > 0 and win.vol_180 < 0.12 * btc_vol:
        return False, "core_thin"
    if role_u == "LEADER":
        if abs(win.ret) >= 0.055:
            return False, "leader_overextended"
        if btc_vol > 0 and win.vol_180 < 0.20 * btc_vol:
            return False, "leader_thin"
    return True, "OK"


def fit_score(
    win: SymbolWindow,
    *,
    direction: str,
    btc_ret: float,
    market_median: float,
    max_vol: float,
) -> float:
    sign = _dir_sign(direction)
    a = 0.0
    if win.ret * sign > 0:
        a = min(1.0, abs(win.ret) / max(abs(btc_ret), 1e-6))
        if (win.ret * sign) * (market_median * sign) > 0:
            a = min(1.0, a + 0.15)
    v = min(1.0, win.vol_180 / max(max_vol, 1e-9)) if win.vol_180 > 0 else 0.0
    # Speed: how much of BTC move already printed
    s = min(1.0, abs(win.ret) / max(abs(btc_ret), 1e-6)) if btc_ret else 0.0
    p = min(1.0, win.age_s / 180.0) if win.ready else 0.0
    l = v
    # Retrace quality proxy: not overextended
    q = 1.0 if abs(win.ret) < 0.045 else max(0.0, 1.0 - (abs(win.ret) - 0.045) / 0.04)
    penalty = 0.0
    if abs(win.ret) >= 0.07:
        penalty += 0.20
    if is_btc_symbol(win.symbol):
        a = min(1.0, a + 0.10)
        l = min(1.0, l + 0.15)
    return max(0.0, 0.25 * a + 0.20 * v + 0.15 * s + 0.15 * p + 0.15 * l + 0.10 * q - penalty)


def rank_universe(
    windows: dict[str, SymbolWindow],
    mandate: TrendMandate,
    *,
    whitelist: Iterable[str] | None = None,
) -> list[RankedCoin]:
    sign = _dir_sign(mandate.direction)
    btc = windows.get(ANCHOR) or next((w for s, w in windows.items() if is_btc_symbol(s)), None)
    btc_ret = float(btc.ret) if btc is not None else float(mandate.evidence_snapshot.get("btc_return_180s") or 0.0)
    btc_vol = float(btc.vol_180) if btc is not None else 0.0
    med = float(mandate.evidence_snapshot.get("market_median_return") or 0.0)
    max_vol = max((max(0.0, w.vol_180) for w in windows.values()), default=0.0)
    allow = {str(x).upper() for x in (whitelist or windows.keys())}
    if ANCHOR not in allow:
        allow.add(ANCHOR)  # TREND_ONLY: BTC is always a candidate
    admitted: list[RankedCoin] = []
    for sym, win in windows.items():
        su = str(sym).upper()
        if su not in allow and not is_btc_symbol(su):
            continue
        if is_btc_symbol(su):
            role = "ANCHOR"
        elif su in CORE:
            role = "CORE"
        else:
            role = "LEADER"
        ok, why = hard_admit(
            win, direction=mandate.direction, btc_ret=btc_ret, btc_vol=btc_vol, role=role,
        )
        if not ok:
            continue
        sc = fit_score(win, direction=mandate.direction, btc_ret=btc_ret, market_median=med, max_vol=max_vol)
        admitted.append(RankedCoin(symbol=su, role=role, score=sc, ret_180s=win.ret, vol_180=win.vol_180, reasons=(why,)))
    admitted.sort(key=lambda r: (0 if r.role == "ANCHOR" else 1 if r.role == "CORE" else 2, -r.score))
    _ = sign
    return admitted


def select_basket(ranked: list[RankedCoin], mandate: TrendMandate) -> list[RankedCoin]:
    n = max(1, min(int(mandate.max_symbols or 1), 4))
    level = str(mandate.trend_level or "LOW").upper()
    if level == "LOW":
        n = min(n, 2)
    elif level == "MEDIUM":
        n = min(n, 3)
    else:
        n = min(n, 4)
    out: list[RankedCoin] = []
    anchor = next((r for r in ranked if r.role == "ANCHOR"), None)
    if anchor is not None:
        out.append(anchor)
    cores = [r for r in ranked if r.role == "CORE"]
    leaders = [r for r in ranked if r.role == "LEADER"]
    if level == "LOW":
        if cores:
            out.append(cores[0])
        elif leaders and len(out) < n:
            out.append(leaders[0])
    elif level == "MEDIUM":
        if cores:
            out.append(cores[0])
        if leaders and len(out) < n:
            out.append(leaders[0])
        elif len(cores) > 1 and len(out) < n:
            out.append(cores[1])
    else:
        if cores:
            out.append(cores[0])
        for ld in leaders[:2]:
            if len(out) < n:
                out.append(ld)
        if len(out) < n and len(cores) > 1:
            out.append(cores[1])
    # de-dup preserve order
    seen: set[str] = set()
    uniq: list[RankedCoin] = []
    for r in out:
        if r.symbol in seen:
            continue
        seen.add(r.symbol)
        uniq.append(r)
        if len(uniq) >= n:
            break
    return uniq
