"""历史持仓 / 当日汇总 helpers (no Streamlit)."""

from types import SimpleNamespace

from dashboard.trade_view import (
    agent_position_view,
    closed_trades_for_history,
    group_wallet_closes,
    history_roi_pct,
    history_times_ok,
    merge_history_trades,
    realized_rows_from_income_book,
    scan_order_fills_from_jsonl,
    ui_open_position_qty_side,
    ui_symbols_for_open_book,
    wallet_by_symbol_pnl,
    wallet_close_win_stats,
    wallet_realized_rows,
    wallet_close_to_trade,
)


def test_wallet_by_symbol_reads_nested_income():
    ledger = {
        "day": "2026-08-26",
        "exchange_income": {
            "by_symbol_pnl": {"ETHUSDT": -1.55, "SUIUSDT": 1.3},
            "realized_rows": [
                {"symbol": "ETHUSDT", "amount": -1.55, "ts": 1787730957.0, "trade_id": "1"},
            ],
        },
    }
    by_sym = wallet_by_symbol_pnl(ledger)
    assert by_sym["ETHUSDT"] == -1.55
    assert by_sym["SUIUSDT"] == 1.3
    rows = wallet_realized_rows(ledger)
    assert len(rows) == 1
    assert rows[0]["symbol"] == "ETHUSDT"
    assert wallet_by_symbol_pnl(None) == {}
    assert wallet_by_symbol_pnl({"exchange_income": {}}) == {}


def test_closed_trades_for_history_filters_open_and_symbol():
    trades = [
        SimpleNamespace(symbol="ETHUSDT", closed_at=100.0),
        SimpleNamespace(symbol="ETHUSDT", closed_at=0.0),
        SimpleNamespace(symbol="BTCUSDT", closed_at=200.0),
    ]
    out = closed_trades_for_history(trades, ["ETHUSDT", "SUIUSDT"])
    assert [t.symbol for t in out] == ["ETHUSDT"]


def test_ui_open_position_does_not_invent_missing_exchange_row():
    agent = SimpleNamespace(
        position_open=True,
        position_side="BUY",
        position_qty=786.3,
        position_entry=0.73454046,
        position_pnl=4.29,
        v5_state={"position": {"position_qty": 0.0, "entry_price": 0.73454046, "side": "LONG"}},
    )
    qty, side, entry, upnl = ui_open_position_qty_side(None, agent)
    assert qty == 0.0
    assert side == ""
    assert entry == 0.0
    assert upnl == 0.0


def test_ui_open_position_qty_zero_book_is_not_current():
    book = SimpleNamespace(quantity=0.0, side="SELL", entry_price=0.0, unrealized_pnl=0.0)
    agent = SimpleNamespace(
        position_open=True,
        position_side="BUY",
        position_qty=53.0,
        position_entry=7.342792452830189,
        position_pnl=0.0,
        v5_state={"position": {"position_qty": 53.0, "entry_price": 7.3528776, "side": "LONG"}},
    )
    qty, side, entry, _upnl = ui_open_position_qty_side(book, agent)
    assert qty == 0.0
    qty2, side2, _, _ = ui_open_position_qty_side(
        SimpleNamespace(quantity=250.0, side="BUY", entry_price=1.87, unrealized_pnl=16.49),
        agent,
    )
    assert qty2 == 250.0
    assert side2 == "BUY"


def test_group_wallet_closes_sums_same_second_fills():
    rows = [
        {"symbol": "ETHUSDT", "amount": 0.06, "ts": 100.0, "trade_id": "1"},
        {"symbol": "ETHUSDT", "amount": 0.17, "ts": 100.0, "trade_id": "2"},
        {"symbol": "SUIUSDT", "amount": -13.7, "ts": 200.0, "trade_id": "3"},
    ]
    grouped = group_wallet_closes(rows)
    eth = next(g for g in grouped if g["symbol"] == "ETHUSDT")
    assert abs(eth["amount"] - 0.23) < 1e-9
    assert eth["n_fills"] == 2
    assert len(grouped) == 2


def test_wallet_close_win_stats_merges_same_second():
    rows = [
        {"symbol": "OPUSDT", "amount": -1.0, "ts": 100.0, "trade_id": "1"},
        {"symbol": "OPUSDT", "amount": -2.18, "ts": 100.0, "trade_id": "2"},
        {"symbol": "ADAUSDT", "amount": 2.8, "ts": 200.0, "trade_id": "3"},
        {"symbol": "SUIUSDT", "amount": 0.0, "ts": 300.0, "trade_id": "4"},
    ]
    st = wallet_close_win_stats(rows)
    assert st["n"] == 2
    assert st["wins"] == 1
    assert st["losses"] == 1
    assert abs(st["wr"] - 50.0) < 1e-9
    assert abs(st["sum"] - (-0.38)) < 1e-9


def test_realized_rows_from_income_book_filters_day(tmp_path):
    p = tmp_path / "exchange_trade_book.jsonl"
    p.write_text(
        "\n".join(
            [
                '{"day":"2026-09-09","income_type":"REALIZED_PNL","symbol":"SOLUSDT","realized":-4.29,"ts":10,"trade_id":"1"}',
                '{"day":"2026-09-08","income_type":"REALIZED_PNL","symbol":"ADAUSDT","realized":1.0,"ts":9,"trade_id":"2"}',
                '{"day":"2026-09-09","income_type":"COMMISSION","symbol":"SOLUSDT","realized":-0.1,"ts":10,"trade_id":"3"}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    today = realized_rows_from_income_book(p, "2026-09-09")
    assert len(today) == 1
    assert today[0]["symbol"] == "SOLUSDT"
    assert abs(today[0]["amount"] + 4.29) < 1e-9
    all_rows = realized_rows_from_income_book(p)
    assert len(all_rows) == 2


def test_merge_puts_today_wallet_ahead_of_hist_sync():
    local = [
        SimpleNamespace(
            symbol="HYPEUSDT",
            closed_at=50.0,
            opened_at=200.0,
            order_id=9,
            quantity=1.0,
            pnl_usd=-1.0,
            signal_type="V5_HIST_SYNC",
        ),
        SimpleNamespace(
            symbol="OPUSDT",
            closed_at=80.0,
            opened_at=70.0,
            order_id=8,
            quantity=1.0,
            pnl_usd=5.0,
            signal_type="V5_HIST_SYNC",
        ),
    ]
    wallet = [
        {"symbol": "HYPEUSDT", "amount": 1.2, "ts": 50.0, "trade_id": "6"},
        {"symbol": "SUIUSDT", "amount": -13.7, "ts": 90.0, "trade_id": "7"},
    ]
    fills = [
        {
            "event": "ORDER_FILLED",
            "symbol": "SUIUSDT",
            "side": "LONG",
            "ts": 80.0,
            "fill_price": 1.2,
            "fill_qty": 100.0,
            "order_id": 11,
        }
    ]
    out = merge_history_trades(
        local_trades=local,
        wallet_rows=wallet,
        fills=fills,
        symbols=["HYPEUSDT", "SUIUSDT", "OPUSDT"],
    )
    syms = [t.symbol for t in out]
    assert "SUIUSDT" in syms
    assert "OPUSDT" in syms
    hype = [t for t in out if t.symbol == "HYPEUSDT"]
    assert len(hype) == 1
    assert hype[0].signal_type == "WALLET"
    assert abs(float(hype[0].pnl_usd) - 1.2) < 1e-9
    sui = next(t for t in out if t.symbol == "SUIUSDT")
    assert sui.side == "LONG"
    assert abs(sui.quantity - 100.0) < 1e-9


def test_history_times_reject_open_after_close():
    assert history_times_ok(200.0, 50.0) is False
    assert history_times_ok(50.0, 80.0) is True


def test_scan_order_fills_skips_gate_noise(tmp_path):
    p = tmp_path / "execution_events.jsonl"
    lines = []
    for i in range(30):
        lines.append('{"ts": %d, "event": "GATE_BLOCKED", "symbol": "ETHUSDT"}' % (1000 + i))
    lines.append(
        '{"ts": 500.0, "event": "ORDER_FILLED", "symbol": "SUIUSDT", "side": "LONG", '
        '"fill_price": 1.2, "fill_qty": 100}'
    )
    for i in range(20):
        lines.append('{"ts": %d, "event": "GATE_BLOCKED", "symbol": "ETHUSDT"}' % (2000 + i))
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    fills = scan_order_fills_from_jsonl(p, oldest_ts=800.0, lookback_s=400.0)
    assert len(fills) == 1
    assert fills[0]["symbol"] == "SUIUSDT"
    assert float(fills[0]["fill_qty"]) == 100


def test_history_roi_uses_margin_not_fake_one():
    assert history_roi_pct(-13.28, 0.0, 0.0, 8.0) is None
    assert history_roi_pct(8.27, 0.0, 1.2, 10.0) is None
    # 100 qty * 1.2 entry / 8x = 15 margin; +1.5 pnl => +10%
    roi = history_roi_pct(1.5, 100.0, 1.2, 8.0)
    assert roi is not None
    assert abs(roi - 10.0) < 1e-6


def test_wallet_close_derives_exit_from_pnl():
    row = {"symbol": "ETHUSDT", "ts": 200.0, "amount": -10.0}
    fill = {"side": "SHORT", "fill_price": 2500.0, "fill_qty": 1.0, "ts": 100.0, "order_id": 3}
    t = wallet_close_to_trade(row, fill)
    assert abs(t.exit_price - 2510.0) < 1e-6
    assert t.signal_type == "WALLET"
    assert t.exit_reason_cn == "交易所平仓"


def test_ui_symbols_for_open_book_includes_agent_open():
    out = ui_symbols_for_open_book(
        ["ETHUSDT"],
        {"NEARUSDT": SimpleNamespace(quantity=0.0)},
        {"AVAXUSDT": SimpleNamespace(position_open=True, position_qty=53.0)},
    )
    assert "ETHUSDT" in out
    assert "NEARUSDT" in out
    assert "AVAXUSDT" in out


def test_agent_position_view_stale_and_authoritative_flat():
    now = 1_000_000.0
    kind, label = agent_position_view(
        position_open=True,
        snap_ts=now - 5,
        now=now,
        exchange_qty=0.0,
        book_status="AUTHORITATIVE",
        book_ts=now - 1,
    )
    assert kind == "HISTORICAL"
    assert label == "历史"
    kind2, label2 = agent_position_view(
        position_open=True,
        snap_ts=now - 5,
        now=now,
        book_status="POSITIONS_UNKNOWN",
        book_ts=now - 1,
    )
    assert kind2 == "UNKNOWN"
    assert label2 == "未知"
    kind3, label3 = agent_position_view(
        position_open=True,
        snap_ts=now - 5,
        now=now,
        exchange_qty=12.0,
        book_status="AUTHORITATIVE",
        book_ts=now - 1,
    )
    assert kind3 == "CURRENT"
    assert label3 == "持仓中"

