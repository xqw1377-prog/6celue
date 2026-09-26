"""Event-time 3m coverage: last-bar-fresh is not window-complete.

Required MarketBreadth windows are EVENT-TIME slices
end_ts-4h..end_ts and end_ts-8h..end_ts where end_ts is the last
COMPLETED 3m event time. Do not pad with older bars to make last-N=80/160.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.orthogonal.btc_quality import BAR_3M_MS, bar_event_ts_ms
from engine.orthogonal.constants import (
    COVERAGE_RULE_VERSION,
    REASON_BAR_GAP_IN_REQUIRED_WINDOW,
    REASON_STARTUP_WARMUP_INCOMPLETE,
    env_int,
    is_btc_symbol,
)

WIN_4H_MS = 4 * 3600 * 1000
WIN_8H_MS = 8 * 3600 * 1000
EXPECTED_3M_4H = WIN_4H_MS // BAR_3M_MS  # 80
EXPECTED_3M_8H = WIN_8H_MS // BAR_3M_MS  # 160
REQUIRED_VOTER_COUNT = 23


def kline_open_ts(k: Any) -> int:
    if isinstance(k, (tuple, list)):
        try:
            return int(k[0] or 0)
        except (TypeError, ValueError):
            return 0
    if isinstance(k, dict):
        try:
            return int(k.get("timestamp") or k.get("t") or 0)
        except (TypeError, ValueError):
            return 0
    try:
        return int(k or 0)
    except (TypeError, ValueError):
        return 0


def kline_close_px(k: Any) -> float:
    if isinstance(k, (tuple, list)):
        try:
            return float(k[1] or 0.0)
        except (TypeError, ValueError):
            return 0.0
    if isinstance(k, dict):
        try:
            return float(k.get("close") or k.get("c") or 0.0)
        except (TypeError, ValueError):
            return 0.0
    return 0.0


def open_ts_list(rows: list[Any] | None) -> list[int]:
    out: list[int] = []
    seen: set[int] = set()
    for k in rows or []:
        ts = kline_open_ts(k)
        if ts > 0 and ts not in seen:
            seen.add(ts)
            out.append(ts)
    out.sort()
    return out


def latest_completed_ts(rows: list[Any] | None) -> int:
    opens = open_ts_list(rows)
    if not opens:
        return 0
    return bar_event_ts_ms(opens[-1])


@dataclass
class WindowReport:
    latest_completed_ts: int = 0
    window_start: int = 0
    window_end: int = 0
    expected_bars: int = 0
    actual_bars: int = 0
    gap_count: int = 0
    largest_gap: int = 0
    ok: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def validate_3m_window(
    rows: list[Any] | None,
    *,
    end_ts: int | None = None,
    window_ms: int = WIN_4H_MS,
) -> WindowReport:
    """Validate 3m continuity on event-time window (start, end].

    end_ts defaults to last completed 3m event time of rows.
    expected_bars = window_ms / 3m (80 or 160). Older bars outside the
    window must not pad a hole.
    """
    opens = open_ts_list(rows)
    ev_end = int(end_ts) if end_ts is not None else (bar_event_ts_ms(opens[-1]) if opens else 0)
    win_ms = int(window_ms)
    expected = max(0, win_ms // BAR_3M_MS)
    if ev_end <= 0 or expected <= 0:
        return WindowReport(
            latest_completed_ts=ev_end,
            expected_bars=expected,
            reason=REASON_BAR_GAP_IN_REQUIRED_WINDOW,
        )
    window_start = ev_end - win_ms
    window_end = ev_end
    want_events = [window_start + BAR_3M_MS * i for i in range(1, expected + 1)]
    have_events = {bar_event_ts_ms(ts) for ts in opens}
    present = [e for e in want_events if e in have_events]
    missing = [e for e in want_events if e not in have_events]
    gap_count = 0
    largest = 0
    run = 0
    for e in want_events:
        if e not in have_events:
            run += 1
            if run == 1:
                gap_count += 1
            if run > largest:
                largest = run
        else:
            run = 0
    ok = len(missing) == 0
    return WindowReport(
        latest_completed_ts=ev_end,
        window_start=window_start,
        window_end=window_end,
        expected_bars=expected,
        actual_bars=len(present),
        gap_count=gap_count,
        largest_gap=largest,
        ok=ok,
        reason="" if ok else REASON_BAR_GAP_IN_REQUIRED_WINDOW,
    )


def validate_required_windows(
    rows: list[Any] | None,
    *,
    end_ts: int | None = None,
) -> tuple[bool, WindowReport, WindowReport]:
    ev = int(end_ts) if end_ts is not None else latest_completed_ts(rows)
    r4 = validate_3m_window(rows, end_ts=ev, window_ms=WIN_4H_MS)
    r8 = validate_3m_window(rows, end_ts=ev, window_ms=WIN_8H_MS)
    return bool(r4.ok and r8.ok), r4, r8


def find_all_gap_ranges(
    rows: list[Any] | None,
    *,
    through_event_ts: int | None = None,
    from_open_ts: int | None = None,
) -> list[tuple[int, int]]:
    """All missing 3m OPEN ranges (inclusive start, inclusive last missing open).

    Scans the whole series (not tail-only). If through_event_ts is set,
    also include a tail hole up to that completed event.
    """
    opens = open_ts_list(rows)
    gaps: list[tuple[int, int]] = []
    if from_open_ts is not None and opens:
        first = opens[0]
        start = int(from_open_ts)
        if start > 0 and first - start >= BAR_3M_MS:
            gaps.append((start, first - BAR_3M_MS))
    for i in range(1, len(opens)):
        prev, cur = opens[i - 1], opens[i]
        if cur - prev > BAR_3M_MS:
            gaps.append((prev + BAR_3M_MS, cur - BAR_3M_MS))
    if through_event_ts is not None and through_event_ts > 0:
        last_open = opens[-1] if opens else 0
        need_last_open = int(through_event_ts) - BAR_3M_MS
        if last_open <= 0:
            start = int(through_event_ts) - WIN_8H_MS
            if start > 0 and need_last_open >= start:
                gaps.append((start, need_last_open))
        elif need_last_open - last_open >= BAR_3M_MS:
            gaps.append((last_open + BAR_3M_MS, need_last_open))
    return gaps


def window_return(
    rows: list[Any] | None,
    *,
    window_ms: int,
    end_ts: int | None = None,
) -> tuple[float | None, WindowReport]:
    """Close-to-close return on a complete event-time window, else None."""
    ev = int(end_ts) if end_ts is not None else latest_completed_ts(rows)
    rep = validate_3m_window(rows, end_ts=ev, window_ms=window_ms)
    if not rep.ok:
        return None, rep
    by_event: dict[int, float] = {}
    for k in rows or []:
        ts = kline_open_ts(k)
        if ts <= 0:
            continue
        by_event[bar_event_ts_ms(ts)] = kline_close_px(k)
    p1 = by_event.get(ev, 0.0)
    p0 = by_event.get(ev - int(window_ms), 0.0)
    if p0 <= 0 or p1 <= 0:
        bad = WindowReport(
            latest_completed_ts=rep.latest_completed_ts,
            window_start=rep.window_start,
            window_end=rep.window_end,
            expected_bars=rep.expected_bars,
            actual_bars=rep.actual_bars,
            gap_count=rep.gap_count,
            largest_gap=rep.largest_gap,
            ok=False,
            reason=REASON_BAR_GAP_IN_REQUIRED_WINDOW,
        )
        return None, bad
    return (p1 / p0 - 1.0), rep


def symbol_vote_coverage(
    rows: list[Any] | None,
    *,
    end_ts: int | None = None,
) -> tuple[str | None, str, WindowReport, WindowReport]:
    """Before a symbol votes: None vote + BAR_GAP if any required hole."""
    ok, r4, r8 = validate_required_windows(rows, end_ts=end_ts)
    if not ok:
        return None, REASON_BAR_GAP_IN_REQUIRED_WINDOW, r4, r8
    return "OK", "", r4, r8


@dataclass
class StartupWarmupState:
    btc_ready: bool = False
    coins_windows_complete: int = 0
    coins_required: int = REQUIRED_VOTER_COUNT
    htf_warmup_ok: bool = False
    watermark: int = 0
    watermark_aligned: bool = False
    new_rules_persisted: bool = False
    coverage_rule_version: str = COVERAGE_RULE_VERSION
    reason: str = REASON_STARTUP_WARMUP_INCOMPLETE

    @property
    def ok(self) -> bool:
        return (
            bool(self.btc_ready)
            and int(self.coins_windows_complete) >= int(self.coins_required)
            and bool(self.htf_warmup_ok)
            and bool(self.watermark_aligned)
            and int(self.watermark) > 0
            and bool(self.new_rules_persisted)
        )

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["ok"] = self.ok
        d["reason"] = "" if self.ok else REASON_STARTUP_WARMUP_INCOMPLETE
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "StartupWarmupState":
        d = d or {}
        return cls(
            btc_ready=bool(d.get("btc_ready")),
            coins_windows_complete=int(d.get("coins_windows_complete") or 0),
            coins_required=int(d.get("coins_required") or REQUIRED_VOTER_COUNT),
            htf_warmup_ok=bool(d.get("htf_warmup_ok")),
            watermark=int(d.get("watermark") or 0),
            watermark_aligned=bool(d.get("watermark_aligned")),
            new_rules_persisted=bool(d.get("new_rules_persisted")),
            coverage_rule_version=str(d.get("coverage_rule_version") or ""),
            reason=str(d.get("reason") or REASON_STARTUP_WARMUP_INCOMPLETE),
        )


def evaluate_startup_warmup(
    *,
    btc_ready: bool,
    coin_window_ok: dict[str, bool],
    htf_ready: dict[str, bool],
    watermarks: dict[str, int],
    new_rules_persisted: bool,
    coins_required: int = REQUIRED_VOTER_COUNT,
) -> StartupWarmupState:
    voters = {str(k).upper(): bool(v) for k, v in (coin_window_ok or {}).items() if not is_btc_symbol(k)}
    n_ok = sum(1 for v in voters.values() if v)
    htf_ok = True
    if htf_ready:
        ready_n = sum(1 for k, v in htf_ready.items() if (not is_btc_symbol(k)) and v)
        need = min(int(coins_required), max(1, len([k for k in htf_ready if not is_btc_symbol(k)])))
        htf_ok = ready_n >= need
    coin_marks = [
        int(v or 0)
        for k, v in (watermarks or {}).items()
        if int(v or 0) > 0 and not is_btc_symbol(k)
    ]
    btc_marks = [
        int(v or 0)
        for k, v in (watermarks or {}).items()
        if int(v or 0) > 0 and is_btc_symbol(k)
    ]
    marks = coin_marks or [int(v or 0) for _k, v in (watermarks or {}).items() if int(v or 0) > 0]
    wm = min(marks) if marks else 0
    # 23 complete event-time windows is the hole check. Load-time tip
    # spread is not a missing-bar hole.
    # 币间 watermark 离散度 ≤1 bar（单 bar 容差）：某币领先 ≥2 bar 说明
    # 其余币有洞/滞后，不得判对齐。BTC 为独立观察流，由 btc_ok 单独判。
    coin_spread_ok = (not coin_marks) or (max(coin_marks) - wm) <= BAR_3M_MS
    coin_aligned = int(n_ok) >= int(coins_required) and wm > 0 and coin_spread_ok
    btc_ok = True
    if btc_marks and wm > 0:
        btc_ok = max(btc_marks) >= (wm - BAR_3M_MS)
    aligned = bool(coin_aligned and btc_ok)
    st = StartupWarmupState(
        btc_ready=bool(btc_ready),
        coins_windows_complete=n_ok,
        coins_required=int(coins_required),
        htf_warmup_ok=bool(htf_ok),
        watermark=int(wm),
        watermark_aligned=bool(aligned),
        new_rules_persisted=bool(new_rules_persisted),
        coverage_rule_version=COVERAGE_RULE_VERSION,
    )
    st.reason = "" if st.ok else REASON_STARTUP_WARMUP_INCOMPLETE
    return st


def apply_startup_warmup_result(rt: Any, stw: StartupWarmupState) -> bool:
    ok = bool(stw.ok)
    rt.startup_warmup_ok = ok
    try:
        rt.coverage_rule_version = COVERAGE_RULE_VERSION
    except Exception:
        pass
    if not ok:
        try:
            rt.portfolio.state.effective_engine = "NONE"
        except Exception:
            pass
    return ok


def coverage_min_votes() -> int:
    return max(1, env_int("V5_ORTHO_BREADTH_MIN", 8))


def valid_voter_coverage_ok(n_valid: int, *, min_n: int | None = None) -> bool:
    need = int(min_n) if min_n is not None else coverage_min_votes()
    return int(n_valid) >= need
