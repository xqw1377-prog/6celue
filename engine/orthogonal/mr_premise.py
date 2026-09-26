"""P0 MR premise gate. Defense only.

P0 OFF proves hourly_direction = NONE.
It does not prove market_regime = TRUE_RANGE.

3m/15m may close reverse MR early. They never grant TREND.
The closed MP program stays disconnected from live.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from engine.orthogonal.constants import env_float, env_int, env_truthy

STATUS_VALID = "VALID"
STATUS_UNPROVEN = "UNPROVEN"
STATUS_WEAK = "WEAK"
STATUS_BROKEN = "BROKEN"
STATUS_UNKNOWN = "UNKNOWN"
PERM_ALLOW = "ALLOW"
PERM_DENY = "DENY"
POLICY_NONE = "NONE"
POLICY_HEMOSTASIS = "CONSERVATIVE_HEMOSTASIS"
WINDOW_TICKER_24H = "BINANCE_TICKER_24H"
WINDOW_BTC_4H = "BTC_RET_4H"
WINDOW_CHOP_3M_4H = "3M_FLIPS_IN_4H"
WINDOW_RAIL_3M = "BTC_3M_4H_RAILS"
WINDOW_M15 = "BTC_15M_FROM_3M"

BARS_3M_4H = 80
BARS_3M_15M = 5


def premise_enabled() -> bool:
    return env_truthy("V5_P0_MR_PREMISE", "1")


@dataclass(frozen=True)
class PremiseSnapshot:
    status: str = STATUS_UNKNOWN
    witnesses: tuple[str, ...] = ()
    reason: str = "UNTICKED"
    lean: str = "NONE"
    grants_trend_entry: bool = False
    close_policy: str = POLICY_NONE
    windows: tuple[str, ...] = ()
    judgment_verified: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


def _empty(status: str, reason: str) -> PremiseSnapshot:
    return PremiseSnapshot(status=status, reason=str(reason or status))


def _share(n_up: int, n_down: int, n_valid: int) -> tuple[str, float]:
    n = int(n_valid or 0)
    if n <= 0:
        return "NONE", 0.0
    if int(n_down) >= int(n_up):
        return "DOWN", float(n_down) / float(n)
    return "UP", float(n_up) / float(n)


def _ret_side(ret: float, min_r: float) -> str:
    r = float(ret or 0.0)
    if r <= -min_r:
        return "DOWN"
    if r >= min_r:
        return "UP"
    return "NONE"


def _mid_ok(side: str, median_ret: float, median_min: float) -> bool:
    mid = float(median_ret or 0.0)
    if side == "DOWN":
        return mid <= -median_min
    if side == "UP":
        return mid >= median_min
    return False


def _box(
    rows: list[tuple[int, float, float, float, float, float]],
) -> tuple[float, float]:
    highs = [float(r[2] or 0.0) for r in rows if float(r[2] or 0.0) > 0.0]
    lows = [float(r[3] or 0.0) for r in rows if float(r[3] or 0.0) > 0.0]
    if not highs or not lows:
        return 0.0, 0.0
    return max(highs), min(lows)


def _boundary_walk(
    rows: list[tuple[int, float, float, float, float, float]],
    *,
    move_min: float,
) -> str:
    """Both 4H rails migrated the same way vs the prior 4H window."""
    if len(rows) < BARS_3M_4H * 2:
        return ""
    old_h, old_l = _box(rows[-BARS_3M_4H * 2 : -BARS_3M_4H])
    new_h, new_l = _box(rows[-BARS_3M_4H:])
    if old_h <= 0 or old_l <= 0 or new_h <= 0 or new_l <= 0:
        return ""
    up = (new_h / old_h - 1.0) >= move_min and (new_l / old_l - 1.0) >= move_min
    down = (1.0 - new_h / old_h) >= move_min and (1.0 - new_l / old_l) >= move_min
    if up and not down:
        return "BOUNDARY_WALK_UP"
    if down and not up:
        return "BOUNDARY_WALK_DOWN"
    return ""


def _along_rail(
    rows: list[tuple[int, float, float, float, float, float]],
    *,
    need: int = 12,
    look: int = 20,
    outer: float = 0.20,
) -> str:
    if len(rows) < BARS_3M_4H:
        return ""
    h4, l4 = _box(rows[-BARS_3M_4H:])
    span = h4 - l4
    if h4 <= 0 or l4 <= 0 or span <= 0:
        return ""
    closes = [float(r[4] or 0.0) for r in rows[-look:] if float(r[4] or 0.0) > 0.0]
    if len(closes) < look:
        return ""
    hi_band = h4 - span * outer
    lo_band = l4 + span * outer
    n_hi = sum(1 for c in closes if c >= hi_band)
    n_lo = sum(1 for c in closes if c <= lo_band)
    if n_hi >= need and n_hi > n_lo:
        return "ALONG_RAIL_UP"
    if n_lo >= need and n_lo > n_hi:
        return "ALONG_RAIL_DOWN"
    return ""


def _failed_reclaim(
    rows: list[tuple[int, float, float, float, float, float]],
) -> str:
    """Broke the prior 4H rail and the last 20 3m closes never took the mid back."""
    if len(rows) < BARS_3M_4H:
        return ""
    prior = rows[-BARS_3M_4H:-20] if len(rows) >= BARS_3M_4H else rows[:-20]
    later = rows[-20:]
    if len(prior) < 24 or len(later) < 16:
        return ""
    h_prev, l_prev = _box(prior)
    if h_prev <= 0 or l_prev <= 0 or h_prev <= l_prev:
        return ""
    mid = 0.5 * (h_prev + l_prev)
    closes = [float(r[4] or 0.0) for r in later if float(r[4] or 0.0) > 0.0]
    if len(closes) < 16:
        return ""
    broke_hi = any(c > h_prev for c in closes)
    broke_lo = any(c < l_prev for c in closes)
    if broke_hi and min(closes) > mid:
        return "FAILED_RECLAIM_UP"
    if broke_lo and max(closes) < mid:
        return "FAILED_RECLAIM_DOWN"
    return ""


def _m15_grind(
    rows: list[tuple[int, float, float, float, float, float]],
    *,
    net_min: float,
) -> str:
    """Last hour of 15m closes keep printing the same way. Not a TREND grant."""
    closes = [float(r[4] or 0.0) for r in rows if float(r[4] or 0.0) > 0.0]
    if len(closes) < BARS_3M_15M * 4:
        return ""
    m15 = closes[-(BARS_3M_15M * 4) :]
    buckets = [m15[i + BARS_3M_15M - 1] for i in range(0, len(m15), BARS_3M_15M)]
    if len(buckets) < 4:
        return ""
    rets: list[float] = []
    for i in range(1, len(buckets)):
        prev = buckets[i - 1]
        if prev <= 0:
            return ""
        rets.append(buckets[i] / prev - 1.0)
    if len(rets) < 3:
        return ""
    if all(r > 0 for r in rets) and abs(buckets[-1] / buckets[0] - 1.0) >= net_min:
        return "M15_GRIND_UP"
    if all(r < 0 for r in rets) and abs(1.0 - buckets[-1] / buckets[0]) >= net_min:
        return "M15_GRIND_DOWN"
    return ""


def _lean_from(witnesses: list[str]) -> str:
    names = [str(w or "") for w in (witnesses or [])]
    has_24_up = any(w.startswith("PROPAGATION_24H_UP") for w in names)
    has_24_down = any(w.startswith("PROPAGATION_24H_DOWN") for w in names)
    # 24h book is the lean. A single 3m reclaim/walk of the other color
    # must not cancel a one-sided breadth tape into lean NONE.
    if has_24_down and not has_24_up:
        return "DOWN"
    if has_24_up and not has_24_down:
        return "UP"
    up = sum(1 for w in names if w.endswith("_UP"))
    down = sum(1 for w in names if w.endswith("_DOWN"))
    if up > down:
        return "UP"
    if down > up:
        return "DOWN"
    return "NONE"


def classify_mr_premise(
    *,
    fresh: bool,
    n_valid: int,
    n_up: int = 0,
    n_down: int = 0,
    median_ret: float = 0.0,
    chop_4h: bool = False,
    h1_major: str = "NONE",
    h1_small: str = "NONE",
    btc_ret_24h: float = 0.0,
    btc_ret_4h: float = 0.0,
    ohlcv_3m: list[tuple[int, float, float, float, float, float]] | None = None,
) -> PremiseSnapshot:
    """UNPROVEN / VALID / WEAK / BROKEN / UNKNOWN. Never GRANT_TREND_ENTRY.

    Absence of BROKEN is UNPROVEN, not VALID.
    24h ticker breadth alone is not enough to prove both MR sides are dead.
    """
    if not premise_enabled():
        return _empty(STATUS_UNPROVEN, "PREMISE_GATE_OFF")
    min_valid = max(1, env_int("V5_P0_GUARD_MIN_VALID", 16))
    if not fresh or int(n_valid or 0) < min_valid:
        return _empty(
            STATUS_UNKNOWN,
            f"DATA_NOT_FRESH(valid={int(n_valid or 0)}<{min_valid},fresh={bool(fresh)})",
        )

    on_share = env_float("V5_P0_GUARD_ON_SHARE", 0.70)
    median_min = env_float("V5_P0_GUARD_MEDIAN_MIN", 0.004)
    ret4_min = env_float("V5_P0_MR_4H_RET_MIN", 0.004)
    walk_min = env_float("V5_P0_MR_BOUNDARY_MOVE", 0.004)
    m15_min = env_float("V5_P0_MR_M15_NET", 0.004)

    side, share = _share(int(n_up or 0), int(n_down or 0), int(n_valid or 0))
    btc4 = _ret_side(btc_ret_4h, ret4_min)
    witnesses: list[str] = []
    windows: list[str] = []
    strong = False

    hourly = str(h1_major or "NONE")
    if hourly not in {"UP", "DOWN"}:
        hourly = str(h1_small or "NONE")
    # 24h breadth is the lean. An hourly-small bounce must not suppress
    # PROPAGATION_24H on a one-sided tape (21/24 red + h1_small UP).
    prop_24 = (
        bool(chop_4h)
        and side in {"UP", "DOWN"}
        and share >= on_share
        and _mid_ok(side, median_ret, median_min)
    )
    if prop_24:
        witnesses.append(f"PROPAGATION_24H_{side}")
        windows.extend((WINDOW_CHOP_3M_4H, WINDOW_TICKER_24H))
        if btc4 == side:
            witnesses.append(f"PROPAGATION_4H_{side}")
            windows.append(WINDOW_BTC_4H)
            strong = True

    rows = list(ohlcv_3m or [])
    walk = _boundary_walk(rows, move_min=walk_min)
    if walk:
        witnesses.append(walk)
        windows.append(WINDOW_RAIL_3M)
    along = _along_rail(rows)
    if along:
        witnesses.append(along)
        windows.append(WINDOW_RAIL_3M)
    reclaim = _failed_reclaim(rows)
    if reclaim:
        witnesses.append(reclaim)
        windows.append(WINDOW_RAIL_3M)
    grind = _m15_grind(rows, net_min=m15_min)
    if grind:
        witnesses.append(grind)
        windows.append(WINDOW_M15)

    if walk and along:
        strong = True
    if walk and reclaim:
        strong = True
    if along and reclaim:
        strong = True

    lean = _lean_from(witnesses)
    n = len(witnesses)
    uniq_win = tuple(dict.fromkeys(windows))
    if strong or n >= 2:
        return PremiseSnapshot(
            status=STATUS_BROKEN,
            witnesses=tuple(witnesses),
            reason="MR_PREMISE_BROKEN(" + ",".join(witnesses) + ")",
            lean=lean,
            close_policy=POLICY_HEMOSTASIS,
            windows=uniq_win,
        )
    if n == 1:
        return PremiseSnapshot(
            status=STATUS_WEAK,
            witnesses=tuple(witnesses),
            reason="MR_PREMISE_WEAK(" + ",".join(witnesses) + ")",
            lean=lean,
            windows=uniq_win,
        )
    if bool(chop_4h) and share < on_share:
        return PremiseSnapshot(
            status=STATUS_VALID,
            reason="MR_PREMISE_VALID(CHOP_AND_MIXED_BOOK)",
            windows=(WINDOW_CHOP_3M_4H, WINDOW_TICKER_24H),
        )
    return PremiseSnapshot(
        status=STATUS_UNPROVEN,
        reason="MR_PREMISE_UNPROVEN(NO_POSITIVE_RANGE)",
        windows=(WINDOW_TICKER_24H,),
    )


def mr_permissions(
    *,
    guard_state: str,
    premise: PremiseSnapshot,
) -> tuple[str, str, str, str]:
    """mr_long, mr_short, trend_long, trend_short. TREND stays DENY.

    Hemostasis closes reverse-range inventory. It is not a proof that the
    with-lean MR side is invalid. BROKEN+DOWN therefore allows SHORT the
    same way WEAK+DOWN does. Lean NONE still fail-closes both.
    """
    trend_l = trend_s = PERM_DENY
    st = str(guard_state or "")
    prem = str(premise.status or STATUS_UNKNOWN)
    lean = str(premise.lean or "NONE")
    if st in {"TRANSITION_LOCK", "STALE"}:
        return PERM_DENY, PERM_DENY, trend_l, trend_s
    if prem == STATUS_UNKNOWN:
        return PERM_DENY, PERM_DENY, trend_l, trend_s
    if prem == STATUS_BROKEN:
        if lean == "UP":
            return PERM_ALLOW, PERM_DENY, trend_l, trend_s
        if lean == "DOWN":
            return PERM_DENY, PERM_ALLOW, trend_l, trend_s
        return PERM_DENY, PERM_DENY, trend_l, trend_s
    if st == "DIRECTIONAL_UP":
        return PERM_ALLOW, PERM_DENY, trend_l, trend_s
    if st == "DIRECTIONAL_DOWN":
        return PERM_DENY, PERM_ALLOW, trend_l, trend_s
    # OFF + WEAK is not true-range. A 24h lean is enough to deny the
    # counter-lean MR side (the ORDI short-into-a-24-green-book hole).
    if prem == STATUS_WEAK:
        if lean == "UP":
            return PERM_ALLOW, PERM_DENY, trend_l, trend_s
        if lean == "DOWN":
            return PERM_DENY, PERM_ALLOW, trend_l, trend_s
    return PERM_ALLOW, PERM_ALLOW, trend_l, trend_s

