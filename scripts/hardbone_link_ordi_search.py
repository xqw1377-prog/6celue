from __future__ import annotations

import argparse
import copy
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5


BASELINE = {
    "LINK": {"wr": 76.65, "pf": 12.40, "cl": 4, "dd": 6.8, "ann": 346.7, "r_dd": 51.2},
    "ORDI": {"wr": 79.30, "pf": 8.74, "cl": 4, "dd": 10.0, "ann": 427.8, "r_dd": 42.7},
}


def gate_ok(m: dict, b: dict) -> bool:
    return (
        float(m["wr"]) * 100.0 >= b["wr"]
        and float(m["pf"]) >= b["pf"]
        and int(m["max_cl"]) <= int(b["cl"])
        and float(m["dd_pct"]) <= b["dd"]
        and float(m["ann_pct"]) >= b["ann"]
        and float(m["r_dd"]) >= b["r_dd"]
    )


def score(m: dict, b: dict) -> float:
    return (
        (float(m["wr"]) * 100.0 - b["wr"]) * 3.0
        + (float(m["pf"]) - b["pf"]) * 8.0
        + (b["dd"] - float(m["dd_pct"])) * 5.0
        + (float(m["ann_pct"]) - b["ann"]) / 20.0
        + (float(m["r_dd"]) - b["r_dd"]) * 3.0
        + (int(b["cl"]) - int(m["max_cl"])) * 4.0
    )


def mutate_cfg(cfg: dict, rng: random.Random) -> dict:
    c = copy.deepcopy(cfg)
    sig = c["signal"]
    ex = c["exit_rules"]

    # signal layer
    omega_low = rng.choice([0.8, 0.9, 1.0, 1.1, 1.2, 1.3])
    omega_high = rng.choice([2.8, 3.0, 3.2, 3.5, 3.8, 4.2, 4.8])
    if omega_high <= omega_low + 0.2:
        omega_high = omega_low + 0.4
    sig["omega_range"] = [float(omega_low), float(omega_high)]
    sig["volume_ratio_max"] = float(rng.choice([0.22, 0.25, 0.28, 0.30, 0.33, 0.36, 0.40, 0.45]))
    sig["edge_threshold"] = float(rng.choice([0.0038, 0.0042, 0.0046, 0.0050, 0.0054, 0.0058, 0.0062]))
    sig["kappa_direction_filter"] = bool(rng.choice([True, False]))
    sig["adx_filter"] = bool(rng.choice([False, False, True]))
    sig["adx_threshold"] = float(rng.choice([18.0, 20.0, 22.0, 25.0, 28.0, 30.0]))

    # exit layer
    ex["atr_sl_multiplier"] = float(rng.choice([14.0, 16.0, 18.0, 20.0, 22.0, 24.0, 28.0]))
    ex["trailing_step"] = float(rng.choice([0.18, 0.20, 0.22, 0.24, 0.26, 0.28, 0.30]))
    ex["max_rr"] = float(rng.choice([3.8, 4.2, 4.6, 5.0, 5.4, 5.8, 6.2]))
    ex["cooldown_bars"] = int(rng.choice([8, 10, 12, 14, 16, 20, 24]))
    ex["confirm_bars"] = int(rng.choice([1, 2, 3, 4]))
    ex["max_hold_bars"] = int(rng.choice([960, 1200, 1440, 1680, 1920, 2160, 2400]))

    # vpe profile layer (strategy dimension)
    vp = c.setdefault("vpe_profile", {})
    vp["VPE_V_REV_MIN"] = float(rng.choice([0.8, 0.9, 1.0, 1.1, 1.2]))
    vp["VPE_K_REV_MAX"] = float(rng.choice([0.55, 0.60, 0.65, 0.70, 0.75]))
    vp["VPE_E_REV_MAX"] = float(rng.choice([0.60, 0.70, 0.80, 0.90]))
    vp["VPE_K_TREND_MIN"] = float(rng.choice([1.2, 1.3, 1.4, 1.5, 1.6]))
    vp["VPE_E_TREND_MIN"] = float(rng.choice([1.3, 1.4, 1.5, 1.6, 1.7]))
    return c


def run_coin(coin: str, iters: int, seed: int, write: bool) -> dict:
    rng = random.Random(seed)
    base_cfg = run_v5.load_config(coin)
    b = BASELINE[coin]
    baseline_m = run_v5.run_coin(coin, verbose=False, cfg=base_cfg)

    best_any = {"m": baseline_m, "cfg": base_cfg, "s": score(baseline_m, b), "ok": gate_ok(baseline_m, b)}
    best_ok = None

    t0 = time.time()
    for i in range(iters):
        cfg = mutate_cfg(base_cfg, rng)
        m = run_v5.run_coin(coin, verbose=False, cfg=cfg)
        s = score(m, b)
        ok = gate_ok(m, b)
        if s > best_any["s"]:
            best_any = {"m": m, "cfg": cfg, "s": s, "ok": ok}
        if ok and (best_ok is None or s > best_ok["s"]):
            best_ok = {"m": m, "cfg": cfg, "s": s}
        if (i + 1) % 30 == 0:
            print(f"[{coin}] {i+1}/{iters} best_any={best_any['s']:.2f} gate_ok={best_ok is not None}", flush=True)

    chosen = best_ok if best_ok is not None else best_any
    if write:
        out = ROOT / "config" / "strategies" / run_v5.COIN_MAP[coin][0]
        out.write_text(json.dumps(chosen["cfg"], ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {
        "coin": coin,
        "elapsed_sec": round(time.time() - t0, 2),
        "baseline": {
            "wr": round(float(baseline_m["wr"]) * 100.0, 2),
            "pf": baseline_m["pf"],
            "cl": baseline_m["max_cl"],
            "dd": baseline_m["dd_pct"],
            "ann": baseline_m["ann_pct"],
            "r_dd": baseline_m["r_dd"],
            "ok": gate_ok(baseline_m, b),
        },
        "best": {
            "wr": round(float(chosen["m"]["wr"]) * 100.0, 2),
            "pf": chosen["m"]["pf"],
            "cl": chosen["m"]["max_cl"],
            "dd": chosen["m"]["dd_pct"],
            "ann": chosen["m"]["ann_pct"],
            "r_dd": chosen["m"]["r_dd"],
            "ok": gate_ok(chosen["m"], b),
            "score": round(chosen["s"], 3),
        },
        "passed_in_search": best_ok is not None,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Hard-bone strategy-dimension search for LINK/ORDI")
    ap.add_argument("--coin", nargs="+", default=["LINK", "ORDI"])
    ap.add_argument("--iters", type=int, default=180)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--out", type=str, default="outputs/per_coin_opt/hardbone_link_ordi.json")
    args = ap.parse_args()

    out_rows = []
    for i, c in enumerate([x.upper() for x in args.coin]):
        if c not in BASELINE:
            continue
        print(f"\n=== {c} ===", flush=True)
        r = run_coin(c, iters=int(args.iters), seed=int(args.seed) + i * 17, write=bool(args.write))
        out_rows.append(r)
        print(json.dumps(r, ensure_ascii=False, indent=2), flush=True)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(out_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {out}", flush=True)


if __name__ == "__main__":
    main()
