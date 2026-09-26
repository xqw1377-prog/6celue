"""P3.8B read-only audit of scripts/sync_backtest_data_daily.py capabilities."""
from __future__ import annotations

from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def audit_sync_script() -> dict[str, Any]:
    """Document what the daily sync actually provides — not inferred from filenames."""
    script = ROOT / "scripts" / "sync_backtest_data_daily.py"
    fetch = ROOT / "fetch_coin_data.py"
    return {
        "audit_version": "p38b-sync-audit-v1",
        "script_path": str(script),
        "fetch_module": str(fetch),
        "exchange": "binance",
        "api_base": "https://fapi.binance.com",
        "contract_type": "USDT-M perpetual futures",
        "default_interval": "3m",
        "supported_intervals_in_fetch": ["3m"],
        "output_schema": [
            "timestamp", "open", "high", "low", "close", "volume",
            "close_time", "quote_volume", "trades",
        ],
        "output_file_pattern": "data/{coin}_futures_{interval}_{years}y.parquet",
        "filename_years_label_note": "years in filename is a label; default retention trims to ~2y from latest bar",
        "default_retention_years": 2.0,
        "default_fetch_window_years": 2,
        "is_daily_only": False,
        "suitable_for_three_early_engine": True,
        "engine_resample_path": "3m -> 15m via aggregate_15m; daily/4h pressure from 3m TimedBar stream",
        "p38b_requirement": "Must backfill 3m base series; daily/4h are derived — do not use a daily-only sync for cross-section repair",
        "recommended_backfill_flags": {
            "interval": "3m",
            "years": 4,
            "retention_years": 4.0,
            "trim_four_years": False,
            "no_trim_four_years": True,
        },
        "pool_name_in_script": "run24_3m_kline_pool",
    }
