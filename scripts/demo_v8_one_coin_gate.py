#!/usr/bin/env python3
"""
单币 V8（strategy_chain）回跑 + 用 run_24_dc_baseline_gate.BASELINE 做两层门禁对照。

- 不写回 golden；在 outputs 下建 workspace，仅复制 btc02 + 目标币 json。
- 默认窗口可用 --start/--end 缩短（全窗很慢）；输出里会写 window 与 meta。

用法:
  python scripts/demo_v8_one_coin_gate.py SUIUSDT --start 2025-01-01 --end 2025-07-01
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.strategy_chain import run_strategy_chain
from run_24_dc_baseline_gate import BASELINE, evaluate_gates_two_layer


def _utc_iso(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _coin(sym: str) -> str:
    return str(sym).upper().replace("USDT", "")


def _metric_to_gate_row(m: dict) -> dict:
    wr_pct = float(m.get("wr_pct", 0.0) or 0.0)
    return {
        "wr": wr_pct / 100.0,
        "pf": float(m.get("pf", 0.0) or 0.0),
        "max_cl": int(m.get("max_consec_losses", 99) or 99),
        "dd_pct": float(m.get("max_dd_pct", 999.0) or 999.0),
        "ann_pct": float(m.get("ann_return_pct", 0.0) or 0.0),
        "r_dd": float(m.get("r_over_dd", 0.0) or 0.0),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("symbol", nargs="?", default="SUIUSDT", help="例如 SUIUSDT")
    ap.add_argument("--start", default="", help="UTC 日期 YYYY-MM-DD，空则 2025-01-01（演示短窗）")
    ap.add_argument("--end", default="", help="UTC 日期，空则 start+180 天")
    ap.add_argument("--warmup-bars", type=int, default=480)
    ap.add_argument("--source-strategies", type=str, default=str(ROOT / "config" / "strategies"))
    ap.add_argument("--out", type=str, default=str(ROOT / "outputs" / "v8_demo_one_coin"))
    args = ap.parse_args()

    sym = str(args.symbol or "").strip().upper()
    if not sym.endswith("USDT"):
        sym = sym + "USDT"
    coin = _coin(sym)
    if coin == "BTC":
        print("请指定非 BTC 的合约符号（仍会加载 BTC 作为主币）", file=sys.stderr)
        return 2
    if coin not in BASELINE:
        print(f"无 baseline 行: {coin}", file=sys.stderr)
        return 2

    src = Path(args.source_strategies).resolve()
    if not (src / f"{coin.lower()}02_golden.json").exists():
        print(f"缺少策略文件: {src / f'{coin.lower()}02_golden.json'}", file=sys.stderr)
        return 2
    if not (src / "btc02_golden.json").exists():
        print(f"缺少 btc02_golden.json: {src}", file=sys.stderr)
        return 2

    if str(args.start or "").strip():
        start_dt = datetime.strptime(str(args.start).strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        start_dt = datetime(2025, 1, 1, tzinfo=timezone.utc)
    if str(args.end or "").strip():
        end_dt = datetime.strptime(str(args.end).strip(), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        end_dt = start_dt + timedelta(days=180)

    out_root = Path(str(args.out or "").strip() or (ROOT / "outputs" / "v8_demo_one_coin")).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    ws = out_root / "workspace" / sym
    if ws.exists():
        shutil.rmtree(ws)
    ws.mkdir(parents=True)
    shutil.copy2(src / "btc02_golden.json", ws / "btc02_golden.json")
    shutil.copy2(src / f"{coin.lower()}02_golden.json", ws / f"{coin.lower()}02_golden.json")

    report = run_strategy_chain(
        replay_feed_dir="",
        window_start_utc=_utc_iso(start_dt),
        window_end_utc=_utc_iso(end_dt),
        strategy_dir=str(ws),
        warmup_bars=int(args.warmup_bars or 480),
        allow_tiers="SAB",
        daily_top_n=0,
        enable_btc_master_gate=True,
        enable_grm=True,
        wallet_balance_usd=2000.0,
        wallet_rolling=True,
        default_leverage=60,
        max_notional_usd_per_trade=float(0.0),
        signal_tier_s_omega=2.0,
        signal_tier_a_omega=1.0,
        emit_events=False,
        strict_live_parity=True,
        enable_order_matching=False,
        order_ttl_bars=3,
        symbols=["BTCUSDT", sym],
    )

    m_sym = (report.get("metrics") or {}).get("by_symbol") or {}
    m = m_sym.get(sym) or {}
    gate_row = _metric_to_gate_row(m)
    b = BASELINE[coin]
    gate = evaluate_gates_two_layer(coin, gate_row, b, eps_profit={"wr": 0.0, "pf": 0.0, "ann": 0.0, "r_dd": 0.1})

    payload = {
        "note": (
            "V8 replay 指标与 BASELINE 对照；BASELINE 表为全样本口径，若缩短窗口仅作链路/脚本演示，"
            "门禁是否「全窗达标」请以与 RUN24 相同窗再跑。"
        ),
        "symbol": sym,
        "coin": coin,
        "window": {"start": _utc_iso(start_dt), "end": _utc_iso(end_dt), "warmup_bars": int(args.warmup_bars)},
        "baseline": dict(b),
        "v8_metrics": m,
        "gate_input": gate_row,
        "gate": gate,
        "strategy_chain_meta": report.get("meta"),
        "strategy_chain_summary": report.get("summary"),
    }

    out_fp = out_root / f"{sym}_demo.json"
    out_fp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    a = gate_row
    print(
        f"OK wrote {out_fp}\n"
        f"  {sym} | WR={float(m.get('wr_pct',0)):.2f}% PF={m.get('pf')} CL={m.get('max_consec_losses')} "
        f"DD={m.get('max_dd_pct')}% Ann={m.get('ann_return_pct')}% R/DD={m.get('r_over_dd')}\n"
        f"  gate_ok={gate.get('ok')} rigorous_ok={gate.get('rigorous_ok')} profit_ok={gate.get('profit_ok')}"
    )
    if not gate.get("ok"):
        for x in gate.get("rigorous_fails") or []:
            print(f"    [R] {x}")
        for x in gate.get("profit_fails") or []:
            print(f"    [P] {x}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
