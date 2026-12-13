"""Offline, out-of-sample: MR exit-ladder variants on research-backtest signals.

Signals: run_v5.run_coin's own MR pipeline (edge-touch -> VPE -> post-VPE
filters), captured before its parity backtest runs. Entries follow
bt_v4_ladder_trace exactly (signal bar + confirm_bars open, ATR*atr_sl stop,
cost_per_side on entry, cooldown after each exit), simulated sequentially per
variant on 3m bars, so a later exit can suppress a later signal.

L_live_elif is the exclusive rung chain shared by engine/trader.py and the
njit bt_v4_ladder; it must reproduce bt_v4_ladder's pnl (simulator check).
A_nonexclusive applies stage locks and the trail rung together.

    python bt_mr_trail_2y.py run COIN   -> bt2y/COIN.json
    python bt_mr_trail_2y.py summary    -> report_bt_2y.json
"""
from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
OUT = HERE / "bt2y"
sys.path.insert(0, str(ROOT))

START = "2024-10-20"
COINS = [
    "AAVE", "ADA", "AVAX", "BCH", "BNB", "DOGE", "ENA", "ETH", "FET", "HYPE", "LINK", "LTC",
    "NEAR", "OP", "ORDI", "RENDER", "SOL", "SUI", "TAO", "TIA", "WLD", "XMR", "XRP",
]


@dataclass(frozen=True)
class Variant:
    name: str
    trail_mult: float = 1.0
    trail_from: float = 0.0
    trail_on: bool = True
    stages_on: bool = True
    live_elif: bool = False


VARIANTS = [
    Variant("L_live_elif", live_elif=True),
    Variant("A_nonexclusive"),
    Variant("B_trail_x2", trail_mult=2.0),
    Variant("C_trail_from_0.5R", trail_from=0.5),
    Variant("D_trail_from_1.0R", trail_from=1.0),
    Variant("E_stages_only", trail_on=False),
]


def dd_pct(atr_k: float, atr_mean_k: float, roi: float) -> float:
    dd = 0.30
    if atr_k == atr_k and atr_mean_k > 0:
        rel = atr_k / atr_mean_k
        if rel > 1.3:
            dd = 0.35
        elif rel < 0.7:
            dd = 0.15
    if roi >= 3.0:
        dd = 0.10
    return dd


def run_variant(v: Variant, H, L, C, O, atr, atr_mean, sig_r, sig_s, p: dict) -> list[dict]:
    """bt_v4_ladder_trace trade loop with a pluggable stop ladder. side 0=LONG 1=SHORT."""
    n = len(H)
    out = []
    last_exit = -1
    ts_step = p["trail_step"]
    give = ts_step * v.trail_mult
    act = max(give, v.trail_from)
    for si in range(len(sig_r)):
        sb = int(sig_r[si])
        side = int(sig_s[si])
        eb = sb + p["confirm"] if p["confirm"] > 0 else sb + 1
        if eb >= n or eb <= last_exit + p["cooldown"] or np.isnan(atr[sb]):
            continue
        sd = atr[sb] * p["atr_sl"]
        ep_raw = O[eb]
        if sd < 1e-12 or ep_raw < 1e-12:
            continue
        cps = p["cost"]
        ep = ep_raw * (1.0 + cps) if side == 0 else ep_raw * (1.0 - cps)
        sgn = 1.0 if side == 0 else -1.0
        tsl = ep - sgn * sd
        best = 0.0
        xb = min(eb + p["max_hold"], n) - 1
        pr = None
        reason = "TIMEOUT"
        for k in range(eb, min(eb + p["max_hold"], n)):
            if (side == 0 and L[k] <= tsl) or (side == 1 and H[k] >= tsl):
                pr = sgn * (tsl - ep) / sd
                reason = "TRAIL" if best >= ts_step else "STOP"
                xb = k
                break
            cr = (H[k] - ep) / sd if side == 0 else (ep - L[k]) / sd
            if cr > best:
                best = cr
            if v.live_elif:
                if best >= p["stage3"]:
                    lock = best * (1.0 - dd_pct(atr[k], atr_mean[k], best))
                elif best >= p["stage2"]:
                    lock = 0.5
                elif best >= p["stage1"]:
                    lock = 0.0
                elif best >= ts_step:
                    lock = best - ts_step
                else:
                    lock = None
                if lock is not None:
                    cand = ep + sgn * lock * sd
                    tsl = max(tsl, cand) if side == 0 else min(tsl, cand)
            else:
                if v.stages_on:
                    if best >= p["stage3"]:
                        cr_close = sgn * (C[k] - ep) / sd
                        if cr_close <= best * (1.0 - dd_pct(atr[k], atr_mean[k], best)):
                            pr, reason, xb = cr_close, "STAGE3_DD", k
                            break
                    if best >= p["stage2"]:
                        cand = ep + sgn * 0.5 * sd
                        tsl = max(tsl, cand) if side == 0 else min(tsl, cand)
                    elif best >= p["stage1"]:
                        tsl = max(tsl, ep) if side == 0 else min(tsl, ep)
                if v.trail_on and best >= act:
                    cand = ep + sgn * (best - give) * sd
                    tsl = max(tsl, cand) if side == 0 else min(tsl, cand)
            if best >= p["max_rr"]:
                pr = p["max_rr"] - ts_step
                reason, xb = "MAX_RR", k
                break
        if pr is None:
            pr = sgn * (C[xb] - ep) / sd
        pr -= cps * ep / sd
        fund_r = 0.0
        if p["fund_rate"] > 0 and p["fund_bars"] > 0:
            n_fund = (xb - eb) // p["fund_bars"]
            if n_fund > 0:
                fund_r = (-1.0 if side == 0 else 1.0) * p["fund_rate"] * ep / sd * n_fund
                pr += fund_r
        last_exit = xb
        out.append({"eb": eb, "xb": xb, "side": side, "r": float(pr), "best": float(best), "why": reason,
                    "cost_r": float(cps * (ep_raw + ep) / sd), "fund_r": float(fund_r), "sd_pct": float(sd / ep_raw)})
    return out


def run_coin(coin: str) -> None:
    os.chdir(ROOT)
    os.environ["V5_BT_TRIPLE_ENGINE"] = "0"
    os.environ["BACKTEST_START_DATE"] = START
    import run_v5
    from engine.backtest import _compute_atr_24h_mean_series, bt_v4_ladder_trace, precompute

    captured = {}

    def capture(df, cfg_path, sig_r, sig_s, coin=""):
        captured.update(df=df, cfg_path=cfg_path, sig_r=np.asarray(sig_r), sig_s=np.asarray(sig_s))
        return np.zeros(0)

    run_v5.bt_v4_trader_parity = capture
    t0 = time.time()
    run_v5.run_coin(coin, verbose=False, triple_engine=False)
    df, cfg_path = captured["df"], captured["cfg_path"]
    cfg = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
    ex = cfg["exit_rules"]
    p = {
        "trail_step": float(ex["trailing_step"]),
        "stage1": float(ex.get("stage1_roi", 0.5) or 0.5),
        "stage2": float(ex.get("stage2_roi", 1.0) or 1.0),
        "stage3": float(ex.get("stage3_roi", 2.0) or 2.0),
        "max_rr": float(ex["max_rr"]),
        "max_hold": int(ex["max_hold_bars"]),
        "cooldown": int(ex["cooldown_bars"]),
        "confirm": int(ex["confirm_bars"]),
        "atr_sl": float(ex["atr_sl_multiplier"]),
        "cost": float(cfg["cost_model"]["total_per_side"]),
    }
    try:
        from engine.funding_fee import funding_interval_bars, funding_rate_8h

        p["fund_rate"], p["fund_bars"] = float(funding_rate_8h()), int(funding_interval_bars())
    except Exception:
        p["fund_rate"], p["fund_bars"] = 0.0, 0
    ind = precompute(df)
    H, L, C, O = ind["h"], ind["lo"], ind["c"], ind["o"]
    atr_period = int(ex["atr_period"])
    tr = np.empty(len(H))
    tr[0] = H[0] - L[0]
    tr[1:] = np.maximum(H[1:] - L[1:], np.maximum(np.abs(H[1:] - C[:-1]), np.abs(L[1:] - C[:-1])))
    cs = np.cumsum(tr)
    atr = np.full(len(H), np.nan)
    atr[atr_period - 1:] = (cs[atr_period - 1:] - np.concatenate([[0.0], cs[: len(H) - atr_period]])) / atr_period
    atr_mean = _compute_atr_24h_mean_series(ind["atr"], window=480)
    ts = df["timestamp"].to_numpy()
    sig_r, sig_s = captured["sig_r"], captured["sig_s"]
    ref_pnl, ref_trades = bt_v4_ladder_trace(df, str(cfg_path), sig_r, sig_s, coin=coin)
    res = {"coin": coin, "params": p, "n_bars": int(len(df)), "ts0": int(ts[0]), "ts1": int(ts[-1]),
           "ref": {"n": len(ref_pnl), "mean": float(np.mean(ref_pnl)) if len(ref_pnl) else 0.0}, "variants": {}}
    for v in VARIANTS:
        tr = run_variant(v, H, L, C, O, atr, atr_mean, sig_r, sig_s, p)
        for t in tr:
            t["ts"] = int(ts[t["eb"]])
        res["variants"][v.name] = tr
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{coin}.json").write_text(json.dumps(res), encoding="utf-8")
    np.savez_compressed(OUT / f"{coin}_arrays.npz", H=H, L=L, C=C, O=O, atr=atr, atr_mean=atr_mean, ts=ts,
                        sig_r=sig_r, sig_s=sig_s, p=json.dumps(p))
    a = res["variants"]["L_live_elif"]
    print(
        f"{coin}: bars={len(df)} signals={len(sig_r)} ref n={res['ref']['n']} mean={res['ref']['mean']:+.3f} | "
        f"L n={len(a)} mean={np.mean([t['r'] for t in a]) if a else 0:+.3f} | {time.time() - t0:.0f}s",
        flush=True,
    )


def summary() -> None:
    rows = defaultdict(list)
    by_q = defaultdict(lambda: defaultdict(float))
    by_coin = defaultdict(dict)
    nq = defaultdict(lambda: defaultdict(int))
    checks = []
    for coin in COINS:
        f = OUT / f"{coin}.json"
        if not f.exists():
            print("missing", coin)
            continue
        res = json.loads(f.read_text(encoding="utf-8"))
        a = res["variants"]["L_live_elif"]
        checks.append((coin, res["ref"]["n"], res["ref"]["mean"], len(a), float(np.mean([t["r"] for t in a])) if a else 0.0))
        for name, tr in res["variants"].items():
            rs = [t["r"] for t in tr]
            rows[name].extend(rs)
            by_coin[coin][name] = float(np.sum(rs))
            for t in tr:
                d = datetime.fromtimestamp(t["ts"] / 1000, timezone.utc)
                q = f"{d.year}Q{(d.month - 1) // 3 + 1}"
                by_q[q][name] += t["r"]
                nq[q][name] += 1

    print("== simulator check: L_live_elif vs njit bt_v4_ladder ==")
    for c in checks:
        print(f"  {c[0]:7s} ref n={c[1]:5d} mean={c[2]:+.3f}   A n={c[3]:5d} mean={c[4]:+.3f}")
    names = [v.name for v in VARIANTS]
    print(f"\n{'variant':22s} {'n':>6s} {'expR':>7s} {'win%':>6s} {'scratch%':>9s} {'sumR':>9s} {'vs_live':>9s} {'coins>live':>11s} {'quarters>live':>14s}")
    rep = {"start": START, "variants": {}, "quarters": by_q, "coins": by_coin}
    for name in names:
        x = np.array(rows[name])
        cb = sum(1 for c in by_coin if by_coin[c].get(name, 0) > by_coin[c].get("L_live_elif", 0) + 1e-9)
        qb = sum(1 for q in by_q if by_q[q][name] > by_q[q]["L_live_elif"] + 1e-9)
        rep["variants"][name] = {"n": int(len(x)), "exp_r": float(x.mean()), "win": float((x > 0).mean()),
                                 "scratch": float((np.abs(x) < 0.1).mean()), "sum_r": float(x.sum()),
                                 "coins_better_than_live": cb, "quarters_better_than_live": qb}
        print(f"{name:22s} {len(x):6d} {x.mean():+7.3f} {(x > 0).mean() * 100:6.1f} {(np.abs(x) < 0.1).mean() * 100:9.1f} "
              f"{x.sum():+9.1f} {x.sum() - np.sum(rows['L_live_elif']):+9.1f} {cb:>5d}/{len(by_coin):<5d} {qb:>7d}/{len(by_q):<5d}")
    print("\n== quarterly mean R ==")
    for q in sorted(by_q):
        print(q, " ".join(f"{n[:2]}={by_q[q][n] / max(nq[q][n], 1):+.3f}(n={nq[q][n]})" for n in names))
    (HERE / "report_bt_2y.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")


if __name__ == "__main__":
    if sys.argv[1] == "run":
        run_coin(sys.argv[2])
    else:
        summary()
