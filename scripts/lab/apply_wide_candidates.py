#!/usr/bin/env python3
"""apply_wide_candidates.py — 落地宽网格 parity 验证通过的 DOGE/AVAX 候选。

来源: outputs/freq_wr_return_scan_wide_probe.json（子代理只读回测，parity STRONG/PASS）
- DOGE: cooldown 35->7, edge 0.006->0.008, vol_max 0.35->1.5, omega_high 3.325->4.5
        parity n 310->429, WR 73.2%->77.4%, total_R 62.1->90.7 (STRONG)
- AVAX: atr 30->16, trail 0.3->0.25, max_rr 2->3, cooldown 30->7, confirm 4->2,
        edge 0.0045->0.006, vol_max 0.45->0.8, omega_high 12->4.5
        parity n 239->705, WR 76.2%->75.0%(2pp内), total_R 91.1->204.3 (PASS)

写回前备份 .bak_scan，并追加 audit_fixes 记录。
"""
from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CFG_DIR = ROOT / "config" / "strategies"
TODAY = datetime.now().strftime("%Y-%m-%d")

CANDIDATES = {
    "DOGE": {
        "best_exit": {"cooldown": 7},
        "best_signal": {"edge": 0.008, "vol_max": 1.5, "omega_high": 4.5},
        "parity": "STRONG: n 310->429, WR 73.2%->77.4%, total_R 62.1->90.7",
    },
    "AVAX": {
        "best_exit": {"atr_sl": 16.0, "trail": 0.25, "max_rr": 3.0, "cooldown": 7, "confirm": 2},
        "best_signal": {"edge": 0.006, "vol_max": 0.8, "omega_high": 4.5},
        "parity": "PASS: n 239->705, WR 76.2%->75.0%, total_R 91.1->204.3",
    },
}

EXIT_MAP = {
    "atr_sl": "atr_sl_multiplier",
    "trail": "trailing_step",
    "max_rr": "max_rr",
    "cooldown": "cooldown_bars",
    "confirm": "confirm_bars",
}


def apply(coin: str, cand: dict) -> None:
    path = CFG_DIR / f"{coin.lower()}02_golden.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))

    ex = cfg.setdefault("exit_rules", {})
    for k, cfg_key in EXIT_MAP.items():
        if k in cand["best_exit"] and cand["best_exit"][k] is not None:
            ex[cfg_key] = cand["best_exit"][k]

    sig = cfg.setdefault("signal", {})
    bs = cand["best_signal"]
    if bs.get("edge") is not None:
        sig["edge_threshold"] = bs["edge"]
    if bs.get("vol_max") is not None:
        sig["volume_ratio_max"] = bs["vol_max"]
    if bs.get("omega_high") is not None and isinstance(sig.get("omega_range"), list):
        sig["omega_range"] = [sig["omega_range"][0], bs["omega_high"]]

    fix_entry = {
        "source": "freq_wr_return_scan_wide_probe",
        "date": TODAY,
        "parity": cand["parity"],
        "best_exit": cand["best_exit"],
        "best_signal": cand["best_signal"],
    }
    af = cfg.get("audit_fixes")
    if isinstance(af, dict):
        af[f"{TODAY}_wide_scan"] = fix_entry
    elif isinstance(af, list):
        af.append(fix_entry)
    else:
        cfg["audit_fixes"] = [fix_entry]

    bak = path.with_suffix(".json.bak_scan")
    shutil.copy2(path, bak)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[{coin}] written -> {path.name} (backup {bak.name}) | {cand['parity']}")


def main():
    for coin, cand in CANDIDATES.items():
        try:
            apply(coin, cand)
        except Exception as e:  # noqa: BLE001
            print(f"[{coin}] ERROR: {e}", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()
