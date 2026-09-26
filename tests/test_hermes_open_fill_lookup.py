from __future__ import annotations

import json
from types import SimpleNamespace

from engine.live.agent import V5TradingAgent


def test_lookup_open_fill_ts_reads_execution_jsonl(tmp_path):
    p = tmp_path / "execution_events.jsonl"
    p.write_text(
        json.dumps(
            {
                "ts": 1788692949.0,
                "symbol": "TAOUSDT",
                "event": "ORDER_FILLED",
                "reason": "market_open",
                "bar_ts_ms": 1788692580000,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    dummy = SimpleNamespace(
        symbol="TAOUSDT",
        _last_open_fill_ts=0.0,
        state_writer=SimpleNamespace(_state=None, _dir=tmp_path),
    )
    ts = V5TradingAgent._lookup_open_fill_ts(dummy)
    assert abs(ts - 1788692580.0) < 1e-6
