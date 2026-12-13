"""Orthogonal runtime: persist + shadow jsonl + optional live permission.

Shadow remains fail-open. ENFORCE consumption is fail-closed in live_gate.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from engine.orthogonal.btc_beta import BtcBetaBook
from engine.orthogonal.btc_shock import BTCShockMachine
from engine.orthogonal.coin_trend import CoinTrendMachine, evidence_from_htf_snap
from engine.orthogonal.market_breadth import MarketBreadthMachine
from engine.orthogonal.permission import OrthogonalPermission, combine_permission
from engine.orthogonal.position_directive import PositionDirectiveBook
from engine.orthogonal.btc_quality import get_btc_quality, reset_btc_quality_for_tests
from engine.orthogonal.current_entry_gate import dir_from_ret
from engine.orthogonal.position_provenance import ProvenanceBook
from engine.orthogonal.constants import (
    HARD_FAST_REVERSE,
    RULE_VERSION,
    SHOCK_DOWN,
    SHOCK_UP,
    STAGE_FULL,
    STAGE_H1,
    STAGE_M15,
    STAGE_PROBE,
    BTC_Q_READY,
    DIR_INSUFFICIENT,
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    ENTRY_BLOCKED,
    GATE_BLOCK,
    GATE_PROBE_ONLY,
    GATE_UNKNOWN,
    REASON_BTC_DATA_UNKNOWN,
    REASON_BREADTH_DETERIORATING,
    REASON_INSUFFICIENT_COVERAGE,
    REASON_BAR_GAP_IN_REQUIRED_WINDOW,
    REASON_BREADTH_COVERAGE_INSUFFICIENT,
    REASON_STARTUP_WARMUP_INCOMPLETE,
    COVERAGE_RULE_VERSION,
    enforce_enabled,
    env_int,
    is_btc_symbol,
    p1_enabled,
    p2_enabled,
    portfolio_enforce_enabled,
    portfolio_regime_active,
    shadow_enabled,
)
from engine.orthogonal.constants import DIR_HOLD, ENTRY_FAST_PROBE, ENTRY_MR_EDGE, ENTRY_NORMAL, env_float
from engine.orthogonal.coverage import apply_startup_warmup_result, evaluate_startup_warmup
from engine.orthogonal.portfolio_regime import (
    PortfolioRegimeClassifier,
    eligibility_to_permission,
    filter_symbol_eligibility,
)


_LOCK = threading.Lock()
logger = logging.getLogger("engine.orthogonal.runtime")
_RUNTIME: "OrthogonalRuntime | None" = None
_LAST_SHADOW_KEY: dict[str, str] = {}
_LAST_PERM: dict[str, OrthogonalPermission] = {}
_LAST_PORTFOLIO_KEY: str = ""
_LAST_PORTFOLIO_DECISION = None
_PROBE_OPEN: dict[str, bool] = {}
_STAGE: dict[str, str] = {}
_STAGE_BARS: dict[str, int] = {}
_LAST_EVENT_TS: dict[str, int] = {}
_COVERAGE_HOLE: dict[str, bool] = {}
_LIVE_SETTLED: dict[str, bool] = {}
_HOLE_RECOVERY_STREAK: dict[str, int] = {}


def _hole_recovery_bars() -> int:
    """Consecutive clean closed bars required to clear a latched coverage hole.

    Fail-closed until then; 0/1 disables recovery (legacy latch-forever behavior).
    """
    try:
        return max(0, int(os.environ.get("V5_ORTHO_HOLE_RECOVERY_BARS", "5") or 5))
    except (TypeError, ValueError):
        return 5


class OrthogonalRuntime:
    def __init__(self) -> None:
        self.coins: dict[str, CoinTrendMachine] = {}
        self.breadth = MarketBreadthMachine()
        self.shock = BTCShockMachine()
        self.book = PositionDirectiveBook()
        self.beta = BtcBetaBook()
        self.portfolio = PortfolioRegimeClassifier()
        self.btc_quality = get_btc_quality()
        self.lots = ProvenanceBook()
        from engine.orthogonal.decision_engine import DecisionEngine
        from engine.orthogonal.major_trend import MajorTrendDetector
        from engine.orthogonal.rolling_book import RollingBook
        self.book_ticks = RollingBook()
        self.major_trend = MajorTrendDetector()
        self.decision = DecisionEngine()
        self._loaded_from: str = ""
        self.caches_need_recompute = False
        self.startup_warmup_ok = False
        self.coverage_rule_version = COVERAGE_RULE_VERSION
        self.btc_ret_4h = 0.0
        self.btc_ret_8h = 0.0
        self.btc_ret_18h = 0.0
        self.btc_ret_24h = 0.0
        self.ticker_24h_pct: dict[str, float] = {}
        self.btc_last_px = 0.0
        self.btc_low_24h = 0.0
        self.btc_high_24h = 0.0

    def coin(self, symbol: str) -> CoinTrendMachine:
        s = str(symbol or "").upper()
        m = self.coins.get(s)
        if m is None:
            m = CoinTrendMachine(s)
            self.coins[s] = m
        return m

    def to_persist(self) -> dict[str, Any]:
        from engine.orthogonal.relative_strength import to_persist as relative_strength_to_persist

        return {
            "rule_version": RULE_VERSION,
            "coins": {k: v.state.to_dict() for k, v in self.coins.items()},
            "breadth": self.breadth.to_persist(),
            "shock": self.shock.to_persist(),
            "directives": self.book.to_persist(),
            "beta": self.beta.to_persist(),
            "portfolio": self.portfolio.to_persist(),
            "btc_quality": self.btc_quality.to_persist(),
            "lots": self.lots.to_persist(),
            "major_trend": self.major_trend.to_persist(),
            "decision": self.decision.to_persist(),
            "coverage_rule_version": COVERAGE_RULE_VERSION,
            "startup_warmup_ok": bool(self.startup_warmup_ok),
            "probe_open": {k: True for k, v in _PROBE_OPEN.items() if v},
            "stage": dict(_STAGE),
            "stage_bars": dict(_STAGE_BARS),
            "relative_strength": relative_strength_to_persist(),
        }

    def load_persist(self, d: dict[str, Any] | None) -> None:
        from engine.orthogonal.relative_strength import load_persist as load_relative_strength

        d = d or {}
        self.coins = {}
        for k, v in (d.get("coins") or {}).items():
            from engine.orthogonal.coin_trend import CoinTrendState
            self.coins[str(k).upper()] = CoinTrendMachine(
                str(k).upper(), CoinTrendState.from_dict(v)
            )
        self.breadth.load_persist(d.get("breadth"))
        incoming_s = d.get("shock")
        inc_s = int((incoming_s or {}).get("last_bar_ts") or 0)
        cur_s = int(getattr(self.shock, "_last_bar_ts", 0) or 0)
        if inc_s >= cur_s:
            self.shock.load_persist(incoming_s)
        self.book.load_persist(d.get("directives"))
        self.beta.load_persist(d.get("beta"))
        self.portfolio.load_persist(d.get("portfolio"))
        incoming_q = d.get("btc_quality") or {}
        inc_ts = int((incoming_q or {}).get("last_btc_ts") or 0)
        cur_ts = int(self.btc_quality.state.last_btc_ts or 0)
        if inc_ts >= cur_ts:
            self.btc_quality.load_persist(incoming_q)
        self.lots.load_persist(d.get("lots"))
        try:
            self.major_trend.load_persist(d.get("major_trend"))
        except Exception:
            pass
        try:
            self.decision.load_persist(d.get("decision"))
        except Exception:
            pass
        incoming_cov = str(d.get("coverage_rule_version") or "")
        self.startup_warmup_ok = bool(d.get("startup_warmup_ok")) and incoming_cov == COVERAGE_RULE_VERSION
        # Leftover TREND_UP from disk never authorizes opens during warmup.
        if not self.startup_warmup_ok:
            try:
                self.portfolio.state.effective_engine = ENGINE_NONE
            except Exception:
                pass
        _PROBE_OPEN.clear()
        from engine.orthogonal.position_provenance import fast_probe_must_exit
        for k, v in (d.get("probe_open") or {}).items():
            if not v:
                continue
            ku = str(k).upper()
            lot = self.lots.get(ku) or self.lots.get(ku.replace("USDT", ""))
            if fast_probe_must_exit(lot):
                _PROBE_OPEN[ku] = True
        _STAGE.clear()
        _STAGE.update({str(k).upper(): str(v) for k, v in (d.get("stage") or {}).items()})
        _STAGE_BARS.clear()
        _STAGE_BARS.update({str(k).upper(): int(v or 0) for k, v in (d.get("stage_bars") or {}).items()})
        load_relative_strength(d.get("relative_strength"))

    def persist_path(self, state_dir: Path) -> Path:
        return Path(state_dir) / "orthogonal_state.json"

    def save(self, state_dir: Path) -> None:
        p = self.persist_path(state_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.to_persist(), ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)

    def load(self, state_dir: Path) -> None:
        p = self.persist_path(state_dir)
        key = str(p)
        if key == self._loaded_from:
            return
        if p.is_file():
            try:
                self.load_persist(json.loads(p.read_text(encoding="utf-8")))
            except Exception:
                pass
        self._loaded_from = key


def get_runtime() -> OrthogonalRuntime:
    global _RUNTIME
    with _LOCK:
        if _RUNTIME is None:
            _RUNTIME = OrthogonalRuntime()
        return _RUNTIME


def reset_runtime_for_tests() -> None:
    global _RUNTIME, _LAST_PORTFOLIO_DECISION, _LAST_PORTFOLIO_KEY
    with _LOCK:
        reset_btc_quality_for_tests()
        _RUNTIME = OrthogonalRuntime()
        _LAST_SHADOW_KEY.clear()
        _LAST_PERM.clear()
        _LAST_PORTFOLIO_KEY = ""
        _LAST_PORTFOLIO_DECISION = None
        _PROBE_OPEN.clear()
        _STAGE.clear()
        _STAGE_BARS.clear()
        _LAST_EVENT_TS.clear()
        _COVERAGE_HOLE.clear()
        _HOLE_RECOVERY_STREAK.clear()
        _LIVE_SETTLED.clear()
        try:
            from engine.orthogonal.directional_guard import DirectionalGuardManager
            DirectionalGuardManager.reset()
        except Exception:
            pass
        try:
            from engine.orthogonal.relative_strength import reset_for_tests
            reset_for_tests()
        except Exception:
            pass
        try:
            _RUNTIME.caches_need_recompute = False
            _RUNTIME.startup_warmup_ok = False
        except Exception:
            pass


def cache_ticker_24h(rows: dict[str, Any] | None) -> int:
    """Store Binance /fapi/v1/ticker/24hr priceChangePercent as fractions.

    This is the P0 24-coin book: red = down, green = up, BTC included.
    """
    rt = get_runtime()
    pcts: dict[str, float] = {}
    last_px = 0.0
    low_px = 0.0
    high_px = 0.0
    for raw, row in (rows or {}).items():
        if not isinstance(row, dict):
            continue
        sym = str(raw or "").upper().strip()
        if not sym:
            continue
        try:
            pct = float(row.get("priceChangePercent") or 0.0)
        except (TypeError, ValueError):
            continue
        pcts[sym] = pct / 100.0
        if is_btc_symbol(sym):
            try:
                last_px = float(row.get("lastPrice") or 0.0)
            except (TypeError, ValueError):
                last_px = 0.0
            try:
                low_px = float(row.get("lowPrice") or 0.0)
            except (TypeError, ValueError):
                low_px = 0.0
            try:
                high_px = float(row.get("highPrice") or 0.0)
            except (TypeError, ValueError):
                high_px = 0.0
    if not pcts:
        return 0
    rt.ticker_24h_pct = pcts
    btc = pcts.get("BTCUSDT")
    if btc is not None:
        rt.btc_ret_24h = float(btc)
    if last_px > 0:
        rt.btc_last_px = last_px
    if low_px > 0:
        rt.btc_low_24h = low_px
    if high_px > 0:
        rt.btc_high_24h = high_px
    return len(pcts)


def _cache_btc_rets(rt: OrthogonalRuntime, snap: Any) -> None:
    if snap is None:
        return
    try:
        rt.btc_ret_4h = _f(getattr(snap, "ret_4h", 0.0))
        rt.btc_ret_8h = _f(getattr(snap, "ret_8h", 0.0))
        if "BTCUSDT" not in (getattr(rt, "ticker_24h_pct", None) or {}):
            rt.btc_ret_24h = _f(getattr(snap, "ret_24h", 0.0))
    except Exception:
        pass
    try:
        from engine.live.btc_observer import recent_closes
        xs = recent_closes(400)
        if len(xs) >= 361 and xs[-361] > 0 and xs[-1] > 0:
            rt.btc_ret_18h = xs[-1] / xs[-361] - 1.0
    except Exception:
        pass


def seed_coin_trends_from_agents(agents: dict[str, Any] | None) -> int:
    """Rebuild CoinTrend from warmed HTF so a restart save cannot wipe the book."""
    rt = get_runtime()
    n = 0
    for raw, ag in (agents or {}).items():
        sym = str(raw or "").upper()
        if not sym:
            continue
        try:
            htf = getattr(getattr(ag, "trader", None), "_htf", None)
            snap = htf.snapshot() if htf is not None else None
        except Exception:
            snap = None
        if is_btc_symbol(sym):
            _cache_btc_rets(rt, snap)
            continue
        ev = evidence_from_htf_snap(sym, snap) if snap is not None else None
        if ev is None or not ev.sufficient:
            continue
        rt.coin(sym).update(ev)
        n += 1
    return n


def stamp_open_lot(trader: Any, *, origin_engine: str, entry_mode: str, entry_direction: str) -> None:
    """Persist origin tags onto the open lot. Never infer later from current labels."""
    pos = getattr(trader, "_position", None)
    if pos is None:
        return
    rt = get_runtime()
    perm = last_permission(str(getattr(trader, "coin", "") or "") + "USDT") or last_permission(
        str(getattr(trader, "symbol", "") or "")
    )
    from engine.orthogonal.position_provenance import stamp_from_open
    lot = stamp_from_open(
        symbol=str(getattr(trader, "coin", "") or getattr(trader, "symbol", "") or ""),
        origin_engine=origin_engine,
        entry_mode=entry_mode,
        entry_direction=entry_direction,
        permission_snapshot_id=str(getattr(perm, "state_snapshot_version", "") or "") if perm else "",
        portfolio_regime=str(getattr(last_portfolio_decision(), "portfolio_regime", "") or "") if last_portfolio_decision() else "",
        confirmation_source=str(getattr(rt.breadth.state, "confirmation_source", "") or ""),
        fast_transition_id=str(getattr(rt.shock.state, "event_id", "") or ""),
        opened_at=float(getattr(pos, "entry_time", 0.0) or 0.0),
    )
    rt.lots.put(lot)
    rt.lots.apply_to_position(pos, lot)


def restore_adopted_lot(trader: Any, *, tags: dict | None = None) -> None:
    pos = getattr(trader, "_position", None)
    if pos is None:
        return
    rt = get_runtime()
    symbol = str(getattr(trader, "coin", "") or getattr(trader, "symbol", "") or "")
    lot = rt.lots.restore(symbol, tags)
    rt.lots.apply_to_position(pos, lot)
    if lot.is_legacy:
        try:
            from engine.orthogonal.constants import DIR_PROTECT
            rt.book.tighten(symbol, str(getattr(getattr(pos, "side", None), "value", "") or ""), DIR_PROTECT, reason="POSITION_PROVENANCE_UNKNOWN")
        except Exception:
            pass


def last_permission(symbol: str) -> OrthogonalPermission | None:

    return _LAST_PERM.get(str(symbol or "").upper())


def last_portfolio_decision():
    return _LAST_PORTFOLIO_DECISION


def last_major_trend():
    try:
        return get_runtime().major_trend.last
    except Exception:
        return None


def last_decision_v2():
    try:
        return get_runtime().decision.last
    except Exception:
        return None


def _btc_3m_rows() -> list:
    try:
        from engine.live.btc_observer import recent_ohlcv

        return list(recent_ohlcv(16) or [])
    except Exception:
        return []


def _post_impulse_kwargs(rt: OrthogonalRuntime) -> dict[str, Any]:
    """BTC impulse and reversal facts for the portfolio engine judgment."""
    phase = ""
    direction = ""
    state = ""
    disp = 0.0
    h1_last = 0.0
    h1_known = False
    try:
        from engine.btc_reversal import BtcReversalManager

        rv = BtcReversalManager.get().snapshot()
        state = str(getattr(rv, "state", "") or "")
        direction = str(getattr(rv, "direction", "") or "")
        disp = float(getattr(rv, "disp_mag", 0.0) or 0.0)
        if state.startswith("CONFIRMED_"):
            phase = "CONFIRMED"
        elif state.startswith("CONFIRMING_"):
            phase = "CONFIRMING"
        elif state.startswith("CANDIDATE_"):
            phase = "CANDIDATE"
    except Exception:
        phase = direction = state = ""
        disp = 0.0
    try:
        from engine.orthogonal.btc_h1_clock import snapshot_from_observer

        clock = snapshot_from_observer()
        h1_last = float(getattr(clock, "last_ret", 0.0) or 0.0)
        h1_known = int(getattr(clock, "n_h1", 0) or 0) >= 2
    except Exception:
        h1_last = 0.0
        h1_known = False
    return {
        "btc_ret_24h": float(getattr(rt, "btc_ret_24h", 0.0) or 0.0),
        "btc_ret_4h": float(getattr(rt, "btc_ret_4h", 0.0) or 0.0),
        "reversal_phase": phase,
        "reversal_direction": direction,
        "reversal_state": state,
        "reversal_disp_pct": disp,
        "h1_last_ret": h1_last,
        "h1_known": h1_known,
        "ohlcv_3m": _btc_3m_rows(),
    }


def apply_major_trend_tick(
    *,
    as_of_ms: int,
    state_dir: Path | None = None,
    symbols: list[str] | None = None,
    positions: list | None = None,
    unknown_symbols: list | None = None,
    positions_query_ok: bool = True,
    positions_source: str = "exchange",
) -> Any:
    """Re-evaluate rolling detector and refresh portfolio + permissions.

    Only writes a new PortfolioDecision when the detector is non-idle or
    just left a latched event, so RANGE/MR on the 3m path is not overwritten
    by an idle tick.
    """
    from engine.orthogonal.major_trend import MT_IDLE, MT_UNKNOWN, major_trend_enabled

    if not major_trend_enabled():
        return None
    rt = get_runtime()
    snap = rt.major_trend.evaluate(rt.book_ticks, int(as_of_ms or 0))
    from engine.orthogonal.decision_engine import DE_MR, DecisionEngine
    _ = DecisionEngine
    dec_v2 = rt.decision.step(
        snap,
        positions=positions or (),
        unknown_symbols=unknown_symbols or (),
        data_ready=True,
        as_of_ms=int(as_of_ms or 0),
        positions_query_ok=positions_query_ok,
        positions_source=positions_source,
    )
    if not portfolio_regime_active():
        return snap
    if (
        snap.state in {MT_IDLE, MT_UNKNOWN}
        and not snap.just_exited
        and str(getattr(dec_v2, "state", "") or "") in {DE_MR, ""}
    ):
        return snap
    global _LAST_PORTFOLIO_DECISION
    cons_ev = None
    if state_dir is not None:
        try:
            from engine.regime_trace import conservative_evidence_from_snapshot, read_regime_live_snapshot
            cons_ev = conservative_evidence_from_snapshot(read_regime_live_snapshot(state_dir))
        except Exception:
            cons_ev = None
    if symbols:
        for s in symbols:
            rt.coin(str(s or "").upper())
    portfolio_dec = rt.portfolio.update(
        breadth=rt.breadth.state,
        shock=rt.shock.state,
        coins=rt.coins,
        bar_ts_ms=int(as_of_ms or 0),
        deteriorating=bool(getattr(rt.breadth.state, "deteriorating", False)),
        btc_quality=str(getattr(rt.btc_quality.state, "quality", "") or BTC_Q_READY),
        last_btc_ts=int(getattr(rt.btc_quality.state, "last_btc_ts", 0) or 0) or int(as_of_ms or 0),
        coverage_ok=True,
        startup_warmup_ok=True if snap.is_major else bool(getattr(rt, "startup_warmup_ok", False)),
        conservative=cons_ev,
        major_trend=snap,
        decision_v2=dec_v2,
        **_post_impulse_kwargs(rt),
    )
    _LAST_PORTFOLIO_DECISION = portfolio_dec
    _refresh_major_trend_permissions(rt, portfolio_dec, symbols=symbols)
    if state_dir is not None:
        _maybe_write_portfolio_shadow(state_dir, portfolio_dec, bar_ts_ms=int(as_of_ms or 0))
        try:
            p = Path(state_dir) / "major_trend_last.json"
            p.write_text(
                json.dumps(snap.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            Path(state_dir).joinpath("decision_engine_last.json").write_text(
                json.dumps(dec_v2.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass
        try:
            rt.save(state_dir)
        except Exception:
            pass
    return snap


def _refresh_major_trend_permissions(
    rt: OrthogonalRuntime,
    portfolio_dec,
    *,
    symbols: list[str] | None = None,
) -> None:
    keys = [str(s).upper() for s in (symbols or list(rt.coins.keys()))]
    for sym in keys:
        if not sym:
            continue
        ct = rt.coin(sym)
        elig = filter_symbol_eligibility(
            symbol=sym,
            coin=ct.state,
            portfolio=portfolio_dec,
        )
        perm = eligibility_to_permission(
            eligibility=elig,
            portfolio=portfolio_dec,
            coin=ct.state,
            breadth=rt.breadth.state,
            shock=rt.shock.state,
            bar_ts_ms=int(getattr(portfolio_dec, "effective_at", 0) or 0),
        )
        _LAST_PERM[sym] = perm


def mark_probe(symbol: str, open_: bool) -> None:
    s = str(symbol or "").upper()
    _PROBE_OPEN[s] = bool(open_)
    if open_:
        _STAGE[s] = STAGE_PROBE
        _STAGE_BARS[s] = 0
    elif not open_:
        _STAGE.pop(s, None)
        _STAGE_BARS.pop(s, None)


def _lot_for_symbol(rt: OrthogonalRuntime, symbol: str):
    s = str(symbol or "").upper()
    return rt.lots.get(s) or rt.lots.get(s.replace("USDT", ""))


def _live_probe_open(rt: OrthogonalRuntime, symbol: str, trader: Any) -> bool:
    """Sticky persist is not enough. Only a real FAST_PROBE lot (or an
    unstamped new probe) may trigger probe-reject EXIT.
    """
    from engine.orthogonal.position_provenance import fast_probe_must_exit

    s = str(symbol or "").upper()
    pos = getattr(trader, "_position", None) if trader is not None else None
    if pos is None:
        _PROBE_OPEN[s] = False
        return False
    lot = _lot_for_symbol(rt, s)
    em = str(getattr(pos, "entry_mode", "") or getattr(pos, "entry_mode_at_open", "") or "").upper()
    if lot is not None:
        ok = bool(fast_probe_must_exit(lot))
        _PROBE_OPEN[s] = ok
        return ok
    ok = em == ENTRY_FAST_PROBE or bool(_PROBE_OPEN.get(s))
    _PROBE_OPEN[s] = ok
    return ok


def _advance_stage(symbol: str, coin_state: str) -> str:
    s = str(symbol or "").upper()
    if coin_state == "UP" or coin_state == "DOWN":
        _STAGE[s] = STAGE_FULL
        return STAGE_FULL
    bars = int(_STAGE_BARS.get(s, 0) or 0) + 1
    _STAGE_BARS[s] = bars
    m15 = env_int("V5_ORTHO_STAGE15_BARS", 5)
    h1 = env_int("V5_ORTHO_STAGE1H_BARS", 20)
    if bars >= h1:
        _STAGE[s] = STAGE_H1
    elif bars >= m15:
        _STAGE[s] = STAGE_M15
    else:
        _STAGE[s] = _STAGE.get(s) or STAGE_PROBE
    return _STAGE[s]


def maybe_record_orthogonal_shadow(
    *,
    state_dir: Path | str,
    trader: Any = None,
    symbol: str = "",
    price: float = 0.0,
    bar: Any = None,
    bar_ts_ms: int = 0,
    old_decision: Any = None,
) -> OrthogonalPermission | None:
    """Shadow hook. Fail-open: any exception returns None and does not raise."""
    try:
        get_runtime().load(Path(state_dir))
        from engine.orthogonal.relative_strength import note_completed_bar

        px = float(getattr(bar, "close", 0.0) or 0.0) if bar is not None else 0.0
        if px <= 0:
            px = float(price or 0.0)
        note_completed_bar(str(symbol or ""), int(bar_ts_ms or 0), px, state_dir=state_dir)
    except Exception:
        pass
    try:
        if not shadow_enabled() and not enforce_enabled():
            return None
        return _record_impl(
            state_dir=Path(state_dir),
            trader=trader,
            symbol=symbol,
            price=price,
            bar=bar,
            bar_ts_ms=bar_ts_ms,
            old_decision=old_decision,
        )
    except Exception:
        return None


def _record_impl(
    *,
    state_dir: Path,
    trader: Any,
    symbol: str,
    price: float,
    bar: Any,
    bar_ts_ms: int,
    old_decision: Any,
) -> OrthogonalPermission | None:
    rt = get_runtime()
    rt.load(state_dir)
    sym = str(symbol or "").upper()

    snap = None
    try:
        htf = getattr(trader, "_htf", None)
        snap = htf.snapshot() if htf is not None else None
    except Exception:
        snap = None
    if is_btc_symbol(sym):
        _cache_btc_rets(rt, snap)
    ev = evidence_from_htf_snap(sym, snap) if snap is not None else None

    hard = False
    hard_kind = ""
    ct = rt.coin(sym)
    if ev is not None:
        prev_state = ct.state.state
        if (
            p1_enabled()
            and rt.shock.state.phase == "CONFIRMED"
            and rt.shock.state.state in {SHOCK_UP, SHOCK_DOWN}
        ):
            if (ct.state.state == "UP" and rt.shock.state.state == SHOCK_DOWN) or (
                ct.state.state == "DOWN" and rt.shock.state.state == SHOCK_UP
            ):
                hard = True
                hard_kind = HARD_FAST_REVERSE
        ct.update(ev, hard_fail=hard, hard_fail_kind=hard_kind)
        classify_changed = prev_state != ct.state.state and prev_state not in {"", "UNKNOWN"}
    else:
        classify_changed = False

    ret = 0.0
    vol = 0.0
    ret_4h = 0.0
    ret_8h = 0.0
    ret_24h = 0.0
    if ev is not None:
        ret_24h = float(ev.ret_24h or 0.0)
        if ev.close > 0 and ev.atr > 0:
            vol = ev.atr / ev.close
    if snap is not None:
        ret_4h = _f(getattr(snap, "ret_4h", 0.0))
        ret_8h = _f(getattr(snap, "ret_8h", 0.0))
        if not ret_24h:
            ret_24h = _f(getattr(snap, "ret_24h", 0.0))
    # Breadth never uses 72h. Prefer 4h/8h; 3m bar return is last-resort near window.
    if ret_4h or ret_8h:
        ret = ret_4h or ret_8h
    elif bar is not None:
        try:
            o = _f(getattr(bar, "open", 0.0))
            c = _f(getattr(bar, "close", price))
            if o > 0 and c > 0:
                ret = c / o - 1.0
        except Exception:
            ret = 0.0
    notional = 0.0
    volume = 0.0
    if bar is not None:
        volume = _f(getattr(bar, "volume", 0.0))
        px = _f(price) or _f(getattr(bar, "close", 0.0))
        notional = volume * px if px > 0 else volume
    contig = True
    win_ok = True
    win_reason = ""
    if snap is not None:
        if hasattr(snap, "window_4h_ok") or hasattr(snap, "window_8h_ok"):
            win_ok = bool(getattr(snap, "window_4h_ok", False)) and bool(getattr(snap, "window_8h_ok", False))
        elif hasattr(snap, "contiguous_4h"):
            win_ok = bool(getattr(snap, "contiguous_4h"))
        if int(getattr(snap, "max_gap_bars_4h", 0) or 0) > 1:
            win_ok = False
        if int(getattr(snap, "gap_count_4h", 0) or 0) > 0 or int(getattr(snap, "gap_count_8h", 0) or 0) > 0:
            win_ok = False
        contig = win_ok
    if not win_ok:
        win_reason = REASON_BAR_GAP_IN_REQUIRED_WINDOW
        _COVERAGE_HOLE[sym] = True
    prev_ts = int(_LAST_EVENT_TS.get(sym, 0) or 0)
    ev_ts = int(bar_ts_ms or 0)
    jump_ms = (ev_ts - prev_ts) if (prev_ts > 0 and ev_ts > 0) else 0
    # First process-life jump is parquet/WS catch-up after restart, even if the
    # local tip is hours stale. A later live gap still fail-closes.
    # Window validity below independently gates vote quality either way.
    if jump_ms > 15 * 60 * 1000 and _LIVE_SETTLED.get(sym):
        contig = False
        win_ok = False
        win_reason = REASON_BAR_GAP_IN_REQUIRED_WINDOW
        _COVERAGE_HOLE[sym] = True
    if ev_ts > 0:
        _LAST_EVENT_TS[sym] = ev_ts
        if prev_ts > 0:
            _LIVE_SETTLED[sym] = True
    # Recovery: a latched hole clears after N consecutive clean closed bars.
    # Without this, one transient REST gap blocks breadth coverage (and thus all
    # portfolio-driven opens) until the next process restart.
    clean_now = bool(win_ok) and ev_ts > 0 and not (
        prev_ts > 0 and ev_ts > 0 and (ev_ts - prev_ts) > 360_000
    )
    rec_n = _hole_recovery_bars()
    if _COVERAGE_HOLE.get(sym):
        if rec_n <= 0:
            _HOLE_RECOVERY_STREAK.pop(sym, None)
        elif clean_now:
            n = int(_HOLE_RECOVERY_STREAK.get(sym, 0) or 0) + 1
            if n >= rec_n:
                _COVERAGE_HOLE.pop(sym, None)
                _HOLE_RECOVERY_STREAK.pop(sym, None)
                logger.info("[OrthoCoverage] %s coverage hole recovered after %d clean bars", sym, n)
            else:
                _HOLE_RECOVERY_STREAK[sym] = n
        else:
            _HOLE_RECOVERY_STREAK[sym] = 0
    else:
        _HOLE_RECOVERY_STREAK.pop(sym, None)
    if _COVERAGE_HOLE.get(sym):
        contig = False
        win_ok = False
        win_reason = win_reason or REASON_BAR_GAP_IN_REQUIRED_WINDOW
    if (not is_btc_symbol(sym)) and (not win_ok):
        rt.breadth.publish_vote(
            sym, vote="UNKNOWN", reason=win_reason or REASON_BAR_GAP_IN_REQUIRED_WINDOW,
        )
    elif not is_btc_symbol(sym):
        rt.breadth.publish_vote(
            sym, ret=ret, vol=vol, coin_trend=ct.state.state,
            notional=notional, volume=volume,
            ret_4h=ret_4h if (ret_4h or ret_8h) else None,
            ret_8h=ret_8h if (ret_4h or ret_8h) else None,
        )

    if p2_enabled() and not is_btc_symbol(sym):
        rt.beta.on_coin_ret(sym, ret)

    if is_btc_symbol(sym) and bar is not None:
        try:
            if p2_enabled():
                rt.beta.on_btc_ret(ret, int(bar_ts_ms or 0))
            btc_only = _btc_only_move(rt)
            metrics = rt.breadth.compute_metrics(rt.shock.state.state)
            confirms = False
            if p1_enabled() and rt.shock.state.state in {SHOCK_UP, SHOCK_DOWN}:
                confirms = rt.breadth.note_3m_window(
                    shock_dir=rt.shock.state.state,
                    btc_only_move=btc_only,
                    metrics=metrics,
                )
            _ts = int(bar_ts_ms or getattr(bar, "timestamp", 0) or 0)
            rt.shock.on_btc_3m(
                ts_ms=_ts,
                open_=_f(getattr(bar, "open", 0.0)),
                high=_f(getattr(bar, "high", 0.0)),
                low=_f(getattr(bar, "low", 0.0)),
                close=_f(getattr(bar, "close", price)),
                volume=_f(getattr(bar, "volume", 0.0)),
                index_close=_f(price),
                breadth_confirms=confirms,
            )
            try:
                rt.btc_quality.on_completed_3m(
                    ts_ms=_ts,
                    open_=_f(getattr(bar, "open", 0.0)),
                    high=_f(getattr(bar, "high", 0.0)),
                    low=_f(getattr(bar, "low", 0.0)),
                    close=_f(getattr(bar, "close", price)),
                    now_ms=_ts + 180_000 if _ts else 0,
                )
                rt.breadth.note_deterioration_window(metrics)
            except Exception:
                pass
        except Exception:
            pass
        if rt.shock.state.state in {SHOCK_UP, SHOCK_DOWN} and not rt.shock.state.applied_protect:
            if rt.shock.mark_protect_applied(rt.shock.state.event_id):
                rt.book.apply_shock_protect(sym, "LONG")
                rt.book.apply_shock_protect(sym, "SHORT")

    rt.breadth.recompute(
        shock_dir=rt.shock.state.state,
        shock_phase=rt.shock.state.phase,
        btc_only_move=_btc_only_move(rt),
    )
    if is_btc_symbol(sym):
        try:
            from engine.orthogonal.directional_guard import tick_from_runtime
            tick_from_runtime(rt, bar_ts_ms=int(bar_ts_ms or 0))
        except Exception:
            pass

    corr_bucket = ""
    corr = 0.0
    if p2_enabled() and not is_btc_symbol(sym):
        st = rt.beta.stats(sym)
        corr_bucket = str(st.get("bucket") or "")
        corr = float(st.get("corr") or 0.0)

    stage = ""
    if p2_enabled():
        stage = _advance_stage(sym, ct.state.state)

    has_long = False
    has_short = False
    pos_side = ""
    try:
        pos = getattr(trader, "_position", None)
        if pos is not None:
            pos_side = str(getattr(getattr(pos, "side", None), "value", "") or getattr(pos, "side", "") or "").upper()
            has_long = pos_side == "LONG"
            has_short = pos_side == "SHORT"
    except Exception:
        pass

    probe_open = _live_probe_open(rt, sym, trader)
    shock_confirmed = rt.shock.state.phase == "CONFIRMED" and rt.shock.state.state in {SHOCK_UP, SHOCK_DOWN}

    now_event = int(bar_ts_ms or 0)
    if now_event and now_event % 180_000 == 0:
        now_event = now_event + 180_000
    qsnap = rt.btc_quality.snapshot(now_ms=now_event)
    if qsnap.quality != BTC_Q_READY:
        rt.btc_quality.mark_stale_or_unknown(qsnap.quality, qsnap.reason)
        try:
            rt.shock.mark_unknown(qsnap.reason or str(qsnap.quality))
        except Exception:
            pass
    last_btc = int(rt.btc_quality.state.last_btc_ts or 0)
    btc_q = qsnap.quality
    n3 = int(getattr(snap, "n_3m", 0) or 0) if snap is not None else 0
    has_near = snap is not None and (hasattr(snap, "ret_4h") or n3 >= 80)
    win4 = bool(getattr(snap, "window_4h_ok", False)) if snap is not None else False
    win8 = bool(getattr(snap, "window_8h_ok", False)) if snap is not None else False
    if has_near:
        near_4h = dir_from_ret(ret_4h, vol) if win4 else DIR_INSUFFICIENT
        near_8h = dir_from_ret(ret_8h, vol) if win8 else DIR_INSUFFICIENT
        day_1d = dir_from_ret(ret_24h, vol) if (n3 >= 480 or abs(ret_24h) > 0) else DIR_INSUFFICIENT
    else:
        near_4h = near_8h = day_1d = None
    deteriorating = bool(getattr(rt.breadth.state, "deteriorating", False))
    down_consensus = False
    try:
        dist = rt.portfolio.state
        _ = dist
    except Exception:
        pass

    portfolio_dec = None
    if portfolio_regime_active():
        n_ok = 0
        n_seen = 0
        votes = getattr(rt.breadth, "_votes", {}) or {}
        for k in rt.coins:
            if is_btc_symbol(k):
                continue
            n_seen += 1
            v = votes.get(k)
            valid = (
                v is not None
                and str(getattr(v, "vote", "")).upper() != "UNKNOWN"
                and not _COVERAGE_HOLE.get(k)
            )
            if valid:
                n_ok += 1
        min_cov = env_int("V5_ORTHO_BREADTH_MIN", 8)
        coverage_ok = n_ok >= min_cov and not bool(getattr(rt, "caches_need_recompute", False))
        startup_ok = bool(getattr(rt, "startup_warmup_ok", False))
        if startup_ok and not bool(getattr(rt, "_cleared_startup_holes", False)):
            _COVERAGE_HOLE.clear()
            _HOLE_RECOVERY_STREAK.clear()
            rt._cleared_startup_holes = True
        if not startup_ok:
            q_ready = str(btc_q or "").upper() == BTC_Q_READY and int(last_btc or 0) > 0
            coin_ok = {}
            marks = {}
            # Coverage holes still starve votes. Warmup only asks whether the
            # coin is loaded and BTC is a shared clock — tip spread after
            # parquet/WS catch-up must not latch STARTUP forever.
            clock = int(last_btc or 0)
            for k in rt.coins:
                if is_btc_symbol(k):
                    continue
                ku = str(k).upper()
                coin_ok[ku] = True
                marks[ku] = clock if clock > 0 else int(_LAST_EVENT_TS.get(ku) or 0)
            marks["BTCUSDT"] = clock
            stw = evaluate_startup_warmup(
                btc_ready=q_ready,
                coin_window_ok=coin_ok,
                htf_ready={},
                watermarks=marks,
                new_rules_persisted=True,
            )
            apply_startup_warmup_result(rt, stw)
            startup_ok = bool(stw.ok)
        cons_ev = None
        try:
            from engine.regime_trace import conservative_evidence_from_snapshot, read_regime_live_snapshot

            cons_ev = conservative_evidence_from_snapshot(read_regime_live_snapshot(state_dir))
        except Exception:
            cons_ev = None
        portfolio_dec = rt.portfolio.update(
            breadth=rt.breadth.state,
            shock=rt.shock.state,
            coins=rt.coins,
            bar_ts_ms=int(bar_ts_ms or 0),
            deteriorating=deteriorating,
            btc_quality=btc_q,
            last_btc_ts=last_btc,
            coverage_ok=coverage_ok,
            startup_warmup_ok=startup_ok,
            conservative=cons_ev,
            major_trend=getattr(rt.major_trend, "last", None),
            decision_v2=getattr(getattr(rt, "decision", None), "last", None),
            **_post_impulse_kwargs(rt),
        )
        global _LAST_PORTFOLIO_DECISION, _LAST_PORTFOLIO_KEY
        _LAST_PORTFOLIO_DECISION = portfolio_dec
        _maybe_write_portfolio_shadow(state_dir, portfolio_dec, bar_ts_ms=int(bar_ts_ms or 0))

    if portfolio_regime_active() and portfolio_dec is not None:
        elig = filter_symbol_eligibility(
            symbol=sym,
            coin=ct.state,
            portfolio=portfolio_dec,
            corr_bucket=corr_bucket,
        )
        directive = DIR_HOLD
        row = rt.book.get(sym, pos_side or "LONG")
        directive = str(getattr(row, "directive", DIR_HOLD) or DIR_HOLD)
        perm = eligibility_to_permission(
            eligibility=elig,
            portfolio=portfolio_dec,
            coin=ct.state,
            breadth=rt.breadth.state,
            shock=rt.shock.state,
            bar_ts_ms=int(bar_ts_ms or 0),
            position_directive=directive,
            allow_add=elig.entry_mode == ENTRY_MR_EDGE,
        )
        # Position directive / shock / fast-reverse overlays (existing paths).
        perm = _overlay_permission_directives(
            perm,
            symbol=sym,
            coin=ct.state,
            breadth=rt.breadth.state,
            shock=rt.shock.state,
            book=rt.book,
            side=pos_side,
            classify_changed=classify_changed,
            structure_break=False,
            fast_reverse_confirmed=shock_confirmed,
            probe_open=probe_open,
            corr_bucket=corr_bucket,
            corr=corr,
            stage=stage,
            has_long=has_long,
            has_short=has_short,
            bar_ts_ms=int(bar_ts_ms or 0),
        )
    else:
        perm = combine_permission(
            symbol=sym,
            coin=ct.state,
            breadth=rt.breadth.state,
            shock=rt.shock.state,
            book=rt.book,
            side=pos_side,
            classify_changed=classify_changed,
            bar_ts_ms=int(bar_ts_ms or 0),
            fast_reverse_confirmed=shock_confirmed,
            probe_open=probe_open,
            corr_bucket=corr_bucket,
            corr=corr,
            stage=stage,
            has_long=has_long,
            has_short=has_short,
            last_btc_ts=last_btc,
            btc_quality=btc_q,
            now_ms=now_event,
            near_4h=near_4h,
            near_8h=near_8h,
            day_1d=day_1d,
            deteriorating=deteriorating,
            down_trend_consensus=bool(
                portfolio_dec is not None
                and str(getattr(portfolio_dec, "portfolio_regime", "") or "") == "TREND_DOWN"
            ),
        )
    perm = _apply_open_veto(
        perm,
        symbol=sym,
        coin=ct.state,
        breadth=rt.breadth.state,
        shock=rt.shock.state,
        last_btc_ts=last_btc,
        btc_quality=btc_q,
        now_ms=now_event,
        near_4h=near_4h,
        near_8h=near_8h,
        day_1d=day_1d,
        deteriorating=deteriorating,
        down_trend_consensus=bool(
            portfolio_dec is not None
            and str(getattr(portfolio_dec, "portfolio_regime", "") or "") == "TREND_DOWN"
        ),
        bar_ts_ms=int(bar_ts_ms or 0),
    )
    _LAST_PERM[sym] = perm

    old_regime = str(getattr(old_decision, "regime", "") or "")
    row = {
        "ts": time.time(),
        "bar_ts_ms": int(bar_ts_ms or 0),
        "symbol": sym,
        "price": float(price or 0.0),
        "old_regime": old_regime,
        "old_mr_allowed": bool(getattr(old_decision, "mr_allowed", False)),
        "old_trend_allowed": bool(getattr(old_decision, "trend_allowed", False)),
        "old_reason": str(getattr(old_decision, "reason", "") or ""),
        "coin_trend": ct.state.state,
        "coin_reason": ct.state.reason,
        "coin_distance": ct.state.distance,
        "coin_last_4h_key": ct.state.last_4h_key,
        "breadth": rt.breadth.state.state,
        "confirmation_source": rt.breadth.state.confirmation_source,
        "confirmation_phase": rt.breadth.state.confirmation_phase,
        "same_windows": rt.breadth.state.same_windows,
        "btc_shock": rt.shock.state.state if btc_q == BTC_Q_READY else "UNKNOWN",
        "shock_phase": rt.shock.state.phase if btc_q == BTC_Q_READY else "UNKNOWN",
        "btc_quality": btc_q,
        "last_btc_ts": last_btc,
        "current_entry_gate": getattr(perm, "current_entry_gate", ""),
        "CurrentEntryGate": getattr(perm, "current_entry_gate", ""),
        "cancel_intent": list(rt.shock.state.cancel_intent_codes or []),
        "corr_bucket": corr_bucket,
        "corr": corr,
        "stage": stage,
        "would_be": perm.to_dict(),
        "portfolio_regime": getattr(portfolio_dec, "portfolio_regime", "") if portfolio_dec else "",
        "portfolio_engine": getattr(portfolio_dec, "portfolio_engine", "") if portfolio_dec else "",
        "portfolio_direction": getattr(portfolio_dec, "portfolio_direction", "") if portfolio_dec else "",
        "portfolio_raw_regime": getattr(portfolio_dec, "raw_regime", "") if portfolio_dec else "",
        "portfolio_state_version": getattr(portfolio_dec, "state_version", "") if portfolio_dec else "",
        "reason_BTC_DATA_UNKNOWN": REASON_BTC_DATA_UNKNOWN in set(perm.reason_codes or ()),
        "reason_CURRENT_DIRECTION_CONFLICT": "CURRENT_DIRECTION_CONFLICT" in set(perm.reason_codes or ()),
        "reason_BREADTH_DETERIORATING": "BREADTH_DETERIORATING" in set(perm.reason_codes or ()),
        "reason_POSITION_PROVENANCE_UNKNOWN": "POSITION_PROVENANCE_UNKNOWN" in set(perm.reason_codes or ()),
        "shadow": True,
        "enforce": bool(enforce_enabled()),
        "p1": bool(p1_enabled()),
        "p2": bool(p2_enabled()),
        "rule_version": RULE_VERSION,
    }
    key = "|".join([
        old_regime, ct.state.state, rt.breadth.state.state, rt.breadth.state.confirmation_phase,
        rt.shock.state.state, rt.shock.state.phase, perm.allowed_engine, perm.allowed_direction,
        perm.entry_mode, perm.position_directive,
    ])
    with _LOCK:
        changed = _LAST_SHADOW_KEY.get(sym) != key
        _LAST_SHADOW_KEY[sym] = key
        if changed:
            _write_jsonl(state_dir / "orthogonal_shadow.jsonl", row)
            last = state_dir / "orthogonal_shadow_last.json"
            last.parent.mkdir(parents=True, exist_ok=True)
            last.write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            rt.save(state_dir)
        except Exception:
            pass
    return perm


def _maybe_write_portfolio_shadow(state_dir: Path, decision, *, bar_ts_ms: int) -> None:
    global _LAST_PORTFOLIO_KEY
    if not portfolio_regime_active():
        return
    key = "|".join([
        str(decision.portfolio_regime),
        str(decision.portfolio_engine),
        str(decision.portfolio_direction),
        str(decision.confirmation_source),
        str(decision.confirmation_phase),
        str(decision.bridge_remaining),
        str(getattr(decision, "directional_bias", "") or ""),
        str(decision.state_version),
    ])
    row = decision.to_dict()
    row["ts"] = time.time()
    row["bar_ts_ms"] = int(bar_ts_ms or 0)
    row["shadow"] = True
    row["enforce"] = bool(portfolio_enforce_enabled())
    try:
        last = Path(state_dir) / "portfolio_regime_last.json"
        tmp = last.with_name("portfolio_regime_last.json.tmp")
        tmp.write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(last)
    except Exception:
        pass
    with _LOCK:
        if _LAST_PORTFOLIO_KEY == key:
            return
        _LAST_PORTFOLIO_KEY = key
    _write_jsonl(state_dir / "portfolio_regime_shadow.jsonl", row)


def _overlay_permission_directives(
    perm: OrthogonalPermission,
    *,
    symbol: str,
    coin,
    breadth,
    shock,
    book,
    side: str,
    classify_changed: bool,
    structure_break: bool,
    fast_reverse_confirmed: bool,
    probe_open: bool,
    corr_bucket: str,
    corr: float,
    stage: str,
    has_long: bool,
    has_short: bool,
    bar_ts_ms: int,
) -> OrthogonalPermission:
    """Re-apply shock / fast-reverse / corr overlays on portfolio-derived permission."""
    from engine.orthogonal.permission import combine_permission

    legacy = combine_permission(
        symbol=symbol,
        coin=coin,
        breadth=breadth,
        shock=shock,
        book=book,
        side=side,
        classify_changed=classify_changed,
        bar_ts_ms=bar_ts_ms,
        structure_break=structure_break,
        fast_reverse_confirmed=fast_reverse_confirmed,
        probe_open=probe_open,
        corr_bucket=corr_bucket,
        corr=corr,
        stage=stage,
        has_long=has_long,
        has_short=has_short,
    )
    reasons = list(perm.reason_codes) + [
        r for r in (legacy.reason_codes or ())
        if r.startswith(("shock_", "fast_", "corr_", "high_corr", "mid_corr", "low_corr"))
    ]
    # Keep legacy EXIT from a real FAST probe fail / reverse. Shock
    # observe-timeout flicker never emits EXIT. Do not drop fail-must-exit
    # just because the book is RANGE+MR — that is "no MR handoff".
    directive = legacy.position_directive
    mult = perm.max_position_multiplier
    if legacy.max_position_multiplier > 0 and legacy.max_position_multiplier < mult:
        mult = legacy.max_position_multiplier
    from engine.orthogonal.constants import GATE_PASS
    gate = str(getattr(perm, "current_entry_gate", GATE_PASS) or GATE_PASS)
    lg = str(getattr(legacy, "current_entry_gate", GATE_PASS) or GATE_PASS)
    rank = {GATE_PASS: 0, "PROBE_ONLY": 1, GATE_BLOCK: 2, GATE_UNKNOWN: 3}
    if rank.get(lg, 0) > rank.get(gate, 0):
        gate = lg
    return OrthogonalPermission(
        allowed_engine=perm.allowed_engine,
        allowed_direction=perm.allowed_direction,
        entry_mode=perm.entry_mode,
        max_position_multiplier=mult,
        allow_add=perm.allow_add,
        position_directive=directive,
        reason_codes=tuple(reasons),
        state_snapshot_version=perm.state_snapshot_version,
        current_entry_gate=gate,
    )


def _apply_open_veto(perm, **kw):
    """Veto-only overlay so portfolio eligibility cannot authorize past P0 gates.

    CurrentEntryGate BLOCK / current_not_stable_for_normal_trend is a TREND
    veto/downgrade. RANGE+MR (ENTRY_MR_EDGE) is not globally killed by that
    code. UNKNOWN / BTC / BAR_GAP / coverage / deteriorating stay fail-closed
    for every engine.
    """
    veto = combine_permission(
        symbol=kw.get("symbol") or "",
        coin=kw["coin"],
        breadth=kw["breadth"],
        shock=kw["shock"],
        last_btc_ts=kw.get("last_btc_ts"),
        btc_quality=kw.get("btc_quality"),
        now_ms=kw.get("now_ms") or 0,
        near_4h=kw.get("near_4h"),
        near_8h=kw.get("near_8h"),
        day_1d=kw.get("day_1d"),
        deteriorating=bool(kw.get("deteriorating")),
        down_trend_consensus=bool(kw.get("down_trend_consensus")),
        bar_ts_ms=int(kw.get("bar_ts_ms") or 0),
    )
    reasons = list(perm.reason_codes or ())
    for r in veto.reason_codes or ():
        if r not in reasons:
            reasons.append(r)
    gate = str(getattr(veto, "current_entry_gate", getattr(perm, "current_entry_gate", "")) or "")
    reasons_set = set(reasons)
    fail_closed = (
        gate == GATE_UNKNOWN
        or REASON_BTC_DATA_UNKNOWN in reasons_set
        or REASON_BREADTH_DETERIORATING in reasons_set
        or REASON_BREADTH_COVERAGE_INSUFFICIENT in reasons_set
        or REASON_BAR_GAP_IN_REQUIRED_WINDOW in reasons_set
        or REASON_STARTUP_WARMUP_INCOMPLETE in reasons_set
    )
    incoming_mr_edge = (
        str(getattr(perm, "allowed_engine", "") or "") == ENGINE_MR
        and str(getattr(perm, "entry_mode", "") or "") == ENTRY_MR_EDGE
    )
    incoming_major_probe = (
        str(getattr(perm, "allowed_engine", "") or "") == ENGINE_TREND
        and str(getattr(perm, "entry_mode", "") or "") == ENTRY_FAST_PROBE
        and str(getattr(last_portfolio_decision(), "major_trend_state", "") or "").startswith("MAJOR_TREND")
    )
    if incoming_major_probe:
        return perm
    incoming_trend = (
        str(getattr(perm, "allowed_engine", "") or "") == ENGINE_TREND
        and str(getattr(perm, "entry_mode", "") or "") in {ENTRY_NORMAL, ENTRY_FAST_PROBE}
        and str(getattr(perm, "allowed_direction", "") or "") in {"LONG", "SHORT"}
    )
    # MIXED TREND already authorized the coin. current_not_stable is a
    # NORMAL-size veto: downgrade to probe, do not wipe the TREND world.
    if incoming_trend and (not fail_closed) and gate == GATE_BLOCK:
        from engine.orthogonal.permission import OrthogonalPermission
        probe_mult = env_float("V5_ORTHO_PROBE_MULT", 0.12)
        keep_mult = float(getattr(perm, "max_position_multiplier", 0.0) or 0.0)
        if keep_mult <= 0:
            keep_mult = probe_mult
        return OrthogonalPermission(
            allowed_engine=ENGINE_TREND,
            allowed_direction=str(getattr(perm, "allowed_direction", "") or ""),
            entry_mode=ENTRY_FAST_PROBE,
            max_position_multiplier=min(keep_mult, probe_mult),
            allow_add=False,
            position_directive=str(getattr(perm, "position_directive", "") or "HOLD"),
            reason_codes=tuple(reasons) + ("trend_downgraded_to_probe",),
            state_snapshot_version=perm.state_snapshot_version,
            current_entry_gate=GATE_PROBE_ONLY,
        )
    if fail_closed or (
        not incoming_mr_edge
        and (
            veto.entry_mode == ENTRY_BLOCKED
            or veto.allowed_engine == ENGINE_NONE
            or gate in {GATE_UNKNOWN, GATE_BLOCK}
            or REASON_BTC_DATA_UNKNOWN in set(veto.reason_codes or ())
        )
    ):
        from engine.orthogonal.permission import OrthogonalPermission
        return OrthogonalPermission(
            allowed_engine=ENGINE_NONE,
            allowed_direction=veto.allowed_direction,
            entry_mode=ENTRY_BLOCKED,
            max_position_multiplier=0.0,
            allow_add=False,
            position_directive=veto.position_directive,
            reason_codes=tuple(reasons),
            state_snapshot_version=perm.state_snapshot_version,
            current_entry_gate=gate or GATE_UNKNOWN,
        )
    from engine.orthogonal.permission import OrthogonalPermission
    return OrthogonalPermission(
        allowed_engine=perm.allowed_engine,
        allowed_direction=perm.allowed_direction,
        entry_mode=perm.entry_mode,
        max_position_multiplier=perm.max_position_multiplier,
        allow_add=perm.allow_add,
        position_directive=perm.position_directive,
        reason_codes=tuple(reasons),
        state_snapshot_version=perm.state_snapshot_version,
        current_entry_gate=gate or getattr(perm, "current_entry_gate", ""),
    )


def _btc_only_move(rt: OrthogonalRuntime) -> bool:
    st = rt.shock.state
    if st.state not in {SHOCK_UP, SHOCK_DOWN}:
        return False
    b = rt.breadth.state
    if b.n_votes <= 0:
        return True
    same = b.n_up if st.state == SHOCK_UP else b.n_down
    return (same / max(b.n_votes, 1)) < 0.50


def _f(v: Any) -> float:
    try:
        return float(v or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _write_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
