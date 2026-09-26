# -*- coding: utf-8 -*-
import json
import os
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(r"C:\Users\xqw13\6celue_v5")
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
OUT = ROOT / "analysis" / "trend_chain_20260822"

from run_v5 import load_data
from engine.backtest import bt_triple_engine
from engine.coin_registry import COIN_MAP

COINS = ["BTC", "ETH", "SOL", "HYPE", "ENA"]
os.environ["V5_HTF_WARMUP_BARS"] = "1600"
os.environ["V5_BT_TRIPLE_ENGINE"] = "1"


def run_window(start, end, tag, coins):
    os.environ["BACKTEST_START_DATE"] = start
    os.environ["BACKTEST_END_DATE"] = end
    all_trades = []
    summary = {}
    for coin in coins:
        df = load_data(coin)
        cfg_path = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
        prs, trades = bt_triple_engine(df, str(cfg_path), coin=coin)  # auto BTC bias
        for t in trades:
            t = dict(t)
            t["window"] = tag
            all_trades.append(t)
        by = defaultdict(list)
        for t in trades:
            by[str(t.get("engine_source") or "?")].append(t)

        def stats(xs):
            if not xs:
                return {"n": 0}
            rs = [float(x.get("pnl_r") or 0) for x in xs]
            holds = []
            for x in xs:
                et = int(x.get("entry_ts") or 0)
                xt = int(x.get("exit_ts") or 0)
                if et and xt and xt >= et:
                    holds.append((xt - et) / 180000.0)
            sides = defaultdict(int)
            events = defaultdict(int)
            for x in xs:
                sides[str(x.get("side"))] += 1
                events[str(x.get("event"))] += 1
            return {
                "n": len(xs),
                "avg_R": round(sum(rs) / len(rs), 4),
                "total_R": round(sum(rs), 4),
                "wr": round(sum(1 for r in rs if r > 0) / len(rs), 4),
                "avg_hold_bars": round(sum(holds) / len(holds), 2) if holds else None,
                "sides": dict(sides),
                "exit_events": dict(events),
            }

        summary[coin] = {
            "all": stats(trades),
            "TREND": stats(by.get("TREND", [])),
            "MR": stats(by.get("MR", [])),
        }
        print(tag, coin, summary[coin], flush=True)
    (OUT / f"postfix_{tag}_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (OUT / f"postfix_{tag}_trades.json").write_text(
        json.dumps(all_trades, ensure_ascii=False), encoding="utf-8"
    )
    return summary


if __name__ == "__main__":
    print("ZOOM 5 coins")
    run_window("2026-08-19", "2026-08-22", "zoom", COINS)
    print("ETH long window")
    run_window("2026-06-01", "2026-08-21", "eth_full", ["ETH"])
    print("done")
