"""Eight profit-ledger contract cases — no I/O, no live imports."""

from __future__ import annotations

from strategy_research.iqta_maps.profit_ledger.accounting import (
    UNKNOWN,
    LotState,
    adopted_unknown_cost,
    apply_close,
    apply_open,
    classify_income_type,
    coerce_amount,
    dedupe_cashflows,
    merge_fee_once,
    period_total_usd,
    pnl_r,
    split_unallocated,
)
from strategy_research.iqta_maps.profit_ledger.provenance import provenance_block


def test_duplicate_import_does_not_double_count():
    row = {"symbol": "ETHUSDT", "income_type": "REALIZED_PNL", "trade_id": "1", "tran_id": 9, "ts": 100.0, "amount": 2.0}
    unique, dropped = dedupe_cashflows([row, dict(row), dict(row)], account_scope="live")
    assert len(unique) == 1
    assert dropped == 2
    assert float(unique[0]["amount"]) == 2.0


def test_same_commission_in_book_and_wallet_deducted_once():
    fee = {"symbol": "ETHUSDT", "income_type": "COMMISSION", "trade_id": "c1", "tran_id": 3, "ts": 1.0, "amount": -0.4}
    total, dropped = merge_fee_once(
        book_commission_rows=[fee],
        wallet_commission_rows=[dict(fee)],
        account_scope="live",
    )
    assert dropped == 1
    assert abs(total - (-0.4)) < 1e-12


def test_scale_in_partial_close_conserves_qty_cost_realized():
    lot = LotState(lifecycle_id="L1")
    apply_open(lot, qty=2.0, price=100.0, fee=0.2)
    apply_close(lot, qty=1.0, price=110.0, fee=0.1, side="LONG")
    assert abs(lot.qty - 1.0) < 1e-12
    assert abs(lot.cost_usd - 100.1) < 1e-9
    assert lot.realized_usd > 0
    remaining = lot.cost_usd
    apply_close(lot, qty=1.0, price=90.0, fee=0.1, side="LONG")
    assert lot.qty == 0.0
    assert lot.cost_usd == 0.0
    assert remaining > 0


def test_funding_rebate_transfer_classified_transfer_not_strategy():
    assert classify_income_type("FUNDING_FEE") == "STRATEGY"
    assert classify_income_type("REFERRAL") == "REBATE"
    assert classify_income_type("TRANSFER") == "TRANSFER_NOT_STRATEGY"
    rows = [
        {"symbol": "ETHUSDT", "income_type": "FUNDING_FEE", "amount": -0.05, "trade_id": "f", "ts": 1},
        {"symbol": "", "income_type": "TRANSFER", "amount": 100.0, "trade_id": "t", "ts": 2},
        {"symbol": "ETHUSDT", "income_type": "COMMISSION_REBATE", "amount": 0.01, "trade_id": "r", "ts": 3},
    ]
    allocated, unallocated, _ = split_unallocated(rows)
    assert any(r.get("income_type") == "FUNDING_FEE" for r in allocated)
    assert any(r.get("income_type") == "TRANSFER" for r in unallocated)
    assert not any(r.get("income_type") == "TRANSFER" for r in allocated)


def test_adopted_lot_cost_unknown_does_not_use_adopt_price():
    lot = adopted_unknown_cost(lifecycle_id="adopt1", adopt_price=50.0, qty=2.0)
    assert lot.cost_known is False
    apply_close(lot, qty=1.0, price=60.0, fee=0.0)
    assert lot.realized_usd == 0.0
    assert "close_realized_unknown" in lot.notes
    assert "do_not_use_adopt_price_as_entry" in lot.notes
    assert pnl_r(pnl_usd=1.0, initial_risk_usd=None) == UNKNOWN


def test_unallocated_cashflow_not_spread_to_universe():
    rows = [
        {"symbol": "", "income_type": "REALIZED_PNL", "amount": 3.3, "trade_id": "u", "ts": 1},
        {"symbol": "ETHUSDT", "income_type": "REALIZED_PNL", "amount": 1.0, "trade_id": "e", "ts": 2},
    ]
    allocated, unallocated, unalloc_usd = split_unallocated(rows)
    assert len(allocated) == 1
    assert allocated[0]["symbol"] == "ETHUSDT"
    assert abs(unalloc_usd - 3.3) < 1e-12
    assert len(unallocated) == 1


def test_missing_source_is_none_not_zero():
    assert coerce_amount(None, source_present=False) is None
    assert coerce_amount(0, source_present=False) is None
    assert coerce_amount(0, source_present=True) == 0.0
    assert coerce_amount("1.5", source_present=True) == 1.5


def test_period_total_uses_upnl_delta_not_sum_of_daily_balances():
    # Day1 upnl 5, day2 upnl 7 → period total uses end-start, not 5+7.
    total = period_total_usd(realized_net=2.0, upnl_start=5.0, upnl_end=7.0)
    assert total == 4.0
    assert total != (2.0 + 5.0 + 7.0)


def test_provenance_says_book_is_local_derivation_not_closed_tape():
    p = provenance_block()
    assert p["is_raw_exchange_fill_tape"] is False
    assert p["is_local_derivation"] is True
    assert p["reconcile_closed"] is False
    assert "COMMISSION" in p["does_not_include"]
