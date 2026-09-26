#!/usr/bin/env python3
"""verify_scan_candidates.py — 用 parity 全链路验证参数扫描胜出结果
=====================================================================

快速引擎 (bt_v4) 扫描只用于相对寻优; 写配置前必须过 parity 全链路
(run_v5.run_coin, 驱动 V4LiveTrader.on_bar) 复核。

流程 (逐币):
  1. 读入 config/strategies/<coin>02_golden.json, 内存中应用扫描胜出参数
  2. run_v5.run_coin(coin, cfg=候选配置) parity 回测 (不落盘, 零副作用)
  3. 与 outputs/baseline_clean.json 基线对比:
       PASS: n>=base*0.90 AND wr>=base-2pp AND total_R>=base*0.90
       STRONG: n/wr/total_R 均 >= base
  4. PASS/STRONG 才写回配置 (先备份 .bak_scan); FAIL 不动配置

⚠️ 必须在 freq_wr_return_scan.py 完成后运行 (共享 config/strategies 文件)。

用法:
    python scripts/lab/verify_scan_candidates.py
    python scripts/lab/verify_scan_candidates.py --coin ADA AVAX
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

SCAN_REPORT = ROOT / "outputs/freq_wr_return_scan_all.json"
BASELINE = ROOT / "outputs/baseline_clean.json"
VERIFY_REPORT = ROOT / "outputs/scan_parity_verify.json"
CFG_DIR = ROOT / "config/strategies"


def cfg_path(coin: str) -> Path:
    return CFG_DIR / f"{coin.lower()}02_golden.json"


def apply_candidate(cfg: dict, cand: dict) -> dict:
    ex = cfg.get("exit_rules") or {}
    be = cand.get("best_exit") or {}
    mapping_exit = {
        "atr_sl": "atr_sl_multiplier",
        "trail": "trailing_step",
        "max_rr": "max_rr",
        "cooldown": "cooldown_bars",
        "confirm": "confirm_bars",
    }
    for k, cfg_key in mapping_exit.items():
        if k in be and be[k] is not None:
            ex[cfg_key] = be[k]
    sig = cfg.get("signal") or {}
    bs = cand.get("best_signal") or {}
    if bs.get("edge") is not None:
        sig["edge_threshold"] = bs["edge"]
    if bs.get("vol_max") is not None:
        sig["volume_ratio_max"] = bs["vol_max"]
    if bs.get("omega_high") is not None and isinstance(sig.get("omega_range"), list):
        sig["omega_range"] = [sig["omega_range"][0], bs["omega_high"]]
    return cfg


def parity_ok(new: dict, base: dict) -> tuple[str, list[str]]:
    """Returns (verdict, reasons). verdict: STRONG/PASS/FAIL"""
    reasons: list[str] = []
    n_ok = new["n_trades"] >= base["n_trades"] * 0.90
    wr_ok = new["wr"] >= base["wr"] - 0.02
    r_ok = new["total_R"] >= base["total_R"] * 0.90
    if not n_ok:
        reasons.append(f"n_trades {new['n_trades']} < {base['n_trades']*0.9:.0f} (90%)")
    if not wr_ok:
        reasons.append(f"wr {new['wr']*100:.1f}% < {(base['wr']-0.02)*100:.1f}%")
    if not r_ok:
        reasons.append(f"total_R {new['total_R']:.1f} < {base['total_R']*0.9:.1f} (90%)")
    if not (n_ok and wr_ok and r_ok):
        return "FAIL", reasons
    strong = (
        new["n_trades"] >= base["n_trades"]
        and new["wr"] >= base["wr"]
        and new["total_R"] >= base["total_R"]
    )
    return ("STRONG" if strong else "PASS"), []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--coin", nargs="+", default=None)
    args = ap.parse_args()

    scan = json.loads(SCAN_REPORT.read_text(encoding="utf-8"))
    base_all = json.loads(BASELINE.read_text(encoding="utf-8"))

    from run_v5 import run_coin  # noqa: E402 (重型导入放最后)

    coins = [c.upper() for c in args.coin] if args.coin else sorted(scan.keys())
    report: dict = {}
    for coin in coins:
        cand = scan.get(coin)
        base = base_all.get(coin)
        if not cand or "error" in cand or not cand.get("changed"):
            report[coin] = {"verdict": "SKIP", "why": "no candidate / error / unchanged"}
            print(f"[{coin}] SKIP", flush=True)
            continue
        if not base:
            report[coin] = {"verdict": "SKIP", "why": "no parity baseline"}
            print(f"[{coin}] SKIP (no baseline)", flush=True)
            continue

        p = cfg_path(coin)
        bak = p.with_suffix(".json.bak_scan")
        t0 = time.time()
        try:
            cfg = json.loads(p.read_text(encoding="utf-8"))
            cfg = apply_candidate(cfg, cand)
            # 零副作用验证: cfg 内存传入, 不落盘
            m = run_coin(coin, verbose=False, cfg=cfg)
            if not m or not m.get("n_trades"):
                report[coin] = {"verdict": "FAIL", "reasons": ["parity produced no trades"]}
                print(f"[{coin}] FAIL (no trades)", flush=True)
                continue
            verdict, reasons = parity_ok(m, base)
            if verdict != "FAIL":
                # audit_fixes 兼容 list/dict 两种历史结构
                fix_entry = {
                    "source": "freq_wr_return_scan",
                    "best_exit": cand.get("best_exit"),
                    "best_signal": cand.get("best_signal"),
                }
                af = cfg.get("audit_fixes")
                if isinstance(af, dict):
                    af["2026-08-15_scan"] = fix_entry
                elif isinstance(af, list):
                    af.append({"date": "2026-08-15", **fix_entry})
                else:
                    cfg["audit_fixes"] = [{"date": "2026-08-15", **fix_entry}]
                shutil.copy2(p, bak)  # 写回前备份
                p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            report[coin] = {
                "verdict": verdict,
                "reasons": reasons,
                "parity_metrics": {k: m.get(k) for k in
                                   ("n_trades", "wr", "total_R", "ann_pct", "pf", "dd_pct", "max_cl")},
                "baseline": {k: base.get(k) for k in ("n_trades", "wr", "total_R", "ann_pct")},
                "seconds": round(time.time() - t0, 1),
            }
            print(
                f"[{coin}] {verdict} | parity n {base['n_trades']}->{m.get('n_trades')} | "
                f"WR {base['wr']*100:.1f}%->{(m.get('wr') or 0)*100:.1f}% | "
                f"R {base['total_R']:.1f}->{m.get('total_R', 0):.1f} | {time.time()-t0:.0f}s"
                + (f" | {'; '.join(reasons)}" if reasons else ""),
                flush=True,
            )
        except Exception as e:  # noqa: BLE001
            report[coin] = {"verdict": "ERROR", "error": str(e)}
            print(f"[{coin}] ERROR: {e}", flush=True)

    VERIFY_REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    n_pass = sum(1 for v in report.values() if v["verdict"] in ("PASS", "STRONG"))
    print(f"\n[DONE] {n_pass}/{len(report)} pass | report: {VERIFY_REPORT}")


if __name__ == "__main__":
    main()
