"""Offline, out-of-sample: MR exit-ladder variants on backtest MR entries (3m bars).

Entries come from bt_triple_engine driving the live V4LiveTrader over the
window (no live env pins). Each MR entry (entry price, initial stop, side) is
then re-exited under every Variant from replay_mr_trail on the same 3m bars.
One position at a time is kept as the engine produced it; a variant that would
exit later does not suppress the engine's next entry (noted in the report).

    python bt_mr_trail_6m.py run COIN [START END]   -> entries_COIN.json
    python bt_mr_trail_6m.py summary                -> report_bt_6m.json
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
OUT = HERE / "bt6m"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import replay_mr_trail as rp  # noqa: E402

START, END = "2026-04-20", "2026-10-20"
COINS = [
    "AAVE", "ADA", "AVAX", "BCH", "BNB", "DOGE", "ENA", "ETH", "FET", "HYPE", "LINK", "LTC",
    "NEAR", "OP", "ORDI", "RENDER", "SOL", "SUI", "TAO", "TIA", "WLD", "XMR", "XRP",
]


def run_coin(coin: str, start: str, end: str) -> None:
    os.chdir(ROOT)
    os.environ["V5_HTF_WARMUP_BARS"] = "1600"
    os.environ["V5_BT_TRIPLE_ENGINE"] = "1"
    os.environ["BACKTEST_START_DATE"] = start
    os.environ["BACKTEST_END_DATE"] = end
    from engine.backtest import bt_triple_engine
    from engine.coin_registry import COIN_MAP
    from engine.trader import EventType, V4LiveTrader
    from run_v5 import load_data

    opens: list[dict] = []
    orig = V4LiveTrader.on_bar

    def on_bar(self, bar):
        events = orig(self, bar)
        for e in events or []:
            if e.event in {EventType.OPEN_LONG, EventType.OPEN_SHORT}:
                opens.append({
                    "ts": int(bar.timestamp),
                    "side": 1 if e.event == EventType.OPEN_LONG else -1,
                    "entry": float(getattr(e, "entry_price", 0.0) or 0.0),
                    "stop": float(getattr(e, "stop_loss", 0.0) or 0.0),
                    "engine": str(getattr(e, "engine_source", "") or "MR"),
                    "tier": str(getattr(e, "signal_tier", "") or ""),
                })
        return events

    V4LiveTrader.on_bar = on_bar
    t0 = time.time()
    df = load_data(coin)
    cfg = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    _, trades = bt_triple_engine(df, str(cfg), coin=coin)
    eng_r = {int(t["entry_ts"]): (float(t["pnl_r"]), str(t.get("event") or "")) for t in trades}
    start_ms = int(datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)
    rows = []
    for o in opens:
        if o["ts"] < start_ms or o["engine"].upper() != "MR" or o["entry"] <= 0 or o["stop"] <= 0:
            continue
        r = eng_r.get(o["ts"])
        o["engine_r"], o["engine_exit"] = (r if r else (None, ""))
        rows.append(o)
    bars = np.column_stack([
        df["timestamp"].to_numpy().astype(np.float64),
        df["high"].to_numpy().astype(np.float64),
        df["low"].to_numpy().astype(np.float64),
        df["close"].to_numpy().astype(np.float64),
    ])
    OUT.mkdir(parents=True, exist_ok=True)
    np.save(OUT / f"bars_{coin}.npy", bars)
    (OUT / f"entries_{coin}.json").write_text(json.dumps(rows), encoding="utf-8")
    print(f"{coin}: {len(rows)} MR entries, {len(df)} bars, {time.time() - t0:.0f}s", flush=True)


def summary() -> None:
    per = defaultdict(lambda: defaultdict(list))
    months = defaultdict(lambda: defaultdict(float))
    eng_cmp = []
    n_all = 0
    for coin in COINS:
        fe = OUT / f"entries_{coin}.json"
        if not fe.exists():
            print("missing", coin)
            continue
        entries = json.loads(fe.read_text(encoding="utf-8"))
        bars = np.load(OUT / f"bars_{coin}.npy")
        p = rp.golden(f"{coin}USDT")
        for o in entries:
            sd = abs(o["entry"] - o["stop"])
            if sd <= 0 or (o["side"] == 1 and o["stop"] >= o["entry"]) or (o["side"] == -1 and o["stop"] <= o["entry"]):
                continue
            # bt entry price already carries cost_per_side; charge only the exit side
            fee_r = rp.FEE_SIDE * o["entry"] / sd
            t = {"symbol": coin, "side": o["side"], "entry": o["entry"], "stop": o["stop"], "open": o["ts"] / 1000.0 + 180}
            n_all += 1
            mon = datetime.fromtimestamp(o["ts"] / 1000, timezone.utc).strftime("%Y-%m")
            for v in rp.VARIANTS:
                r, why, best = rp.simulate(t, bars, p, v)
                r -= fee_r
                per[v.name]["r"].append(r)
                per[v.name][f"coin:{coin}"].append(r)
                months[mon][v.name] += r
                if v.name == "L_live_elif" and o.get("engine_r") is not None:
                    eng_cmp.append((r, float(o["engine_r"])))
            months[mon]["n"] += 1

    rep = {"window": [START, END], "n": n_all, "variants": {}, "months": months}
    print(f"MR entries {START}..{END}: {n_all}")
    if eng_cmp:
        a = np.array(eng_cmp)
        print(f"sanity: L_live_elif vs engine own exit (n={len(a)}): mean {a[:, 0].mean():+.3f} vs {a[:, 1].mean():+.3f}, corr {np.corrcoef(a[:, 0], a[:, 1])[0, 1]:.2f}")
    base = np.array(per["L_live_elif"]["r"])
    print(f"\n{'variant':22s} {'expR':>7s} {'win%':>6s} {'scratch%':>9s} {'sumR':>8s} {'vs_live':>8s} {'coins_better':>13s} {'months_better':>14s}")
    for v in rp.VARIANTS:
        x = np.array(per[v.name]["r"])
        coins_better = sum(
            1 for c in COINS
            if per[v.name].get(f"coin:{c}") and np.sum(per[v.name][f"coin:{c}"]) > np.sum(per["L_live_elif"][f"coin:{c}"]) + 1e-9
        )
        coins_n = sum(1 for c in COINS if per[v.name].get(f"coin:{c}"))
        mb = sum(1 for m in months if months[m][v.name] > months[m]["L_live_elif"] + 1e-9)
        rep["variants"][v.name] = {
            "exp_r": float(x.mean()), "win": float((x > 0).mean()), "scratch": float((np.abs(x) < 0.1).mean()),
            "sum_r": float(x.sum()), "coins_better": coins_better, "months_better": mb,
        }
        print(f"{v.name:22s} {x.mean():+7.3f} {(x > 0).mean() * 100:6.1f} {(np.abs(x) < 0.1).mean() * 100:9.1f} {x.sum():+8.1f} {x.sum() - base.sum():+8.1f} {coins_better:>7d}/{coins_n:<5d} {mb:>8d}/{len(months):<5d}")
    print("\n== monthly sum R ==")
    for m in sorted(months):
        print(m, f"n={int(months[m]['n']):4d}", " ".join(f"{v.name[:2]}={months[m][v.name]:+7.1f}" for v in rp.VARIANTS))
    (HERE / "report_bt_6m.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "run":
        run_coin(sys.argv[2], *(sys.argv[3:5] if len(sys.argv) >= 5 else (START, END)))
    else:
        summary()
