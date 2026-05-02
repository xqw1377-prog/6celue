from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5
from engine.backtest import calc_metrics, filter_signals_post_vpe, gen_edge_touch_signals, precompute, vpe_filter_signals
from run_24_dc_baseline_gate import BASELINE, tier_rank


def bt_fixed_stop(H, L, C, O, sig_r, sig_s, stop_pct, trail_step, max_rr, cooldown, confirm_bars, max_hold_bars, cost_per_side):
    n = len(H)
    out = np.empty(len(sig_r), dtype=np.float64)
    ntrades = 0
    last_exit = -1
    for si in range(len(sig_r)):
        sb = int(sig_r[si])
        side = int(sig_s[si])
        eb = sb + int(confirm_bars)
        if eb >= n or eb <= last_exit + int(cooldown):
            continue
        ep_raw = float(O[eb])
        if ep_raw <= 0 or stop_pct <= 0:
            continue
        if side == 0:
            ep = ep_raw * (1.0 + cost_per_side)
        else:
            ep = ep_raw * (1.0 - cost_per_side)
        sd = ep * stop_pct
        if sd <= 1e-12:
            continue
        best_r = 0.0
        tsl = ep - sd if side == 0 else ep + sd
        pr = 0.0
        xb = min(eb + int(max_hold_bars), n) - 1
        exited = False
        for k in range(eb, min(eb + int(max_hold_bars), n)):
            if side == 0:
                if L[k] <= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    xb = k
                    exited = True
                    break
                cr = (H[k] - ep) / sd
            else:
                if H[k] >= tsl:
                    pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0
                    xb = k
                    exited = True
                    break
                cr = (ep - L[k]) / sd
            if cr > best_r:
                best_r = cr
                if best_r >= trail_step:
                    if side == 0:
                        new_tsl = ep + (best_r - trail_step) * sd
                        if new_tsl > tsl:
                            tsl = new_tsl
                    else:
                        new_tsl = ep - (best_r - trail_step) * sd
                        if new_tsl < tsl:
                            tsl = new_tsl
            if best_r >= max_rr:
                pr = max_rr - trail_step
                xb = k
                exited = True
                break
        if not exited:
            if side == 0:
                pr = (C[xb] - ep) / sd
            else:
                pr = (ep - C[xb]) / sd
        exit_cost_r = ep * cost_per_side / sd
        pr -= exit_cost_r
        last_exit = xb
        out[ntrades] = pr
        ntrades += 1
    return out[:ntrades]


def run_coin_uniform(
    coin: str,
    *,
    stop_pct: float = 0.008,
    notional_usd: float = 1000.0,
    leverage: float = 50.0,
    override_trailing_step: float | None = None,
    override_max_rr: float | None = None,
) -> dict | None:
    cfg = run_v5.load_config(coin)
    sig = cfg["signal"]
    ex = cfg.get("exit_rules") or cfg.get("exit") or {}
    risk_cfg = cfg.get("risk") or {}
    omega_low = sig["omega_range"][0]
    omega_high = sig["omega_range"][1]
    edge_thr = sig["edge_threshold"]
    use_kf = sig["kappa_direction_filter"]
    use_af = sig.get("adx_filter", False)
    adx_threshold = sig.get("adx_threshold", 25.0)
    vol_max = sig["volume_ratio_max"]
    cost_per_side = cfg["cost_model"]["total_per_side"]
    trail = float(override_trailing_step) if override_trailing_step is not None else ex.get("trailing_step")
    max_rr = float(override_max_rr) if override_max_rr is not None else ex.get("max_rr")
    cooldown = ex.get("cooldown_bars")
    confirm = ex.get("confirm_bars", 1)
    max_hold = ex.get("max_hold_bars")
    vpe_profile = cfg.get("vpe_profile") or {}
    offline_env = cfg.get("offline_env") or {}
    prev_env: dict[str, str | None] = {}
    for key, value in vpe_profile.items():
        prev_env[key] = os.environ.get(key)
        os.environ[key] = str(value)
    for key, value in offline_env.items():
        if key not in prev_env:
            prev_env[key] = os.environ.get(key)
        os.environ[key] = str(value)
    try:
        df = run_v5.load_data(coin)
        ind = precompute(df)
        years = len(df) / (365.25 * 24 * 20)
        post_omega_mode = str(os.environ.get("VPE_POST_OMEGA_MODE", "range") or "range").strip().lower()
        post_omega_low_mult = float(os.environ.get("VPE_POST_OMEGA_LOW_MULT", "1.0") or 1.0)
        post_omega_high_mult = float(os.environ.get("VPE_POST_OMEGA_HIGH_MULT", "1.0") or 1.0)
        if post_omega_mode in {"range", "on", "full"}:
            post_omega_low = float(omega_low) * post_omega_low_mult
            post_omega_high = float(omega_high) * post_omega_high_mult
        elif post_omega_mode in {"low", "low_only", "lowonly"}:
            post_omega_low = float(omega_low) * post_omega_low_mult
            post_omega_high = 900.0
        else:
            post_omega_low = -1.0
            post_omega_high = 900.0
        post_vol_disable = str(os.environ.get("VPE_POST_VOL_DISABLE", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
        post_vol_mult = float(os.environ.get("VPE_POST_VOL_MULT", "1.0") or 1.0)
        post_vol_override = os.environ.get("VPE_POST_VOL_MAX")
        if post_vol_disable:
            post_vol_max = 1e9
        elif post_vol_override is not None and str(post_vol_override).strip() != "":
            post_vol_max = float(post_vol_override)
        else:
            post_vol_max = float(vol_max) * float(post_vol_mult)
        sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge_thr)
        sig_r, sig_s, _ = vpe_filter_signals(ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s)
        sig_r, sig_s = filter_signals_post_vpe(sig_r, sig_s, ind["omega"], ind["is_event"], ind["vol_ratio"], ind["kappa_mom5"], ind["adx"], ind["pdi"], ind["mdi"], post_omega_low, post_omega_high, post_vol_max, use_kf, use_af, adx_threshold)
        prs = bt_fixed_stop(ind["h"], ind["lo"], ind["c"], ind["o"], sig_r, sig_s, stop_pct, float(trail), float(max_rr), int(cooldown), int(confirm), int(max_hold), float(cost_per_side))
        m = calc_metrics(prs, years, risk_pct=0.008)
        if not m:
            return None
        risk_usd = float(notional_usd) * float(stop_pct)
        m["coin"] = coin
        m["notional_usd"] = float(notional_usd)
        m["leverage"] = float(leverage)
        m["margin_usd"] = float(notional_usd) / float(leverage)
        m["stop_pct"] = float(stop_pct)
        m["risk_usd_per_trade"] = risk_usd
        m["total_pnl_usd"] = round(float(m.get("total_R", 0.0)) * risk_usd, 2)
        m["avg_pnl_usd"] = round(float(m.get("avg_R", 0.0)) * risk_usd, 4)
        return m
    finally:
        for key, old_value in prev_env.items():
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--coins", type=str, default="")
    ap.add_argument("--stop-pct", type=float, default=0.008)
    ap.add_argument("--notional-usd", type=float, default=1000.0)
    ap.add_argument("--leverage", type=float, default=50.0)
    ap.add_argument("--trail-step", type=float, default=float("nan"))
    ap.add_argument("--max-rr", type=float, default=float("nan"))
    args = ap.parse_args()

    t0 = time.time()
    rows = []
    if str(args.coins or "").strip():
        coins = [c.strip().upper() for c in str(args.coins).split(",") if c.strip()]
    else:
        coins = sorted(BASELINE.keys(), key=lambda c: (tier_rank(BASELINE[c]["tier"]), c))

    override_trail = None if np.isnan(float(args.trail_step)) else float(args.trail_step)
    override_max_rr = None if np.isnan(float(args.max_rr)) else float(args.max_rr)

    for coin in coins:
        if coin not in run_v5.COIN_MAP:
            continue
        print(f"RUN {coin}...", flush=True)
        m = run_coin_uniform(
            coin,
            stop_pct=float(args.stop_pct),
            notional_usd=float(args.notional_usd),
            leverage=float(args.leverage),
            override_trailing_step=override_trail,
            override_max_rr=override_max_rr,
        )
        if m is None:
            rows.append({"coin": coin, "error": "NO_RESULT"})
        else:
            rows.append(m)
    out = {
        "generated_at": int(time.time()),
        "experiment": {
            "notional_usd": float(args.notional_usd),
            "leverage": float(args.leverage),
            "stop_pct": float(args.stop_pct),
            "stop_rule": "fixed_price_stop_equivalent_to_40pct_margin_loss",
            "tp_logic": "keep_original_trailing_and_max_rr",
            "override_trailing_step": override_trail,
            "override_max_rr": override_max_rr,
        },
        "rows": rows,
    }
    out_path = ROOT / "outputs" / f"uniform_fixed_stop_{int(time.time())}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("\n" + "=" * 120)
    print(f"{'Coin':<7} {'N':>5} {'WR%':>7} {'PF':>6} {'CL':>4} {'Ann%':>8} {'DD%':>6} {'R/DD':>6} {'PnL$':>10}")
    print("-" * 120)
    for r in rows:
        if r.get("error"):
            print(f"{r['coin']:<7} ERROR {r['error']}")
            continue
        print(f"{r['coin']:<7} {int(r['n_trades']):>5} {float(r['wr'])*100:>7.2f} {float(r['pf']):>6.2f} {int(r['max_cl']):>4} {float(r['ann_pct']):>8.1f} {float(r['dd_pct']):>6.1f} {float(r['r_dd']):>6.1f} {float(r['total_pnl_usd']):>10.2f}")
    print("=" * 120)
    print(f"Wrote {out_path}")
    print(f"Elapsed {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
