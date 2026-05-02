from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.strategy_chain import run_strategy_chain


def _iso_day(s: str) -> str:
    return datetime.fromisoformat(s).strftime("%Y%m%d")


def main() -> int:
    logging.disable(logging.CRITICAL)
    start = "2022-04-26T00:00:00+00:00"
    end = "2026-04-26T00:00:00+00:00"
    report = run_strategy_chain(
        replay_feed_dir="",
        window_start_utc=start,
        window_end_utc=end,
        strategy_dir="config/strategies",
        warmup_bars=480,
        allow_tiers="SAB",
        daily_top_n=0,
        enable_btc_master_gate=True,
        enable_grm=True,
        wallet_balance_usd=2000.0,
        wallet_rolling=True,
        default_leverage=60,
        max_notional_usd_per_trade=10.0,
        signal_tier_s_omega=2.0,
        signal_tier_a_omega=1.0,
        emit_events=True,
        strict_live_parity=True,
        enable_order_matching=False,
        order_ttl_bars=3,
        symbols=["BTCUSDT", "ETHUSDT"],
    )
    events = report.get("events") or []
    losses = [
        e
        for e in events
        if str(e.get("symbol", "")).upper() == "ETHUSDT"
        and str(e.get("event", "")).startswith("CLOSE_")
        and float(e.get("realized_pnl_usd", 0.0) or 0.0) < 0.0
    ]
    profits = [
        e
        for e in events
        if str(e.get("symbol", "")).upper() == "ETHUSDT"
        and str(e.get("event", "")).startswith("CLOSE_")
        and float(e.get("realized_pnl_usd", 0.0) or 0.0) > 0.0
    ]
    losses.sort(key=lambda x: int(x.get("ts_ms", 0) or 0))
    profits.sort(key=lambda x: int(x.get("ts_ms", 0) or 0))

    out_dir = Path("outputs") / "v8_loss_trades"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"eth_loss_trades_{_iso_day(start)}_{_iso_day(end)}.json"

    eth_row = next((x for x in (report.get("by_symbol") or []) if str(x.get("symbol", "")).upper() == "ETHUSDT"), {})
    payload = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "scope": {
            "mode": "V8 replay",
            "symbol": "ETHUSDT",
            "window_start_utc": start,
            "window_end_utc": end,
        },
        "summary": {
            "eth_executed_opens": int(eth_row.get("executed_opens", 0) or 0),
            "eth_trend_follow_opens": int(eth_row.get("trend_follow_opens", 0) or 0),
            "eth_countertrend_opens": int(eth_row.get("countertrend_opens", 0) or 0),
            "eth_loss_close_count": int(len(losses)),
            "eth_profit_close_count": int(len(profits)),
            "eth_loss_realized_pnl_usd": round(sum(float(x.get("realized_pnl_usd", 0.0) or 0.0) for x in losses), 6),
            "eth_profit_realized_pnl_usd": round(sum(float(x.get("realized_pnl_usd", 0.0) or 0.0) for x in profits), 6),
        },
        "profit_trades": profits,
        "loss_trades": losses,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(out_path), "loss_count": len(losses)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
