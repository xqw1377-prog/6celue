"""Offline 23-coin dual-engine audit. Does not touch live / strategy_chain production path.

Compares four entry families on the same golden exit (bt_v4):
  mr_only     — 4H edge touch (live-like Ω clip 1.0–12)
  wired       — strategy_chain as wired: keep MR in strong trend only if
                a breakout would also fire that bar; do NOT flip side
  true_dual   — range/transition → MR; strong trend → first breakout of episode
  breakout    — first-entry-per-episode trend breakout only

Windows are sliced by entry timestamp. Output: outputs/dual_engine_offline_23/
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.backtest import (  # noqa: E402
    calc_metrics,
    filter_signals_post_vpe,
    gen_edge_touch_signals,
    precompute,
    vpe_filter_signals,
)
from engine.coin_registry import COIN_MAP  # noqa: E402
from run_v5 import load_config, load_data  # noqa: E402

COINS = [
    "AAVE", "ADA", "AVAX", "BCH", "BNB", "DOGE", "ENA", "ETH", "FET",
    "HYPE", "LINK", "LTC", "NEAR", "OP", "ORDI", "RENDER", "SOL", "SUI",
    "TAO", "TIA", "WLD", "XMR", "XRP",
]
LIVE_OMEGA_LO = 1.0
LIVE_OMEGA_HI = 12.0
WINDOWS = {
    "d2": (datetime(2026, 8, 19, tzinfo=timezone.utc), datetime(2026, 8, 21, tzinfo=timezone.utc)),
    "d14": (datetime(2026, 8, 6, tzinfo=timezone.utc), datetime(2026, 8, 20, tzinfo=timezone.utc)),
    "d30": (datetime(2026, 7, 21, tzinfo=timezone.utc), datetime(2026, 8, 20, tzinfo=timezone.utc)),
    "d365": (datetime(2025, 8, 20, tzinfo=timezone.utc), datetime(2026, 8, 20, tzinfo=timezone.utc)),
    "full": (None, None),
}
OUT_DIR = ROOT / "outputs" / "dual_engine_offline_23"


def _ms(dt: datetime | None) -> int | None:
    if dt is None:
        return None
    return int(dt.timestamp() * 1000)


def _apply_cfg_env(cfg: dict) -> dict[str, str | None]:
    prev: dict[str, str | None] = {}
    for key, value in (cfg.get("vpe_profile") or {}).items():
        prev[key] = os.environ.get(key)
        os.environ[key] = str(value)
    for key, value in (cfg.get("offline_env") or {}).items():
        if key not in prev:
            prev[key] = os.environ.get(key)
        os.environ[key] = str(value)
    return prev


def _restore_env(prev: dict[str, str | None]) -> None:
    for key, old in prev.items():
        if old is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = old


def _regime_series(ema50, ema200, atr, strong=1.5, trans=0.8):
    n = len(ema50)
    ts = np.full(n, 0.0)
    ok = (atr > 0) & (ema200 > 0) & np.isfinite(ema50) & np.isfinite(ema200) & np.isfinite(atr)
    ts[ok] = np.abs(ema50[ok] - ema200[ok]) / atr[ok]
    direction = np.zeros(n, dtype=np.int8)
    direction[ema50 > ema200] = 1
    direction[ema50 < ema200] = -1
    regime = np.zeros(n, dtype=np.int8)
    strong_m = ok & (ts >= strong)
    trans_m = ok & (ts >= trans) & ~strong_m
    regime[strong_m & (direction > 0)] = 2
    regime[strong_m & (direction < 0)] = -2
    regime[trans_m] = 1
    return regime, ts


def _breakout_eligible(regime, adx, ts, close, ema50, vol_ratio, min_adx=15.0, min_ts=2.0, min_vol=1.0):
    adx_ok = (adx >= min_adx) | (ts >= min_ts)
    vol_ok = vol_ratio >= min_vol
    mom_up = close > ema50
    long_ok = (regime == 2) & adx_ok & vol_ok & mom_up
    short_ok = (regime == -2) & adx_ok & vol_ok & ~mom_up
    return long_ok, short_ok


def _first_of_episode(in_episode: np.ndarray, eligible: np.ndarray) -> np.ndarray:
    n = len(in_episode)
    out = np.zeros(n, dtype=np.bool_)
    i = 0
    while i < n:
        if not in_episode[i]:
            i += 1
            continue
        j = i
        picked = False
        while j < n and in_episode[j]:
            if (not picked) and eligible[j]:
                out[j] = True
                picked = True
            j += 1
        i = j
    return out


def _mask_signals(sig_r, sig_s, keep: np.ndarray):
    if len(sig_r) == 0:
        return sig_r, sig_s
    flags = keep[sig_r]
    return sig_r[flags], sig_s[flags]


def _merge_priority(mr_r, mr_s, br_r, br_s, prefer_breakout: np.ndarray):
    """One signal per bar: breakout wins on prefer bars, else MR."""
    by_bar: dict[int, tuple[int, int]] = {}
    for i, side in zip(mr_r.tolist(), mr_s.tolist()):
        if prefer_breakout[i]:
            continue
        by_bar[int(i)] = (int(side), 0)
    for i, side in zip(br_r.tolist(), br_s.tolist()):
        by_bar[int(i)] = (int(side), 1)
    if not by_bar:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
    rows = np.fromiter(sorted(by_bar), dtype=np.int64)
    sides = np.fromiter((by_bar[int(i)][0] for i in rows), dtype=np.int64)
    return rows, sides


def _slice_by_entry(prs, entry_ts, start_ms, end_ms):
    if len(prs) == 0:
        return prs
    m = np.ones(len(prs), dtype=np.bool_)
    if start_ms is not None:
        m &= entry_ts >= start_ms
    if end_ms is not None:
        m &= entry_ts < end_ms
    return prs[m]


def _years(ts: np.ndarray, start_ms, end_ms) -> float:
    if start_ms is None:
        start_ms = int(ts[0]) if len(ts) else 0
    if end_ms is None:
        end_ms = int(ts[-1]) + 1 if len(ts) else 1
    return max((end_ms - start_ms) / 1000.0 / 86400.0 / 365.25, 1e-6)


def _sim(H, L, C, O, sig_r, sig_s, ts, atr_sl, atr_period, trail, max_rr, cooldown, confirm, max_hold, cost):
    """Same skip/exit rules as engine.backtest.bt_v4, plus entry timestamps."""
    n = len(H)
    if len(sig_r) == 0 or n == 0:
        return np.zeros(0), np.zeros(0, dtype=np.int64)
    atr_sl = float(atr_sl)
    atr_period = int(atr_period)
    trail = float(trail)
    max_rr = float(max_rr)
    cooldown = int(cooldown)
    confirm = int(confirm)
    max_hold = int(max_hold)
    cost = float(cost)
    tr = np.empty(n)
    tr[0] = H[0] - L[0]
    for i in range(1, n):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    atr = np.full(n, np.nan)
    cs = np.cumsum(tr)
    for i in range(atr_period - 1, n):
        atr[i] = (cs[i] - (cs[i - atr_period] if i >= atr_period else 0.0)) / atr_period
    prs: list[float] = []
    entries: list[int] = []
    last_exit = -1
    for sb, side in zip(sig_r.tolist(), sig_s.tolist()):
        sb = int(sb)
        side = int(side)
        eb = sb + confirm
        if eb >= n or eb <= last_exit + cooldown:
            continue
        if np.isnan(atr[sb]):
            continue
        ep_raw = float(O[eb])
        sd = float(atr[sb]) * atr_sl
        if sd < 1e-12 or ep_raw < 1e-12:
            continue
        ep = ep_raw * (1.0 + cost) if side == 0 else ep_raw * (1.0 - cost)
        best_r = 0.0
        tsl = ep - sd if side == 0 else ep + sd
        pr = 0.0
        xb = min(eb + max_hold, n) - 1
        exited = False
        for k in range(eb, min(eb + max_hold, n)):
            if side == 0:
                if L[k] <= tsl:
                    pr = max(best_r - trail, 0.0) if best_r > 0 else -1.0
                    xb = k
                    exited = True
                    break
                cr = (H[k] - ep) / sd
            else:
                if H[k] >= tsl:
                    pr = max(best_r - trail, 0.0) if best_r > 0 else -1.0
                    xb = k
                    exited = True
                    break
                cr = (ep - L[k]) / sd
            if cr > best_r:
                best_r = cr
                if best_r >= trail:
                    if side == 0:
                        new_tsl = ep + (best_r - trail) * sd
                        if new_tsl > tsl:
                            tsl = new_tsl
                    else:
                        new_tsl = ep - (best_r - trail) * sd
                        if new_tsl < tsl:
                            tsl = new_tsl
            if best_r >= max_rr:
                pr = max_rr - trail
                xb = k
                exited = True
                break
        if not exited:
            pr = ((C[xb] - ep) / sd) if side == 0 else ((ep - C[xb]) / sd)
        pr -= ep * cost / sd
        last_exit = xb
        prs.append(float(pr))
        entries.append(int(ts[eb]))
    return np.asarray(prs, dtype=np.float64), np.asarray(entries, dtype=np.int64)


def _summarize(prs, years: float, risk_pct: float = 0.05) -> dict:
    m = calc_metrics(prs, years, risk_pct=risk_pct)
    if m is None:
        return {
            "n_trades": 0, "n_yr": 0.0, "total_R": 0.0, "avg_R": 0.0,
            "wr": 0.0, "pf": 0.0, "max_dd_R": 0.0, "max_cl": 0,
            "ann_pct": 0.0, "dd_pct": 0.0, "r_dd": 0.0,
        }
    return m


def _mr_signals(ind, cfg) -> tuple[np.ndarray, np.ndarray]:
    sig = cfg["signal"]
    coin_lo = float(sig["omega_range"][0])
    coin_hi = float(sig["omega_range"][1])
    omega_lo = max(coin_lo, LIVE_OMEGA_LO)
    omega_hi = min(coin_hi, LIVE_OMEGA_HI)
    edge_thr = float(sig["edge_threshold"])
    use_kf = bool(sig["kappa_direction_filter"])
    adx_threshold = float(sig.get("adx_threshold", 25.0))
    vol_max = float(sig["volume_ratio_max"])
    use_af = bool(sig.get("adx_filter", False))
    sig_r, sig_s = gen_edge_touch_signals(ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge_thr)
    sig_r, sig_s, _ = vpe_filter_signals(
        ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s,
    )
    sig_r, sig_s = filter_signals_post_vpe(
        sig_r, sig_s,
        ind["omega"], ind["is_event"], ind["vol_ratio"], ind["kappa_mom5"],
        ind["adx"], ind["pdi"], ind["mdi"],
        omega_lo, omega_hi, vol_max, use_kf, use_af, adx_threshold,
    )
    return sig_r, sig_s


def run_coin(coin: str) -> dict:
    t0 = time.time()
    cfg = load_config(coin)
    prev = _apply_cfg_env(cfg)
    try:
        df = load_data(coin)
        ind = precompute(df)
    finally:
        _restore_env(prev)

    ts = df["timestamp"].to_numpy().astype(np.int64)
    H, L, C, O = ind["h"], ind["lo"], ind["c"], ind["o"]
    regime, trend_strength = _regime_series(ind["ema50"], ind["ema200"], ind["atr"])
    long_ok, short_ok = _breakout_eligible(
        regime, ind["adx"], trend_strength, ind["c"], ind["ema50"], ind["vol_ratio"],
    )
    br_long = _first_of_episode(regime == 2, long_ok)
    br_short = _first_of_episode(regime == -2, short_ok)
    br_r = np.nonzero(br_long | br_short)[0].astype(np.int64)
    br_s = np.where(br_long[br_r], 0, 1).astype(np.int64)
    same_bar_breakout = long_ok | short_ok

    mr_r, mr_s = _mr_signals(ind, cfg)
    # wired: drop MR in strong trend unless same-bar breakout eligible
    strong = (regime == 2) | (regime == -2)
    wired_keep = ~(strong[mr_r] & ~same_bar_breakout[mr_r])
    wired_r, wired_s = mr_r[wired_keep], mr_s[wired_keep]

    true_r, true_s = _merge_priority(mr_r, mr_s, br_r, br_s, prefer_breakout=strong)

    # countertrend MR in strong (for leakage table)
    ct_keep = ((regime[mr_r] == 2) & (mr_s == 1)) | ((regime[mr_r] == -2) & (mr_s == 0))
    with_keep = ((regime[mr_r] == 2) & (mr_s == 0)) | ((regime[mr_r] == -2) & (mr_s == 1))

    ex = cfg.get("exit_rules") or cfg.get("exit") or {}
    args = dict(
        H=H, L=L, C=C, O=O, ts=ts,
        atr_sl=ex.get("atr_sl_multiplier", ex.get("atr_sl")),
        atr_period=ex.get("atr_period", 60),
        trail=ex.get("trailing_step"),
        max_rr=ex.get("max_rr"),
        cooldown=ex.get("cooldown_bars"),
        confirm=ex.get("confirm_bars", 1),
        max_hold=ex.get("max_hold_bars"),
        cost=cfg["cost_model"]["total_per_side"],
    )
    modes = {
        "mr_only": (mr_r, mr_s),
        "wired": (wired_r, wired_s),
        "true_dual": (true_r, true_s),
        "breakout": (br_r, br_s),
    }
    sim = {}
    for name, (rr, ss) in modes.items():
        prs, ets = _sim(sig_r=rr, sig_s=ss, **args)
        sim[name] = {"prs": prs, "ets": ets}

    ct_r, ct_s = mr_r[ct_keep], mr_s[ct_keep]
    al_r, al_s = mr_r[with_keep], mr_s[with_keep]
    ct_prs, ct_ets = _sim(sig_r=ct_r, sig_s=ct_s, **args)
    al_prs, al_ets = _sim(sig_r=al_r, sig_s=al_s, **args)

    out = {
        "coin": coin,
        "n_bars": int(len(ts)),
        "ts_start": int(ts[0]) if len(ts) else 0,
        "ts_end": int(ts[-1]) if len(ts) else 0,
        "mr_signals": int(len(mr_r)),
        "breakout_episodes": int(len(br_r)),
        "elapsed_s": round(time.time() - t0, 2),
        "windows": {},
    }
    for wname, (w0, w1) in WINDOWS.items():
        s_ms, e_ms = _ms(w0), _ms(w1)
        years = _years(ts, s_ms, e_ms)
        wrec = {"years": round(years, 4)}
        for name, pack in sim.items():
            sl = _slice_by_entry(pack["prs"], pack["ets"], s_ms, e_ms)
            wrec[name] = _summarize(sl, years)
        sl_ct = _slice_by_entry(ct_prs, ct_ets, s_ms, e_ms)
        sl_al = _slice_by_entry(al_prs, al_ets, s_ms, e_ms)
        wrec["mr_countertrend_strong"] = _summarize(sl_ct, years)
        wrec["mr_aligned_strong"] = _summarize(sl_al, years)
        out["windows"][wname] = wrec
    return out


def _portfolio(rows: list[dict], window: str) -> dict:
    modes = ["mr_only", "wired", "true_dual", "breakout", "mr_countertrend_strong", "mr_aligned_strong"]
    out = {}
    for mode in modes:
        prs_all = []
        years_w = []
        for row in rows:
            m = row["windows"][window][mode]
            years_w.append(float(row["windows"][window]["years"]))
            # reconstruct approximate prs from n/wr/total_R is lossy; keep aggregates
            prs_all.append(m)
        n = sum(int(x["n_trades"]) for x in prs_all)
        total_r = sum(float(x["total_R"]) for x in prs_all)
        years = float(np.mean(years_w)) if years_w else 1.0
        wins_est = sum(float(x["wr"]) * int(x["n_trades"]) for x in prs_all)
        wr = (wins_est / n) if n else 0.0
        # PF cannot be perfectly merged; report trade-weighted avg of finite pf
        pfs = [float(x["pf"]) for x in prs_all if int(x["n_trades"]) > 0 and float(x["pf"]) < 900]
        out[mode] = {
            "n_trades": n,
            "total_R": round(total_r, 2),
            "wr": round(wr, 4),
            "avg_R": round(total_r / n, 4) if n else 0.0,
            "pf_mean": round(float(np.mean(pfs)), 2) if pfs else 0.0,
            "ann_pct_sum": round(sum(float(x["ann_pct"]) for x in prs_all), 1),
            "years": round(years, 4),
        }
    return out


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    errors = []
    print(f"dual-engine offline 23  start={datetime.now().isoformat(timespec='seconds')}", flush=True)
    for i, coin in enumerate(COINS, 1):
        if coin not in COIN_MAP:
            errors.append(f"{coin}:missing_coin_map")
            print(f"[{i:02d}/23] {coin} SKIP missing map", flush=True)
            continue
        try:
            rec = run_coin(coin)
            rows.append(rec)
            d365 = rec["windows"]["d365"]
            print(
                f"[{i:02d}/23] {coin:7} {rec['elapsed_s']:5.1f}s  "
                f"MR {d365['mr_only']['n_trades']:4} wr={d365['mr_only']['wr']:.2f} R={d365['mr_only']['total_R']:+7.1f}  "
                f"DUAL {d365['true_dual']['n_trades']:4} wr={d365['true_dual']['wr']:.2f} R={d365['true_dual']['total_R']:+7.1f}  "
                f"BO {d365['breakout']['n_trades']:3} R={d365['breakout']['total_R']:+6.1f}",
                flush=True,
            )
        except Exception as exc:
            errors.append(f"{coin}:{type(exc).__name__}:{exc}")
            print(f"[{i:02d}/23] {coin} ERROR {type(exc).__name__}: {exc}", flush=True)

    report = {
        "meta": {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "coins": COINS,
            "n_ok": len(rows),
            "errors": errors,
            "live_omega_clip": [LIVE_OMEGA_LO, LIVE_OMEGA_HI],
            "exit": "bt_v4 golden exit (ATR SL + trail + maxRR + cost)",
            "note": (
                "true_dual uses first breakout per strong-trend episode; "
                "wired keeps MR side and only unblocks when same-bar breakout exists. "
                "Not a live rollout. Portfolio is equal-risk sum of per-coin R."
            ),
        },
        "portfolio": {w: _portfolio(rows, w) for w in WINDOWS},
        "by_coin": rows,
    }
    out_path = OUT_DIR / "latest.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    (OUT_DIR / f"run_{stamp}.json").write_text(out_path.read_text(encoding="utf-8"), encoding="utf-8")
    print("\nPORTFOLIO", flush=True)
    for w, rec in report["portfolio"].items():
        print(
            f"  {w:5} MR n={rec['mr_only']['n_trades']} wr={rec['mr_only']['wr']:.3f} R={rec['mr_only']['total_R']:+.1f} | "
            f"WIRED n={rec['wired']['n_trades']} wr={rec['wired']['wr']:.3f} R={rec['wired']['total_R']:+.1f} | "
            f"DUAL n={rec['true_dual']['n_trades']} wr={rec['true_dual']['wr']:.3f} R={rec['true_dual']['total_R']:+.1f} | "
            f"BO n={rec['breakout']['n_trades']} wr={rec['breakout']['wr']:.3f} R={rec['breakout']['total_R']:+.1f} | "
            f"CT n={rec['mr_countertrend_strong']['n_trades']} R={rec['mr_countertrend_strong']['total_R']:+.1f}",
            flush=True,
        )
    print(f"wrote {out_path}", flush=True)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
