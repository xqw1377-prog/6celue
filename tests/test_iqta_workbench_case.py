"""One complete research-workbench case: day → 24 coins → one coin → replay → sourced conclusion."""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from strategy_research.iqta_maps.overview.build import build_module05_pack

BAR = 180_000
DAY = 86_400_000
# 2026-09-19 00:00 Asia/Shanghai
DAY0 = 1_789_747_200_000


def _bars(start_ms: int, n_days: int, bars: int, px0: float, vol: float, drift: float) -> list[dict]:
    rows = []
    px = px0
    for d in range(n_days):
        for i in range(bars):
            ts = start_ms + d * DAY + i * BAR
            px = px * (1.0 + drift)
            rows.append(
                {
                    "timestamp": ts,
                    "open": px,
                    "high": px * 1.001,
                    "low": px * 0.999,
                    "close": px,
                    "volume": vol * (1.0 + 0.15 * (i % 5) + (1.0 if d == n_days - 2 else 0.0)),
                }
            )
    return rows


def _write_case(root: Path) -> tuple[Path, Path]:
    data = root / "data"
    state = root / "state"
    data.mkdir()
    state.mkdir()
    symbols = ["ETHUSDT", "BTCUSDT"] + [f"C{i:02d}USDT" for i in range(22)]
    # pad to 24
    symbols = symbols[:24]
    (state / "run_env.json").write_text(
        json.dumps({"symbols": symbols, "param_hash": "case", "V5_ALLOW_BTC_TRADING": "0"}),
        encoding="utf-8",
    )
    start = DAY0 - 20 * DAY
    for i, sym in enumerate(symbols):
        coin = sym.replace("USDT", "").lower()
        px = 100.0 + i
        drift = 0.00015 if "ETH" in sym or "BTC" in sym else (0.0004 if i % 3 == 0 else -0.0002)
        df = pl.DataFrame(_bars(start, 21, 16, px, 12.0 + i, drift))
        df.write_parquet(data / f"{coin}_futures_3m_4y.parquet")
    research_start = DAY0
    # wallet window = last parquet day
    (state / "wallet_day_ledger.json").write_text(
        json.dumps({
            "day": "2026-10-09",
            "tz": "Asia/Shanghai",
            "window_ms": {"start": research_start, "end": research_start + DAY - 1},
            "wallet": {"upnl_delta": 0.2, "wallet_delta": 0.4},
            "recon": {"aligned": True, "wallet_delta": 0.4, "income_total": 0.4, "residual_wallet_minus_income": 0.0},
            "exchange_income": {
                "realized_pnl": 0.5, "commission": -0.1, "funding": 0.0, "transfer": 0.0,
                "by_symbol_fee": {"ETHUSDT": -0.1},
                "realized_rows": [],
            },
        }),
        encoding="utf-8",
    )
    ts = research_start / 1000 + 60
    (state / "exchange_trade_book.jsonl").write_text(
        json.dumps({"symbol": "ETHUSDT", "income_type": "REALIZED_PNL", "trade_id": "9", "tran_id": 9, "ts": ts, "realized": 0.5}) + "\n",
        encoding="utf-8",
    )
    (state / "trades.jsonl").write_text("", encoding="utf-8")
    events = [
        {"ts": ts + 1, "event": "GATE_BLOCKED", "symbol": "ETHUSDT", "side": "LONG", "reason": "risk_off_no_add_long", "stage": "gate"},
        {"ts": ts + 2, "event": "INTENT_CREATED", "symbol": "ETHUSDT", "side": "SHORT", "reason": "mr_edge", "stage": "intent"},
        {"ts": ts + 3, "event": "ORDER_FILLED", "symbol": "ETHUSDT", "side": "SHORT", "reason": "filled", "stage": "exec"},
    ]
    (state / "execution_events.jsonl").write_text("\n".join(json.dumps(x) for x in events) + "\n", encoding="utf-8")
    beta_btc = [0.001 * ((-1) ** j) for j in range(24)]
    beta_eth = [x * 0.8 + 0.0001 for x in beta_btc]
    (state / "orthogonal_state.json").write_text(
        json.dumps({
            "breadth": {
                "state": "MIXED", "n_up": 3, "n_down": 11, "n_neutral": 8,
                "votes": {"ETHUSDT": {"notional": 100.0, "vote": "DOWN"}, "BTCUSDT": {"notional": 400.0, "vote": "NEUTRAL"}},
            },
            "portfolio": {"effective_regime": "RANGE", "effective_engine": "MR", "directional_bias": "WEAK_DOWN"},
            "beta": {"btc": beta_btc, "coins": {"ETHUSDT": beta_eth}, "last_btc_ts": research_start + 1000},
            "lots": {"ETH|0": {"symbol": "ETH", "entry_direction": "SHORT", "opened_at": research_start + 3000, "origin_engine": "MR", "entry_mode_at_open": "MR_EDGE"}},
        }),
        encoding="utf-8",
    )
    (state / "portfolio_regime_last.json").write_text(
        json.dumps({"portfolio_regime": "RANGE", "portfolio_engine": "MR", "directional_bias": "WEAK_DOWN", "bar_ts_ms": research_start}),
        encoding="utf-8",
    )
    (state / "state.json").write_text(
        json.dumps({
            "agents": {
                "ETHUSDT": {"price": 108.0, "position_open": True, "position_side": "SELL", "position_pnl": -0.2, "price_change_pct": -0.4},
                "BTCUSDT": {"price": 110.0, "position_open": False, "position_side": "", "position_pnl": 0.0, "price_change_pct": 0.1},
            },
            "price_history": {
                "ETHUSDT": [[research_start / 1000 + 10, 107.5], [research_start / 1000 + 400, 108.0]],
                "BTCUSDT": [[research_start / 1000 + 10, 109.5], [research_start / 1000 + 400, 110.0]],
            },
        }),
        encoding="utf-8",
    )
    return state, data


def test_complete_case_day_matrix_coin_replay_sourced(tmp_path, monkeypatch):
    state, data = _write_case(tmp_path)
    monkeypatch.setenv("IQTA_MAPS_RESEARCH_STATE_DIR", str(tmp_path / "research"))
    pack = build_module05_pack(state_dir=state, account_scope="test", data_root=data)
    profiles = pack["profiles"]
    overview = pack["overview"]
    replay = pack["replay"]
    assert profiles["universe_size"] == 24
    assert overview["research_only"] is True
    assert overview["grants_entry_permission"] is False
    assert overview["report_kind"] in ("初报", "终报")
    eth = next(p for p in profiles["profiles"] if p["symbol"] == "ETHUSDT")
    assert eth["maps"]["cn_change"]["value"] is not None
    assert eth["maps"]["btc_resonance"]["value"] is not None
    assert eth["maps"]["volume_push"]["value"] is not None
    assert eth["maps"]["vp_response"]["status"] in ("OK", "KLINE_LAG", "PARTIAL")
    assert eth["maps"]["horizon_7d"]["value"] is not None
    assert any(pt.get("corr_40") is not None for pt in (eth["maps"].get("series") or {}).get("points") or [])
    assert isinstance(eth["observations"], list)
    assert eth["profit"]["path"]
    assert eth["breadth_vote"]["status"] in ("OK", "MISSING")
    # pick ETH, find a loss or opportunity, replay evidence, sourced conclusion
    assert eth["live"]["position_open"] is True
    rb = replay["by_symbol"]["ETHUSDT"]
    assert rb["n_gate_blocked"] >= 1
    assert rb["n_fill"] >= 1
    assert rb["timeline"]
    lanes = {x.get("lane") for x in rb["timeline"]}
    assert "判断" in lanes and "交易" in lanes and "策略" in lanes
    assert rb["timeline"][0]["source"] == "state_live/execution_events.jsonl"
    titles = " ".join(str(f.get("title")) for f in replay["findings"])
    assert "ETH" in titles
    assert overview["headline"]["source"]
    assert overview["questions"]
    assert overview["vs_yesterday"]["n_compared"] >= 1
    assert overview["daily_report"]["paragraphs"]
    assert overview["market_structure"]["n_points"] >= 8
    # isolation still not a product-complete claim
    assert "不代表" in overview["isolation_note"]
