"""Daily 24-coin profiles — maps are structured, missing stays missing."""

from __future__ import annotations

import json
from pathlib import Path

from strategy_research.iqta_maps.daily_profiles.build import build_daily_profiles


def _write_universe(tmp_path: Path) -> Path:
    symbols = [
        "HYPEUSDT", "ENAUSDT", "NEARUSDT", "TAOUSDT", "LINKUSDT", "AAVEUSDT",
        "DOGEUSDT", "ADAUSDT", "XMRUSDT", "SUIUSDT", "FETUSDT", "ORDIUSDT",
        "SOLUSDT", "ETHUSDT", "XRPUSDT", "LTCUSDT", "AVAXUSDT", "WLDUSDT",
        "BNBUSDT", "OPUSDT", "TIAUSDT", "RENDERUSDT", "BTCUSDT", "BCHUSDT",
    ]
    (tmp_path / "run_env.json").write_text(
        json.dumps({"symbols": symbols, "param_hash": "test", "V5_ALLOW_BTC_TRADING": "0"}),
        encoding="utf-8",
    )
    (tmp_path / "wallet_day_ledger.json").write_text(
        json.dumps({
            "day": "2026-09-20",
            "tz": "Asia/Shanghai",
            "window_ms": {"start": 1, "end": 9_999_999_999_999},
            "wallet": {"upnl_delta": 1.0, "wallet_delta": 0.5},
            "recon": {"aligned": True, "wallet_delta": 0.5, "income_total": 0.5, "residual_wallet_minus_income": 0.0},
            "exchange_income": {
                "realized_pnl": 1.0, "commission": -0.1, "funding": 0.0, "transfer": 0.0,
                "by_symbol_fee": {"ETHUSDT": -0.1},
                "realized_rows": [],
            },
        }),
        encoding="utf-8",
    )
    (tmp_path / "exchange_trade_book.jsonl").write_text(
        json.dumps({"symbol": "ETHUSDT", "income_type": "REALIZED_PNL", "trade_id": "1", "tran_id": 1, "ts": 10.0, "realized": 1.0})
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "trades.jsonl").write_text("", encoding="utf-8")
    return tmp_path


def test_daily_profiles_cover_24_coins_btc_observer(tmp_path):
    state = _write_universe(tmp_path)
    snap = build_daily_profiles(state_dir=state, account_scope="test", data_root=tmp_path / "nodata")
    assert snap["research_only"] is True
    assert snap["grants_entry_permission"] is False
    assert snap["universe_size"] == 24
    assert len(snap["profiles"]) == 24
    btc = next(p for p in snap["profiles"] if p["symbol"] == "BTCUSDT")
    assert btc["role"] == "OBSERVER"
    eth = next(p for p in snap["profiles"] if p["symbol"] == "ETHUSDT")
    assert eth["profit"]["period_realized_gross_usd"] == 1.0
    assert isinstance(eth["observations"], list)
    res = eth["maps"]["btc_resonance"]
    assert isinstance(res, dict)
    assert res.get("value") is None
    assert res.get("status") == "MISSING"
    assert snap["maps_status"]["label"] in ("MISSING", "PARTIAL")


def test_missing_wallet_not_zero_filled(tmp_path):
    (tmp_path / "run_env.json").write_text(
        json.dumps({"symbols": ["ETHUSDT", "BTCUSDT"], "param_hash": "t", "V5_ALLOW_BTC_TRADING": "0"}),
        encoding="utf-8",
    )
    snap = build_daily_profiles(state_dir=tmp_path, account_scope="test", data_root=tmp_path / "nodata")
    eth = next(p for p in snap["profiles"] if p["symbol"] == "ETHUSDT")
    assert "wallet_day_ledger" in eth["missing_reasons"]
    assert eth["profit"]["period_upnl_delta_usd"] is None
