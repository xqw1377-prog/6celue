from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.strategy_chain import run_strategy_chain  # noqa: E402


def _utc_now_floor_minute() -> datetime:
    now = datetime.now(timezone.utc)
    return now.replace(second=0, microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay-feed-dir", default="", help="可选：使用录制的 replay feed；不传则用 data/*.parquet")
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--allow-tiers", default="SAB")
    ap.add_argument("--daily-top-n", type=int, default=0)
    ap.add_argument("--enable-btc-master-gate", action="store_true")
    ap.add_argument("--disable-btc-master-gate", action="store_true")
    ap.add_argument("--enable-grm", action="store_true")
    ap.add_argument("--disable-grm", action="store_true")
    ap.add_argument("--wallet-balance-usd", type=float, default=2000.0)
    ap.add_argument("--default-leverage", type=int, default=60)
    ap.add_argument("--max-notional-usd", type=float, default=10.0)
    ap.add_argument("--signal-tier-s-omega", type=float, default=2.0)
    ap.add_argument("--signal-tier-a-omega", type=float, default=1.0)
    ap.add_argument("--out-dir", default="state_live/coin_reviews")
    args = ap.parse_args()

    enable_btc = True
    if args.enable_btc_master_gate:
        enable_btc = True
    if args.disable_btc_master_gate:
        enable_btc = False

    enable_grm = True
    if args.enable_grm:
        enable_grm = True
    if args.disable_grm:
        enable_grm = False

    end = _utc_now_floor_minute()
    start = end - timedelta(hours=int(args.hours))

    out_dir = (_ROOT / args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    symbols = []
    if str(args.replay_feed_dir or "").strip():
        bars = (Path(str(args.replay_feed_dir)).resolve() / "bars")
        if bars.exists():
            symbols = sorted({p.stem.upper() for p in bars.glob("*.jsonl") if p.is_file()})

    if not symbols:
        cfg_dir = _ROOT / "config" / "strategies"
        symbols = sorted({p.stem.upper().replace("02_GOLDEN", "") + "USDT" for p in cfg_dir.glob("*02_golden.json")})

    reports = []
    for sym in symbols:
        if sym == "BTCUSDT":
            continue
        rep = run_strategy_chain(
            replay_feed_dir=str(args.replay_feed_dir or "").strip(),
            window_start_utc=_iso(start),
            window_end_utc=_iso(end),
            warmup_bars=500,
            allow_tiers=str(args.allow_tiers),
            daily_top_n=int(args.daily_top_n),
            enable_btc_master_gate=bool(enable_btc),
            enable_grm=bool(enable_grm),
            wallet_balance_usd=float(args.wallet_balance_usd),
            default_leverage=int(args.default_leverage),
            max_notional_usd_per_trade=float(args.max_notional_usd),
            signal_tier_s_omega=float(args.signal_tier_s_omega),
            signal_tier_a_omega=float(args.signal_tier_a_omega),
            emit_events=False,
            symbols=[sym, "BTCUSDT"],
        )
        summary = rep.get("summary", {}) or {}
        realized = float(summary.get("realized_pnl_usd_total", 0.0) or 0.0)
        opens = int(summary.get("executed_opens", 0) or 0)
        closes = int(summary.get("close_events", 0) or 0)
        win = 0
        loss = 0
        by_symbol = rep.get("by_symbol") or []
        for r in by_symbol:
            if str(r.get("symbol", "")).upper() != sym:
                continue
            v = float(r.get("realized_pnl_usd", 0.0) or 0.0)
            if v > 0:
                win += 1
            elif v < 0:
                loss += 1

        suggestions = []
        if opens >= 3 and realized < 0:
            suggestions.append("近期实现PnL为负；建议提高 S 阈值或改为仅开 S（减少弱信号）。")
        if opens == 0:
            suggestions.append("窗口内无开仓；可降低阈值/关闭部分 Gate，或扩大窗口观察。")
        if closes == 0 and opens > 0:
            suggestions.append("窗口内有开仓但无平仓；建议检查 max_hold/timeout 与止盈止损触发条件。")

        review = {
            "symbol": sym,
            "window_start_utc": _iso(start),
            "window_end_utc": _iso(end),
            "executed_opens": opens,
            "rejected_opens": int(summary.get("rejected_opens", 0) or 0),
            "close_events": closes,
            "realized_pnl_usd": realized,
            "suggestions": suggestions,
            "generated_at": time.time(),
        }
        (out_dir / f"{sym}.json").write_text(json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8")
        reports.append(review)

    index = {
        "generated_at": time.time(),
        "window_start_utc": _iso(start),
        "window_end_utc": _iso(end),
        "count": len(reports),
        "symbols": [r["symbol"] for r in reports],
    }
    (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "out_dir": str(out_dir), "index": index}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

