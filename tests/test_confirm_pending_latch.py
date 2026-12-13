"""Confirm-bar SM: unique candidate must survive N bars and reach CONFIRMED.

Regression for the overwrite latch in trader.on_bar: confirm-due used to
clear _pending_signal_bar then immediately re-arm on the same bar, so
need>=1 never emitted CONFIRMED.
"""
from __future__ import annotations

from engine.trader import Bar, Side, V4LiveTrader


def _tiny_trader(**kwargs) -> V4LiveTrader:
    defaults = dict(
        coin="TEST",
        omega_low=1.0,
        omega_high=20.0,
        edge_thr=0.002,
        use_kappa_filter=False,
        vol_max=2.0,
        atr_sl=1.5,
        atr_period=14,
        trail_step=0.5,
        max_rr=8.0,
        cooldown=2,
        confirm_bars=4,
        max_hold_bars=80,
        risk_pct=0.05,
        cost_per_side=0.0006,
    )
    defaults.update(kwargs)
    return V4LiveTrader(**defaults)


def _bar(i: int) -> Bar:
    return Bar(
        timestamp=str(1_700_000_000_000 + i * 180_000),
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.0,
        volume=1.0,
    )


def test_unique_pending_survives_confirm_bars_and_confirms(monkeypatch):
    from engine.orthogonal.runtime import reset_runtime_for_tests

    reset_runtime_for_tests()
    monkeypatch.setenv("V5_STRATEGY_PARITY_MODE", "1")
    t = _tiny_trader(confirm_bars=4)
    t._router_enforce_override = False
    t._cur_omega = 2.5
    t.signal_tier = "A"
    t._cur_atr = 1.0
    t._check_signal = lambda bar: Side.LONG  # type: ignore[method-assign]
    t._mr_open_permitted = lambda: True  # type: ignore[method-assign]
    t._try_open = lambda bar, side=None: None  # type: ignore[method-assign]

    t.on_bar(_bar(0))
    assert t._pending_signal_bar == 0
    assert t._pending_stage in {"CREATED", "WAITING"}
    created = t._pending_signal_bar
    sid = t._pending_signal_id
    assert sid

    for i in range(1, 4):
        t.on_bar(_bar(i))
        assert t._pending_signal_bar == created
        assert t._pending_signal_id == sid
        assert t._pending_stage == "WAITING"

    t.on_bar(_bar(4))
    assert t._pending_stage == "EXPIRED"
    assert t._pending_signal_bar < 0
    assert t._last_open_block_reason == "TryOpenFailed"
    assert t._pending_signal_id == sid

    # The failed confirm is void on its due bar. The next bar may arm a fresh
    # candidate because this fixture still emits LONG.
    t.on_bar(_bar(5))
    assert t._pending_stage == "CREATED"
    assert t._pending_signal_bar == 5

    snap = t.get_state()
    assert snap["pending"]["stage"] == "CREATED"
    assert snap["pending"]["bar"] == 5
    assert snap["pending"]["need"] == 4


def test_abort_open_keeps_confirmed_unique_candidate(monkeypatch):
    monkeypatch.setenv("V5_STRATEGY_PARITY_MODE", "1")
    t = _tiny_trader(confirm_bars=1)
    t._pending_signal_bar = 3
    t._bar_idx = 4
    t._pending_signal_side = Side.LONG
    t._pending_stage = "CONFIRMED"
    t._pending_signal_id = "TESTUSDT|MR|0|LONG|mr-4h-edge-v5"
    from engine.trader import OpenPosition
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=4,
        entry_price=1.0,
        entry_price_raw=1.0,
        stop_loss=0.9,
        risk_distance=0.1,
        confirmed=False,
    )
    t.abort_open()
    assert t._position is None
    assert t._pending_stage == "CONFIRMED"
    assert t._pending_signal_bar == 3
    assert t._pending_signal_id == "TESTUSDT|MR|0|LONG|mr-4h-edge-v5"


def _pd(*, engine="NONE", regime="TRANSITION", reasons=()):
    from engine.orthogonal.portfolio_regime import PortfolioDecision
    return PortfolioDecision(
        portfolio_regime=regime,
        portfolio_engine=engine,
        portfolio_direction="NONE",
        confirmation_source="SLOW",
        confirmation_phase="CONFIRMED",
        raw_regime=regime,
        effective_at=1.0,
        reason_codes=tuple(reasons),
        state_version="t",
    )


def test_range_tag_allows_mr_when_portfolio_engine_is_mr(monkeypatch):
    """PE=MR allows MR even if per-coin tag is STRONG. PE=NONE does not."""
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "1")
    from types import SimpleNamespace
    from engine.orthogonal import runtime as rt
    from engine.orthogonal.constants import (
        ENGINE_MR,
        ENGINE_NONE,
        PR_RANGE,
        PR_TRANSITION,
        PR_UNKNOWN,
        REASON_BTC_DATA_UNKNOWN,
    )

    t = _tiny_trader(confirm_bars=1)
    t._router_enforce_override = True
    t._router_decision = SimpleNamespace(regime="RANGE", mr_allowed=True)

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _pd(engine=ENGINE_MR, regime=PR_RANGE, reasons=("mixed_range_confirmed",)))
    assert t._mr_open_permitted() is True

    # Book-wide MR still allows even if this coin tag is STRONG_UP.
    t._router_decision = SimpleNamespace(regime="STRONG_UP", mr_allowed=False)
    assert t._mr_open_permitted() is True

    # CONFIRMED is not a license to bypass current PortfolioEngine=NONE.
    t._router_decision = SimpleNamespace(regime="RANGE", mr_allowed=True)
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _pd(engine=ENGINE_NONE, regime=PR_TRANSITION, reasons=("no_portfolio_consensus", "bridge_to_none")))
    assert t._mr_open_permitted() is False

    # P0 BTC unknown stays fail-closed even with RANGE tag.
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _pd(engine=ENGINE_NONE, regime=PR_UNKNOWN, reasons=(REASON_BTC_DATA_UNKNOWN,)))
    assert t._mr_open_permitted() is False

    # STRONG tag + engine NONE still denied.
    t._router_decision = SimpleNamespace(regime="STRONG_DOWN", mr_allowed=False)
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _pd(engine=ENGINE_NONE, regime=PR_TRANSITION, reasons=("no_portfolio_consensus",)))
    assert t._mr_open_permitted() is False


def test_confirmed_expires_on_portfolio_none(monkeypatch):
    """PortfolioEngine=NONE 的语义（方案4）：

    - NONE + raw TRANSITION → SUSPENDED_REGIME 软暂停：不下单、进度保留；
      暂停超过组合层离开RANGE确认窗口（bridge bars）→ EXPIRED(REGIME_CHANGED)。
    - 确认进入 TREND → 立即 EXPIRED(TREND_CONFIRMED)。
    """
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "1")
    monkeypatch.setenv("V5_PORTFOLIO_BRIDGE_BARS", "1")
    from types import SimpleNamespace
    from engine.orthogonal import runtime as rt
    from engine.orthogonal.constants import ENGINE_NONE, ENGINE_TREND, PR_TRANSITION

    t = _tiny_trader(confirm_bars=1)
    t._router_enforce_override = True
    dec = SimpleNamespace(regime="RANGE", mr_allowed=True)
    t._router_classify_hook = lambda: dec
    t._router_decision = dec
    t._pending_signal_bar = 3
    t._bar_idx = 3
    t._pending_signal_side = Side.SHORT
    t._pending_stage = "WAITING"
    t._pending_confirm_count = 0
    t._pending_signal_id = "HYPEUSDT|MR|1787616000000|SHORT|mr-4h-edge-v5"
    t._try_open = lambda bar, side=None: None  # type: ignore[method-assign]
    t._check_signal = lambda bar: None  # type: ignore[method-assign]

    # 单测无 BTC 数据流：桩定 READY（生产中 UNKNOWN 会按规格硬失效）
    from types import SimpleNamespace as _SN
    import engine.orthogonal.btc_quality as _bq
    monkeypatch.setattr(_bq, "get_btc_quality", lambda: _SN(state=_SN(quality="READY")))

    # --- NONE + TRANSITION：软暂停，不清零、不下单 ---
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _pd(engine=ENGINE_NONE, regime=PR_TRANSITION, reasons=("no_portfolio_consensus", "bridge_to_none")))
    t.on_bar(_bar(4))
    assert t._pending_stage == "SUSPENDED"
    assert t._pending_suspended_bars == 1
    assert t._pending_confirm_count == 0
    opened = {"n": 0}

    def _no_open(bar, side=None):
        opened["n"] += 1
        return None
    t._try_open = _no_open  # type: ignore[method-assign]

    # --- 回到 MR：重验后恢复，due 到达且权限允许 → 尝试开仓 ---
    from engine.orthogonal.constants import ENGINE_MR as _EMR, PR_RANGE as _PRR
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _pd(engine=_EMR, regime=_PRR))
    t.on_bar(_bar(5))
    assert t._pending_stage == "EXPIRED"
    assert t._last_open_block_reason == "TryOpenFailed"
    assert opened["n"] == 1  # 恢复后重新走最终权限并尝试下单，失败则当根作废

    # --- 连续窗口确认离开 RANGE（bridge bars=1 → 两根挂起即过期）---
    t2 = _tiny_trader(confirm_bars=1)
    t2._router_enforce_override = True
    t2._router_classify_hook = lambda: dec
    t2._router_decision = dec
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _pd(engine=ENGINE_NONE, regime=PR_TRANSITION, reasons=("no_portfolio_consensus",)))
    t2._pending_signal_bar = 3
    t2._bar_idx = 3
    t2._pending_signal_side = Side.SHORT
    t2._pending_stage = "WAITING"
    t2._pending_confirm_count = 0
    t2._pending_signal_id = "XRPUSDT|MR|1787616000000|SHORT|mr-4h-edge-v5"
    t2._try_open = _no_open  # type: ignore[method-assign]
    t2._check_signal = lambda bar: None  # type: ignore[method-assign]
    t2.on_bar(_bar(4))  # suspend 1/1
    t2.on_bar(_bar(5))  # suspended 2 > grace 1 → EXPIRED
    assert t2._pending_stage == "EXPIRED"
    assert t2._last_open_block_reason == "EXPIRED(REGIME_CHANGED)"

    # --- 确认进入趋势：立即 EXPIRED，不得恢复 ---
    t3 = _tiny_trader(confirm_bars=1)
    t3._router_enforce_override = True
    t3._router_classify_hook = lambda: dec
    t3._router_decision = dec
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _pd(engine=ENGINE_TREND, regime="TREND_UP"))
    t3._pending_signal_bar = 3
    t3._bar_idx = 3
    t3._pending_signal_side = Side.SHORT
    t3._pending_stage = "WAITING"
    t3._pending_confirm_count = 0
    t3._pending_signal_id = "SUIUSDT|MR|1787616000000|SHORT|mr-4h-edge-v5"
    t3._try_open = _no_open  # type: ignore[method-assign]
    t3._check_signal = lambda bar: None  # type: ignore[method-assign]
    t3.on_bar(_bar(4))
    assert t3._pending_stage == "EXPIRED"
    assert t3._last_open_block_reason == "EXPIRED(TREND_CONFIRMED)"


def test_with_trend_confirm_handover_does_not_expire_on_trend(monkeypatch):
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "1")
    from types import SimpleNamespace
    from engine.orthogonal import runtime as rt
    from engine.orthogonal.constants import ENGINE_TREND, PR_TREND_UP
    from engine.orthogonal.portfolio_regime import PortfolioDecision

    t = _tiny_trader(confirm_bars=1)
    t._router_enforce_override = True
    dec = SimpleNamespace(regime="RANGE", mr_allowed=True)
    t._router_classify_hook = lambda: dec
    t._router_decision = dec
    t._pending_signal_bar = 3
    t._bar_idx = 3
    t._pending_signal_side = Side.LONG
    t._pending_stage = "WAITING"
    t._pending_confirm_count = 0
    t._pending_signal_id = "TIAUSDT|MR|1787616000000|LONG|mr-4h-edge-v5"
    opened = {"n": 0}

    def _count_open(bar, side=None):
        opened["n"] += 1
        return None
    t._try_open = _count_open  # type: ignore[method-assign]
    t._check_signal = lambda bar: None  # type: ignore[method-assign]
    from types import SimpleNamespace as _SN
    import engine.orthogonal.btc_quality as _bq
    monkeypatch.setattr(_bq, "get_btc_quality", lambda: _SN(state=_SN(quality="READY")))
    monkeypatch.setattr(
        rt,
        "last_portfolio_decision",
        lambda: PortfolioDecision(
            portfolio_regime=PR_TREND_UP,
            portfolio_engine=ENGINE_TREND,
            portfolio_direction="LONG",
            confirmation_source="SLOW",
            confirmation_phase="CONFIRMED",
            raw_regime=PR_TREND_UP,
            effective_at=1.0,
            reason_codes=("slow_confirmed_up",),
            state_version="t",
        ),
    )
    t.on_bar(_bar(4))
    assert t._last_open_block_reason == "TryOpenFailed"
    assert t._pending_stage == "EXPIRED"
    assert opened["n"] == 1
    assert t._pending_origin_engine == "TREND"

def test_startup_warmup_suspends_confirmed_without_hard_expire(monkeypatch):
    """Restore/startup: STARTUP_WARMUP_INCOMPLETE must SUSPEND, not HARD-expire.

    Live morning restart restored CONFIRMED then died as EXPIRED(REGIME_DATA_UNKNOWN)
    because warmup forced engine=NONE/raw=UNKNOWN. That is not a regime change.
    BTC unknown and true data-UNKNOWN stay fail-closed.
    """
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "1")
    monkeypatch.setenv("V5_PORTFOLIO_BRIDGE_BARS", "1")
    from types import SimpleNamespace
    from engine.orthogonal import runtime as rt
    from engine.orthogonal.constants import (
        ENGINE_MR,
        ENGINE_NONE,
        PR_RANGE,
        PR_UNKNOWN,
        REASON_BTC_DATA_UNKNOWN,
        REASON_STARTUP_WARMUP_INCOMPLETE,
    )

    from types import SimpleNamespace as _SN
    import engine.orthogonal.btc_quality as _bq
    monkeypatch.setattr(_bq, "get_btc_quality", lambda: _SN(state=_SN(quality="READY")))

    opened = {"n": 0}

    def _count_open(bar, side=None):
        opened["n"] += 1
        return None

    dec = SimpleNamespace(regime="RANGE", mr_allowed=True)
    t = _tiny_trader(confirm_bars=1)
    t._router_enforce_override = True
    t._router_classify_hook = lambda: dec
    t._router_decision = dec
    t._pending_signal_bar = 3
    t._bar_idx = 3
    t._pending_signal_side = Side.SHORT
    t._pending_stage = "CONFIRMED"
    t._pending_confirm_count = 4
    t._pending_signal_id = "HYPEUSDT|MR|1787702400000|SHORT|mr-4h-edge-v5"
    t._cur_omega = 2.5
    t._try_open = _count_open
    t._check_signal = lambda bar: None

    monkeypatch.setattr(
        rt,
        "last_portfolio_decision",
        lambda: _pd(
            engine=ENGINE_NONE,
            regime=PR_UNKNOWN,
            reasons=(REASON_STARTUP_WARMUP_INCOMPLETE,),
        ),
    )
    for i in range(4, 12):
        t.on_bar(_bar(i))
        assert t._pending_stage == "SUSPENDED"
        assert t._pending_suspend_reason == "STARTUP_WARMUP"
        assert t._pending_confirm_count == 4
        assert t._pending_suspended_bars == 0
        assert t._pending_signal_id == "HYPEUSDT|MR|1787702400000|SHORT|mr-4h-edge-v5"
    assert opened["n"] == 0

    monkeypatch.setattr(
        rt,
        "last_portfolio_decision",
        lambda: _pd(engine=ENGINE_MR, regime=PR_RANGE, reasons=("mixed_range_confirmed",)),
    )
    t.on_bar(_bar(12))
    assert t._pending_stage == "EXPIRED"
    assert t._last_open_block_reason == "TryOpenFailed"
    assert opened["n"] == 1

    t2 = _tiny_trader(confirm_bars=1)
    t2._router_enforce_override = True
    t2._router_classify_hook = lambda: dec
    t2._router_decision = dec
    t2._pending_signal_bar = 3
    t2._bar_idx = 3
    t2._pending_signal_side = Side.SHORT
    t2._pending_stage = "CONFIRMED"
    t2._pending_confirm_count = 4
    t2._pending_signal_id = "WLDUSDT|MR|1787702400000|SHORT|mr-4h-edge-v5"
    t2._try_open = _count_open
    t2._check_signal = lambda bar: None
    monkeypatch.setattr(
        rt,
        "last_portfolio_decision",
        lambda: _pd(engine=ENGINE_NONE, regime=PR_UNKNOWN, reasons=()),
    )
    t2.on_bar(_bar(4))
    assert t2._pending_stage == "EXPIRED"
    assert t2._last_open_block_reason == "EXPIRED(REGIME_DATA_UNKNOWN)"

    t3 = _tiny_trader(confirm_bars=1)
    t3._router_enforce_override = True
    t3._router_classify_hook = lambda: dec
    t3._router_decision = dec
    t3._pending_signal_bar = 3
    t3._bar_idx = 3
    t3._pending_signal_side = Side.SHORT
    t3._pending_stage = "CONFIRMED"
    t3._pending_confirm_count = 4
    t3._pending_signal_id = "XMRUSDT|MR|1787702400000|SHORT|mr-4h-edge-v5"
    t3._try_open = _count_open
    t3._check_signal = lambda bar: None
    monkeypatch.setattr(
        rt,
        "last_portfolio_decision",
        lambda: _pd(
            engine=ENGINE_NONE,
            regime=PR_UNKNOWN,
            reasons=(REASON_STARTUP_WARMUP_INCOMPLETE, REASON_BTC_DATA_UNKNOWN),
        ),
    )
    t3.on_bar(_bar(4))
    assert t3._pending_stage == "EXPIRED"
    assert t3._last_open_block_reason == "EXPIRED(BTC_DATA_UNKNOWN)"

