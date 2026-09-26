#!/usr/bin/env python3
"""freq_wr_return_scan_wide_probe.py — 宽网格验证性扫描 (只读探测)

复用 freq_wr_return_scan.scan_coin 的引擎, 仅把 EXIT_GRID / SIGNAL_GRID
替换为更宽且补上缺口的网格, 对指定币做快速引擎扫描; 对找到新候选(changed=true)
的币, 追加一次 READ-ONLY parity 复核 (run_v5.run_coin, cfg 内存传入, 不写盘)。

⚠️ 只读: 不写 config/strategies/*.json, 不改 .env, 不重启实盘。
结果写入 outputs/freq_wr_return_scan_wide_probe.json (新文件, 不覆盖既有报告)。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import freq_wr_return_scan as f  # noqa: E402  (相对导入同目录脚本)

# ── 宽网格: 在原网格基础上补齐当前配置里高频出现的缺口 ──
# 关键变化: max_rr 补入 2.0/2.5 (原网格只有 3/4/5, 而多数币当前是 2.0/2.5);
# atr_sl 补入 18/20/25/30; cooldown 补入 7/15/20/30/35; confirm 补入 1/2/3/8;
# vol_max 补入更紧的 0.35/0.8 (原网格只有 0.85/1.0/1.5, 全部是放宽方向)。
WIDE_EXIT = {
    "atr_sl": [16.0, 20.0, 22.0, 25.0, 30.0],          # 5
    "trail": [0.15, 0.18, 0.20, 0.22, 0.25, 0.30],     # 6
    "max_rr": [2.0, 2.5, 3.0, 4.0, 5.0],               # 5
    "cooldown": [7, 10, 15, 25, 40],                   # 5
    "confirm": [0, 1, 2, 4],                           # 4
}
WIDE_SIGNAL = {
    "edge": [0.004, 0.006, 0.008],                     # 3
    "vol_max": [0.35, 0.8, 1.5],                       # 3
    "omega_high": [3.0, 4.5, 6.0, 900.0],              # 4
}


def read_only_parity(coin: str, cand: dict) -> dict | None:
    """在内存中应用候选参数做 parity 回测, 不写任何文件。"""
    try:
        from verify_scan_candidates import apply_candidate, parity_ok
        from run_v5 import run_coin

        cfg_path = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg = apply_candidate(cfg, cand)
        m = run_coin(coin, verbose=False, cfg=cfg)
        if not m or not m.get("n_trades"):
            return {"verdict": "FAIL", "reasons": ["parity produced no trades"]}
        base_all = json.loads((ROOT / "outputs" / "baseline_clean.json").read_text(encoding="utf-8"))
        base = base_all.get(coin)
        if not base:
            return {"verdict": "SKIP", "why": "no parity baseline"}
        verdict, reasons = parity_ok(m, base)
        return {
            "verdict": verdict,
            "reasons": reasons,
            "parity_metrics": {k: m.get(k) for k in
                               ("n_trades", "wr", "total_R", "ann_pct", "pf", "dd_pct", "max_cl")},
            "baseline": {k: base.get(k) for k in ("n_trades", "wr", "total_R", "ann_pct")},
        }
    except Exception as e:  # noqa: BLE001
        return {"verdict": "ERROR", "error": str(e)}


def main():
    coins = ["DOGE", "ETH", "AVAX"]
    # 替换模块级网格后, scan_coin 内部引用的即新网格
    f.EXIT_GRID = WIDE_EXIT
    f.SIGNAL_GRID = WIDE_SIGNAL

    report: dict = {}
    for coin in coins:
        t0 = time.time()
        try:
            res = f.scan_coin(coin)
        except Exception as e:  # noqa: BLE001
            res = {"coin": coin, "error": str(e)}
        res["_seconds"] = round(time.time() - t0, 1)
        if res and "error" not in res:
            b, m = res["baseline"], res["best_metrics"]
            print(
                f"[{coin}] {'UPGRADED' if res['changed'] else 'keep'} | "
                f"n {b['n_trades']}->{m['n_trades']} | WR {b['wr']*100:.1f}%->{m['wr']*100:.1f}% | "
                f"total_R {b['total_R']:.1f}->{m['total_R']:.1f} | "
                f"exit={res['best_exit']} sig={res['best_signal']} | {res['_seconds']}s",
                flush=True,
            )
            if res["changed"]:
                res["parity"] = read_only_parity(coin, res)
                p = res["parity"]
                print(f"    parity(只读): {p.get('verdict')} {p.get('reasons', '')}", flush=True)
        else:
            print(f"[{coin}] ERROR: {res}", flush=True)
        report[coin] = res

    out = ROOT / "outputs" / "freq_wr_return_scan_wide_probe.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[REPORT] {out}")


if __name__ == "__main__":
    main()
