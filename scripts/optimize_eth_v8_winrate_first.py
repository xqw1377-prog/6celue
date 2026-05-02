from __future__ import annotations

import copy
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.strategy_chain import run_strategy_chain


def _run_eval(strategy_path_eth: Path) -> dict:
    report = run_strategy_chain(
        replay_feed_dir="",
        window_start_utc="2022-04-26T00:00:00+00:00",
        window_end_utc="2026-04-26T00:00:00+00:00",
        strategy_dir="config/strategies",
        strategy_paths={"ETHUSDT": str(strategy_path_eth)},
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
    closes = [
        e
        for e in events
        if str(e.get("symbol", "")).upper() == "ETHUSDT"
        and str(e.get("event", "")).startswith("CLOSE_")
    ]
    profit = [e for e in closes if float(e.get("realized_pnl_usd", 0.0) or 0.0) > 0.0]
    loss = [e for e in closes if float(e.get("realized_pnl_usd", 0.0) or 0.0) < 0.0]
    pnl_profit = float(sum(float(x.get("realized_pnl_usd", 0.0) or 0.0) for x in profit))
    pnl_loss = float(sum(float(x.get("realized_pnl_usd", 0.0) or 0.0) for x in loss))
    n = len(closes)
    return {
        "close_trades": n,
        "profit_trades": len(profit),
        "loss_trades": len(loss),
        "win_rate": (len(profit) / n) if n > 0 else 0.0,
        "win_pnl_usd": pnl_profit,
        "loss_pnl_usd": pnl_loss,
        "net_pnl_usd": pnl_profit + pnl_loss,
        "avg_pnl_usd": ((pnl_profit + pnl_loss) / n) if n > 0 else 0.0,
    }


def _make_candidate(base: dict, *, vol_mul: float = 1.0, edge_mul: float = 1.0, oh_mul: float = 1.0) -> dict:
    c = copy.deepcopy(base)
    sig = c["signal"]
    sig["volume_ratio_max"] = round(max(0.05, min(1.5, float(sig["volume_ratio_max"]) * vol_mul)), 6)
    sig["edge_threshold"] = round(max(0.001, min(0.02, float(sig["edge_threshold"]) * edge_mul)), 6)
    lo = float(sig["omega_range"][0])
    oh = float(sig["omega_range"][1]) * oh_mul
    oh = max(lo + 0.1, min(20.0, oh))
    sig["omega_range"][1] = round(float(oh), 6)
    return c


def main() -> int:
    logging.disable(logging.CRITICAL)
    base_path = ROOT / "config" / "strategies" / "eth02_golden.json"
    base = json.loads(base_path.read_text(encoding="utf-8"))
    out_dir = ROOT / "outputs" / "v8_eth_winrate_opt"
    out_dir.mkdir(parents=True, exist_ok=True)

    # WR-first sweep around prior best direction; stricter edge and slightly tighter volume.
    candidates = [
        ("baseline", 1.0, 1.0, 1.0),
        ("wr1_vol100_edge104", 1.00, 1.04, 1.0),
        ("wr2_vol98_edge106", 0.98, 1.06, 1.0),
        ("wr3_vol95_edge108", 0.95, 1.08, 1.0),
        ("wr4_vol102_edge105", 1.02, 1.05, 1.0),
        ("wr5_vol100_edge106_oh97", 1.00, 1.06, 0.97),
    ]

    rows = []
    baseline_eval = None
    for name, vm, em, om in candidates:
        cfg = _make_candidate(base, vol_mul=vm, edge_mul=em, oh_mul=om)
        cfg_path = out_dir / f"{name}.json"
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        m = _run_eval(cfg_path)
        row = {
            "name": name,
            "params": {
                "volume_ratio_max": cfg["signal"]["volume_ratio_max"],
                "edge_threshold": cfg["signal"]["edge_threshold"],
                "omega_range": cfg["signal"]["omega_range"],
            },
            "metrics": m,
        }
        rows.append(row)
        if name == "baseline":
            baseline_eval = m
        print(
            json.dumps(
                {"stage": "done", "candidate": name, "win_rate": m["win_rate"], "net_pnl_usd": m["net_pnl_usd"]},
                ensure_ascii=False,
            ),
            flush=True,
        )

    if baseline_eval is None:
        raise RuntimeError("baseline missing")

    for r in rows:
        m = r["metrics"]
        guard = {
            "profit_trades_floor": bool(m["profit_trades"] >= baseline_eval["profit_trades"] * 0.80),
            "win_pnl_floor": bool(m["win_pnl_usd"] >= baseline_eval["win_pnl_usd"] * 0.80),
            "net_pnl_floor": bool(m["net_pnl_usd"] >= baseline_eval["net_pnl_usd"] * 0.70),
            "win_rate_improved": bool(m["win_rate"] >= baseline_eval["win_rate"]),
        }
        guard["pass_wr_first"] = bool(
            guard["profit_trades_floor"] and guard["win_pnl_floor"] and guard["net_pnl_floor"] and guard["win_rate_improved"]
        )
        r["wr_first_guard"] = guard

    feasible = [r for r in rows if r.get("wr_first_guard", {}).get("pass_wr_first")]
    best_wr = sorted(feasible, key=lambda x: (x["metrics"]["win_rate"], x["metrics"]["net_pnl_usd"]), reverse=True)[0] if feasible else None

    payload = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "scope": {"mode": "V8 replay", "symbol": "ETHUSDT", "window": ["2022-04-26", "2026-04-26"]},
        "baseline": baseline_eval,
        "candidates": rows,
        "best_pass_wr_first": best_wr,
    }
    out_path = out_dir / "eth_wr_first_result.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "out": str(out_path), "best": (best_wr or {}).get("name", "")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

