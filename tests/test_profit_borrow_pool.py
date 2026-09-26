"""有效保证金池：50% 基础池 + 全仓收益借支。"""

from engine.global_risk_manager import CoinPosition, calc_effective_margin_pool, open_budget_ratio


def test_open_budget_default_is_half(monkeypatch):
    monkeypatch.delenv("V5_OPEN_BUDGET_RATIO", raising=False)
    assert open_budget_ratio() == 0.5


def test_base_pool_without_borrow(monkeypatch):
    monkeypatch.setenv("V5_OPEN_BUDGET_RATIO", "0.5")
    monkeypatch.setenv("V5_PROFIT_BORROW_ROI", "0.20")
    monkeypatch.setenv("V5_PROFIT_BORROW_RATIO", "0.50")
    positions = [
        CoinPosition("A", notional=3000, margin=100, leverage=30, omega=2, tier="A", unrealized_pnl=10),
    ]
    # ROI = 10/100 = 10% < 20% → 无借支
    eff, base, borrow, roi, upnl = calc_effective_margin_pool(1000.0, positions)
    assert abs(base - 500.0) < 1e-9
    assert abs(borrow - 0.0) < 1e-9
    assert abs(eff - 500.0) < 1e-9
    assert abs(roi - 0.10) < 1e-9
    assert abs(upnl - 10.0) < 1e-9


def test_borrow_when_portfolio_roi_reaches_20pct(monkeypatch):
    monkeypatch.setenv("V5_OPEN_BUDGET_RATIO", "0.5")
    monkeypatch.setenv("V5_PROFIT_BORROW_ROI", "0.20")
    monkeypatch.setenv("V5_PROFIT_BORROW_RATIO", "0.50")
    positions = [
        CoinPosition("A", notional=3000, margin=100, leverage=30, omega=2, tier="A", unrealized_pnl=30),
        CoinPosition("B", notional=3000, margin=100, leverage=30, omega=2, tier="A", unrealized_pnl=20),
    ]
    # ROI = 50/200 = 25% → 借支 = 50 * 0.5 = 25
    eff, base, borrow, roi, upnl = calc_effective_margin_pool(1000.0, positions)
    assert abs(base - 500.0) < 1e-9
    assert abs(borrow - 25.0) < 1e-9
    assert abs(eff - 525.0) < 1e-9
    assert abs(roi - 0.25) < 1e-9
    assert abs(upnl - 50.0) < 1e-9


def test_borrow_capped_by_outside_wallet(monkeypatch):
    monkeypatch.setenv("V5_OPEN_BUDGET_RATIO", "0.5")
    monkeypatch.setenv("V5_PROFIT_BORROW_ROI", "0.20")
    monkeypatch.setenv("V5_PROFIT_BORROW_RATIO", "0.50")
    # wallet=100 → outside=50; upnl=200 → raw borrow=100, capped to 50
    positions = [
        CoinPosition("A", notional=1000, margin=50, leverage=20, omega=2, tier="A", unrealized_pnl=200),
    ]
    eff, base, borrow, roi, upnl = calc_effective_margin_pool(100.0, positions)
    assert abs(base - 50.0) < 1e-9
    assert abs(borrow - 50.0) < 1e-9
    assert abs(eff - 100.0) < 1e-9
