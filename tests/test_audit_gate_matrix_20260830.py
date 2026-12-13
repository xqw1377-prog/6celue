"""审计闸门矩阵（2026-08-30 严格复审补充）。

对以下此前零覆盖的 fail-closed 闸门做双向动态验证：
1. TimeSync 陈旧/不确定性分支（此前只测了 MISSING 与 OK）
2. Kill switch（STOP.flag / 回撤 / 检查异常 fail-closed）
3. Daily loss breaker（启用/触发/手动放行）
4. trader._market_data_blocks_new_signal（bar 停滞 / 组合 UNKNOWN / 异常 fail-closed）
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


# ---------------------------------------------------------------------------
# 1) TimeSync gate: stale / uncertainty branches
# ---------------------------------------------------------------------------

class TestTimeSyncGate:
    def _client(self):
        from exchange.binance_client import BinanceClient

        c = BinanceClient(api_key="x", api_secret="y")
        return c

    def _reset(self):
        from exchange.binance_client import BinanceClient

        BinanceClient._clock_skew_blocks_open = False
        BinanceClient._shared_time_sync_ok = False
        BinanceClient._shared_time_sync_monotonic = 0.0
        BinanceClient._shared_last_rtt_ms = 0.0

    def teardown_method(self):
        self._reset()

    def test_stale_sync_blocks_open(self):
        """age > V5_TIME_SYNC_MAX_AGE_S(1800) → TIME_SYNC_STALE 阻塞。"""
        from exchange.binance_client import BinanceClient

        self._reset()
        c = self._client()
        c._time_sync_ok = True
        BinanceClient._shared_time_sync_ok = True
        # 1900s 前——超过 1800s 上限
        BinanceClient._shared_time_sync_monotonic = time.monotonic() - 1900.0
        c._last_rtt_ms = 100.0
        c._apply_clock_skew_gate()
        assert c.clock_skew_blocks_new_opens() is True
        assert c._clock_skew_reason == "TIME_SYNC_STALE"

    def test_fresh_compensated_sync_allows_open(self):
        """3.2s 服务器偏移 + 新鲜同步 → 放行（今晨修复的核心语义）。"""
        from exchange.binance_client import BinanceClient

        self._reset()
        c = self._client()
        c._time_sync_ok = True
        BinanceClient._shared_time_sync_ok = True
        BinanceClient._shared_time_sync_monotonic = time.monotonic() - 30.0
        c._time_offset_ms = 3233  # 今晨实盘观测值
        c._last_rtt_ms = 320.0
        c._apply_clock_skew_gate()
        assert c.clock_skew_blocks_new_opens() is False
        assert c._clock_skew_reason == ""

    def test_uncertainty_excess_blocks_open(self, monkeypatch):
        """rtt*0.5 + age*drift > 上限 → TIME_UNCERTAINTY_EXCESS。"""
        from exchange.binance_client import BinanceClient

        self._reset()
        monkeypatch.setenv("V5_CLOCK_DRIFT_MS_PER_S", "5000")  # 极端漂移假设
        monkeypatch.setenv("V5_MAX_TIME_UNCERTAINTY_MS", "8000")
        c = self._client()
        c._time_sync_ok = True
        BinanceClient._shared_time_sync_ok = True
        # age=100s, drift=5000ms/s → uncertainty≈500000ms >> 8000
        BinanceClient._shared_time_sync_monotonic = time.monotonic() - 100.0
        c._last_rtt_ms = 200.0
        c._apply_clock_skew_gate()
        assert c.clock_skew_blocks_new_opens() is True
        assert c._clock_skew_reason == "TIME_UNCERTAINTY_EXCESS"


# ---------------------------------------------------------------------------
# 2) Kill switch
# ---------------------------------------------------------------------------

class _FakeBalance:
    def __init__(self, initial, total, upnl=0.0):
        self.initial_balance = initial
        self.total_balance = total
        self.unrealized_pnl = upnl


class _FakeStateWriter:
    def __init__(self, balance, trades=None, tmp=""):
        self._state = SimpleNamespace(balance=balance, trades=trades or [])
        self._dir = tmp


class TestKillSwitch:
    def teardown_method(self):
        import engine.live.risk_guards as rg

        rg._KILL = None
        rg._KILL_DIR = ""

    def test_stop_flag_blocks(self, tmp_path, monkeypatch):
        monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "1")
        (tmp_path / "STOP.flag").write_text("stop", encoding="utf-8")
        import engine.live.risk_guards as rg

        rg._KILL = None
        rg._KILL_DIR = ""
        sw = _FakeStateWriter(_FakeBalance(5000, 5000), tmp=str(tmp_path))
        blocked, reason = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
        assert blocked is True
        assert "KILL_SWITCH_ACTIVE" in reason or "STOP" in reason.upper()

    def test_drawdown_over_limit_blocks(self, tmp_path, monkeypatch):
        monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "1")
        monkeypatch.setenv("V5_KILL_SWITCH_MAX_DRAWDOWN_PCT", "0.25")
        import engine.live.risk_guards as rg

        rg._KILL = None
        rg._KILL_DIR = ""
        # Peak 5000 then 3600 = -28% trading DD (first obs is not vs initial_balance).
        sw = _FakeStateWriter(_FakeBalance(5000, 5000), tmp=str(tmp_path))
        rg._equity_drawdown_pct(sw, tmp_path)
        sw = _FakeStateWriter(_FakeBalance(5000, 3600), tmp=str(tmp_path))
        blocked, reason = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
        assert blocked is True
        assert "drawdown" in reason.lower() or "DRAWDOWN" in reason

    def test_healthy_passes(self, tmp_path, monkeypatch):
        monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "1")
        import engine.live.risk_guards as rg

        rg._KILL = None
        rg._KILL_DIR = ""
        sw = _FakeStateWriter(_FakeBalance(5000, 5050), tmp=str(tmp_path))
        blocked, _ = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
        assert blocked is False

    def test_evaluate_exception_fail_closed(self, tmp_path, monkeypatch):
        """V5_RISK_FAIL_CLOSED=1 时检查异常必须阻塞（fail-closed）。"""
        monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "1")
        monkeypatch.setenv("V5_RISK_FAIL_CLOSED", "1")
        import engine.live.risk_guards as rg

        rg._KILL = None
        rg._KILL_DIR = ""
        sw = _FakeStateWriter(_FakeBalance(5000, 5000), tmp=str(tmp_path))
        # _equity_drawdown_pct 抛异常 → kill_switch_blocks_opens 的 except 分支
        monkeypatch.setattr(rg, "_equity_drawdown_pct", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
        blocked, reason = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
        assert blocked is True
        assert "KillSwitchCheckFailed" in reason

    def test_peak_drawdown_not_vs_initial(self, tmp_path, monkeypatch):
        """100 → 200 → 130 is -35% from peak, not +30% vs initial."""
        monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "1")
        monkeypatch.setenv("V5_KILL_SWITCH_MAX_DRAWDOWN_PCT", "0.30")
        import engine.live.risk_guards as rg

        rg._KILL = None
        rg._KILL_DIR = ""
        sw = _FakeStateWriter(_FakeBalance(100, 100), tmp=str(tmp_path))
        blocked, _ = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
        assert blocked is False
        assert abs(rg._equity_drawdown_pct(sw, tmp_path)) < 1e-9
        sw = _FakeStateWriter(_FakeBalance(100, 200), tmp=str(tmp_path))
        blocked, _ = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
        assert blocked is False
        sw = _FakeStateWriter(_FakeBalance(100, 130), tmp=str(tmp_path))
        dd = rg._equity_drawdown_pct(sw, tmp_path)
        assert abs(dd - (-0.35)) < 1e-6
        rg._KILL = None
        rg._KILL_DIR = ""
        blocked, reason = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
        assert blocked is True
        assert "drawdown" in reason.lower() or "DRAWDOWN" in reason

    def test_missing_equity_fail_closed(self, tmp_path, monkeypatch):
        monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "1")
        monkeypatch.setenv("V5_RISK_FAIL_CLOSED", "1")
        import engine.live.risk_guards as rg

        rg._KILL = None
        rg._KILL_DIR = ""
        sw = _FakeStateWriter(None, tmp=str(tmp_path))
        blocked, reason = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
        assert blocked is True
        assert "KillSwitchCheckFailed" in reason or "EQUITY_UNKNOWN" in reason

    def test_first_observation_tags_init_boundary(self, tmp_path, monkeypatch):
        monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "1")
        import engine.live.risk_guards as rg
        import json

        rg._KILL = None
        rg._KILL_DIR = ""
        sw = _FakeStateWriter(_FakeBalance(100, 296.63), tmp=str(tmp_path))
        dd = rg._equity_drawdown_pct(sw, tmp_path)
        assert abs(dd) < 1e-9
        doc = json.loads((tmp_path / "equity_hwm.json").read_text(encoding="utf-8"))
        assert doc.get("init_boundary") is True
        assert abs(float(doc.get("peak_equity") or 0.0) - 296.63) < 1e-6

    def test_withdrawal_does_not_count_as_drawdown(self, tmp_path, monkeypatch):
        monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "1")
        monkeypatch.setenv("V5_KILL_SWITCH_MAX_DRAWDOWN_PCT", "0.20")
        import engine.live.risk_guards as rg
        import json

        rg._KILL = None
        rg._KILL_DIR = ""
        sw = _FakeStateWriter(_FakeBalance(200, 200), tmp=str(tmp_path))
        dd0 = rg._equity_drawdown_pct(sw, tmp_path)
        assert abs(dd0) < 1e-9
        (tmp_path / "wallet_day_ledger.json").write_text(
            json.dumps({
                "exchange_income": {"transfer": -50.0},
                "wallet": {"wallet0": 200.0, "wallet_delta": -50.0},
                "local": {"net": -50.0},
            }),
            encoding="utf-8",
        )
        sw = _FakeStateWriter(_FakeBalance(200, 150), tmp=str(tmp_path))
        dd = rg._equity_drawdown_pct(sw, tmp_path)
        assert abs(dd) < 1e-6
        blocked, _ = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
        assert blocked is False


# ---------------------------------------------------------------------------
# 3) Daily loss breaker
# ---------------------------------------------------------------------------

class TestDailyLossBreaker:
    def teardown_method(self):
        from engine.live.constants import set_daily_loss_breaker_date

        set_daily_loss_breaker_date("")

    def test_disabled_by_default(self, monkeypatch):
        monkeypatch.delenv("V5_DAILY_LOSS_BREAKER_ENABLE", raising=False)
        from engine.live.helpers import _check_daily_loss_breaker

        sw = _FakeStateWriter(_FakeBalance(5000, 1000))
        tripped, _ = _check_daily_loss_breaker(sw)
        assert tripped is False

    def test_trips_on_equity_drawdown(self, tmp_path, monkeypatch):
        """启用 + 当日权益回撤超限 → 熔断；再次调用保持熔断（当日闩锁）。"""
        import datetime as _dt

        monkeypatch.setenv("V5_DAILY_LOSS_BREAKER_ENABLE", "1")
        monkeypatch.setenv("V5_DAILY_LOSS_LIMIT_PCT", "3.0")
        monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
        # 今日首条权益快照 5000，当前 4700 → -6% > 3%
        cst = _dt.timezone(_dt.timedelta(hours=8))
        day0 = _dt.datetime.now(cst).replace(hour=0, minute=0, second=0, microsecond=0)
        snap = tmp_path / "equity_snapshots.jsonl"
        snap.write_text(
            json.dumps({"ts": day0.timestamp() + 60, "wallet": 5000.0, "upnl": 0.0, "equity": 5000.0}) + "\n",
            encoding="utf-8",
        )
        from engine.live.helpers import _check_daily_loss_breaker

        sw = _FakeStateWriter(_FakeBalance(5000, 4700), tmp=str(tmp_path))
        tripped, pct = _check_daily_loss_breaker(sw)
        assert tripped is True, f"应触发熔断, got pct={pct}"
        tripped2, _ = _check_daily_loss_breaker(sw)
        assert tripped2 is True

    def test_manual_resume_releases(self, tmp_path, monkeypatch):
        import datetime as _dt

        monkeypatch.setenv("V5_DAILY_LOSS_BREAKER_ENABLE", "1")
        monkeypatch.setenv("V5_DAILY_LOSS_LIMIT_PCT", "3.0")
        monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
        cst = _dt.timezone(_dt.timedelta(hours=8))
        today = _dt.datetime.now(cst).strftime("%Y-%m-%d")
        (tmp_path / "daily_loss_resume.json").write_text(
            json.dumps({"date": today}), encoding="utf-8"
        )
        from engine.live.helpers import _check_daily_loss_breaker

        sw = _FakeStateWriter(_FakeBalance(5000, 4700), tmp=str(tmp_path))
        tripped, _ = _check_daily_loss_breaker(sw)
        assert tripped is False, "手动放行文件应解除熔断"


# ---------------------------------------------------------------------------
# 4) trader._market_data_blocks_new_signal
# ---------------------------------------------------------------------------

class TestMarketDataBlock:
    def _trader(self):
        from engine.trader import V4LiveTrader

        return V4LiveTrader(
            coin="BTCUSDT",
            omega_low=1.5,
            omega_high=8.0,
            edge_thr=0.02,
            use_kappa_filter=False,
            vol_max=5.0,
            atr_sl=1.5,
            atr_period=14,
            trail_step=1.0,
            max_rr=3.0,
            cooldown=2,
            confirm_bars=2,
            max_hold_bars=480,
            risk_pct=0.01,
            cost_per_side=0.0004,
        )

    def test_stuck_bar_blocks(self):
        t = self._trader()
        t._bar_ts_advanced = False
        assert t._market_data_blocks_new_signal() is True

    def test_portfolio_unknown_blocks(self, monkeypatch):
        """Portfolio ENFORCE + decision UNKNOWN → 必须阻塞（P0 fail-closed）。"""
        import engine.orthogonal.constants as oc
        from engine.orthogonal import runtime as rt

        monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
        t = self._trader()
        t._bar_ts_advanced = True
        fake = SimpleNamespace(
            portfolio_regime=oc.PR_UNKNOWN,
            reason_codes=(),
        )
        monkeypatch.setattr(rt, "last_portfolio_decision", lambda: fake)
        assert t._market_data_blocks_new_signal() is True

    def test_exception_fail_closed(self, monkeypatch):
        """runtime 抛异常时必须阻塞新信号（P0 fail-closed）。"""
        from engine.orthogonal import runtime as rt

        monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
        t = self._trader()
        t._bar_ts_advanced = True

        def _boom():
            raise RuntimeError("runtime unavailable")

        monkeypatch.setattr(rt, "last_portfolio_decision", _boom)
        assert t._market_data_blocks_new_signal() is True
