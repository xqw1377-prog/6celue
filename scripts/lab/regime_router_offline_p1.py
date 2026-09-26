"""P1 offline: Adaptive Strategy Router vs MR-only (regime-sliced).

Does NOT touch live. Permission worlds (frozen docs/spes_v6_regime_router.md):
  RANGE        → MR only
  STRONG_UP    → Trend long only (first breakout per strong-up episode)
  STRONG_DOWN  → Trend short only (first breakdown per strong-down episode)
  TRANSITION   → neither

Evaluation is by regime slice + window — not total PnL alone.
BTC weight is offline-disabled (symbol-local score); live shadow still blends BTC.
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
# 0=RANGE, 1=TRANSITION, 2=STRONG_UP, -2=STRONG_DOWN
WINDOWS = {
    "d3": (datetime(2026, 8, 19, tzinfo=timezone.utc), datetime(2026, 8, 22, tzinfo=timezone.utc)),
    "d14": (datetime(2026, 8, 8, tzinfo=timezone.utc), datetime(2026, 8, 22, tzinfo=timezone.utc)),
    "d30": (datetime(2026, 7, 22, tzinfo=timezone.utc), datetime(2026, 8, 22, tzinfo=timezone.utc)),
    "d365": (datetime(2025, 8, 21, tzinfo=timezone.utc), datetime(2026, 8, 22, tzinfo=timezone.utc)),
}
OUT_DIR = ROOT / "outputs" / "regime_router_offline_p1"
REGIME_NAMES = {0: "RANGE", 1: "TRANSITION", 2: "STRONG_UP", -2: "STRONG_DOWN"}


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


def _years(ts: np.ndarray, start_ms, end_ms) -> float:
    if start_ms is None:
        start_ms = int(ts[0]) if len(ts) else 0
    if end_ms is None:
        end_ms = int(ts[-1]) + 1 if len(ts) else 1
    return max((end_ms - start_ms) / 1000.0 / 86400.0 / 365.25, 1e-6)


def _sim(H, L, C, O, sig_r, sig_s, ts, atr_sl, atr_period, trail, max_rr, cooldown, confirm, max_hold, cost):
    n = len(H)
    if len(sig_r) == 0 or n == 0:
        zf = np.zeros(0, dtype=np.float64)
        zi = np.zeros(0, dtype=np.int64)
        return zf, zi, zi, zi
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
    ebs: list[int] = []
    sides: list[int] = []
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
        ebs.append(int(eb))
        sides.append(int(side))
    return (
        np.asarray(prs, dtype=np.float64),
        np.asarray(entries, dtype=np.int64),
        np.asarray(ebs, dtype=np.int64),
        np.asarray(sides, dtype=np.int64),
    )


def _summarize(prs, years: float, risk_pct: float = 0.05) -> dict:
    m = calc_metrics(prs, years, risk_pct=risk_pct)
    if m is None:
        return {
            "n_trades": 0, "n_yr": 0.0, "total_R": 0.0, "avg_R": 0.0,
            "wr": 0.0, "pf": 0.0, "max_dd_R": 0.0, "max_cl": 0,
            "ann_pct": 0.0, "dd_pct": 0.0, "r_dd": 0.0,
        }
    return m


def _window_mask(ets: np.ndarray, start_ms, end_ms) -> np.ndarray:
    if len(ets) == 0:
        return np.zeros(0, dtype=np.bool_)
    m = np.ones(len(ets), dtype=np.bool_)
    if start_ms is not None:
        m &= ets >= start_ms
    if end_ms is not None:
        m &= ets < end_ms
    return m


def _slice_pack(prs, ets, ebs, sides, mask: np.ndarray):
    return prs[mask], ets[mask], ebs[mask], sides[mask]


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


def _router_signals(mr_r, mr_s, regime, br_long, br_short):
    """Permission worlds: RANGE→MR; STRONG→first breakout; TRANSITION→none."""
    keep_mr = regime[mr_r] == 0
    mr_ok_r, mr_ok_s = mr_r[keep_mr], mr_s[keep_mr]
    br_r = np.nonzero(br_long | br_short)[0].astype(np.int64)
    br_s = np.where(br_long[br_r], 0, 1).astype(np.int64)
    by_bar: dict[int, int] = {}
    for i, side in zip(mr_ok_r.tolist(), mr_ok_s.tolist()):
        by_bar[int(i)] = int(side)
    for i, side in zip(br_r.tolist(), br_s.tolist()):
        by_bar[int(i)] = int(side)  # trend owns strong bars; no MR there anyway
    if not by_bar:
        return np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64)
    rows = np.fromiter(sorted(by_bar), dtype=np.int64)
    sides = np.fromiter((by_bar[int(i)] for i in rows), dtype=np.int64)
    return rows, sides


def _regime_breakdown(prs, ets, ebs, sides, regime, years: float) -> dict:
    out = {}
    for code, name in REGIME_NAMES.items():
        if len(ebs) == 0:
            out[name] = _summarize(np.zeros(0), years)
            out[name]["n_long"] = 0
            out[name]["n_short"] = 0
            continue
        m = regime[ebs] == code
        p = prs[m]
        s = sides[m]
        rec = _summarize(p, years)
        rec["n_long"] = int(np.sum(s == 0)) if len(s) else 0
        rec["n_short"] = int(np.sum(s == 1)) if len(s) else 0
        out[name] = rec
    return out


def _killed_stats(mr_prs, mr_ets, mr_ebs, mr_sides, regime, start_ms, end_ms, years) -> dict:
    """MR trades that Router would deny (not RANGE at entry)."""
    m = _window_mask(mr_ets, start_ms, end_ms)
    if len(mr_ebs) == 0 or not np.any(m):
        empty = _summarize(np.zeros(0), years)
        return {
            "all_denied": empty,
            "short_in_STRONG_UP": empty,
            "long_in_STRONG_DOWN": empty,
            "any_in_TRANSITION": empty,
            "any_in_STRONG": empty,
        }
    ebs = mr_ebs[m]
    prs = mr_prs[m]
    sides = mr_sides[m]
    reg = regime[ebs]
    denied = reg != 0
    su_short = (reg == 2) & (sides == 1)
    sd_long = (reg == -2) & (sides == 0)
    trans = reg == 1
    strong = (reg == 2) | (reg == -2)
    return {
        "all_denied": _summarize(prs[denied], years),
        "short_in_STRONG_UP": _summarize(prs[su_short], years),
        "long_in_STRONG_DOWN": _summarize(prs[sd_long], years),
        "any_in_TRANSITION": _summarize(prs[trans], years),
        "any_in_STRONG": _summarize(prs[strong], years),
    }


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

    mr_r, mr_s = _mr_signals(ind, cfg)
    router_r, router_s = _router_signals(mr_r, mr_s, regime, br_long, br_short)
    br_r = np.nonzero(br_long | br_short)[0].astype(np.int64)
    br_s = np.where(br_long[br_r], 0, 1).astype(np.int64)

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
        "router": (router_r, router_s),
        "trend_only": (br_r, br_s),
    }
    sim = {}
    for name, (rr, ss) in modes.items():
        prs, ets, ebs, sides = _sim(sig_r=rr, sig_s=ss, **args)
        sim[name] = {"prs": prs, "ets": ets, "ebs": ebs, "sides": sides}

    # bar occupancy by regime (for Case A/B context)
    bar_share = {
        name: round(float(np.mean(regime == code)), 4) for code, name in REGIME_NAMES.items()
    }

    out = {
        "coin": coin,
        "n_bars": int(len(ts)),
        "bar_share": bar_share,
        "mr_signals": int(len(mr_r)),
        "router_signals": int(len(router_r)),
        "trend_signals": int(len(br_r)),
        "elapsed_s": round(time.time() - t0, 2),
        "windows": {},
    }
    for wname, (w0, w1) in WINDOWS.items():
        s_ms, e_ms = _ms(w0), _ms(w1)
        years = _years(ts, s_ms, e_ms)
        wrec: dict = {"years": round(years, 4), "modes": {}, "by_regime": {}, "mr_denied": {}}
        for name, pack in sim.items():
            mask = _window_mask(pack["ets"], s_ms, e_ms)
            p, e, b, s = _slice_pack(pack["prs"], pack["ets"], pack["ebs"], pack["sides"], mask)
            wrec["modes"][name] = _summarize(p, years)
            wrec["by_regime"][name] = _regime_breakdown(p, e, b, s, regime, years)
        mr = sim["mr_only"]
        wrec["mr_denied"] = _killed_stats(
            mr["prs"], mr["ets"], mr["ebs"], mr["sides"], regime, s_ms, e_ms, years,
        )
        # Router trend contribution vs MR in strong regimes
        tr = wrec["by_regime"]["router"]
        mr_reg = wrec["by_regime"]["mr_only"]
        wrec["case_A_trend"] = {
            "mr_STRONG_UP": mr_reg["STRONG_UP"],
            "mr_STRONG_DOWN": mr_reg["STRONG_DOWN"],
            "router_STRONG_UP": tr["STRONG_UP"],
            "router_STRONG_DOWN": tr["STRONG_DOWN"],
            "delta_R_strong": round(
                float(tr["STRONG_UP"]["total_R"]) + float(tr["STRONG_DOWN"]["total_R"])
                - float(mr_reg["STRONG_UP"]["total_R"]) - float(mr_reg["STRONG_DOWN"]["total_R"]),
                2,
            ),
        }
        wrec["case_B_range"] = {
            "mr_RANGE": mr_reg["RANGE"],
            "router_RANGE": tr["RANGE"],
            "delta_R_range": round(
                float(tr["RANGE"]["total_R"]) - float(mr_reg["RANGE"]["total_R"]), 2,
            ),
        }
        out["windows"][wname] = wrec
    return out


def _agg_mode(rows: list[dict], window: str, mode: str) -> dict:
    packs = [row["windows"][window]["modes"][mode] for row in rows]
    n = sum(int(x["n_trades"]) for x in packs)
    total_r = sum(float(x["total_R"]) for x in packs)
    wins_est = sum(float(x["wr"]) * int(x["n_trades"]) for x in packs)
    years = float(np.mean([float(row["windows"][window]["years"]) for row in rows])) if rows else 1.0
    return {
        "n_trades": n,
        "total_R": round(total_r, 2),
        "wr": round(wins_est / n, 4) if n else 0.0,
        "avg_R": round(total_r / n, 4) if n else 0.0,
        "years": round(years, 4),
    }


def _agg_denied(rows: list[dict], window: str, key: str) -> dict:
    packs = [row["windows"][window]["mr_denied"][key] for row in rows]
    n = sum(int(x["n_trades"]) for x in packs)
    total_r = sum(float(x["total_R"]) for x in packs)
    wins_est = sum(float(x["wr"]) * int(x["n_trades"]) for x in packs)
    return {
        "n_trades": n,
        "total_R": round(total_r, 2),
        "wr": round(wins_est / n, 4) if n else 0.0,
        "avg_R": round(total_r / n, 4) if n else 0.0,
    }


def _agg_case(rows: list[dict], window: str) -> dict:
    dA = [row["windows"][window]["case_A_trend"] for row in rows]
    dB = [row["windows"][window]["case_B_range"] for row in rows]

    def _sum_field(items, path: list[str]) -> dict:
        packs = []
        for it in items:
            cur = it
            for p in path:
                cur = cur[p]
            packs.append(cur)
        n = sum(int(x["n_trades"]) for x in packs)
        total_r = sum(float(x["total_R"]) for x in packs)
        wins_est = sum(float(x["wr"]) * int(x["n_trades"]) for x in packs)
        return {
            "n_trades": n,
            "total_R": round(total_r, 2),
            "wr": round(wins_est / n, 4) if n else 0.0,
        }

    return {
        "case_A": {
            "mr_STRONG_UP": _sum_field(dA, ["mr_STRONG_UP"]),
            "mr_STRONG_DOWN": _sum_field(dA, ["mr_STRONG_DOWN"]),
            "router_STRONG_UP": _sum_field(dA, ["router_STRONG_UP"]),
            "router_STRONG_DOWN": _sum_field(dA, ["router_STRONG_DOWN"]),
            "delta_R_strong": round(sum(float(x["delta_R_strong"]) for x in dA), 2),
        },
        "case_B": {
            "mr_RANGE": _sum_field(dB, ["mr_RANGE"]),
            "router_RANGE": _sum_field(dB, ["router_RANGE"]),
            "delta_R_range": round(sum(float(x["delta_R_range"]) for x in dB), 2),
        },
        "mr_denied": {
            "short_in_STRONG_UP": _agg_denied(rows, window, "short_in_STRONG_UP"),
            "long_in_STRONG_DOWN": _agg_denied(rows, window, "long_in_STRONG_DOWN"),
            "all_denied": _agg_denied(rows, window, "all_denied"),
            "any_in_TRANSITION": _agg_denied(rows, window, "any_in_TRANSITION"),
        },
        "modes": {
            "mr_only": _agg_mode(rows, window, "mr_only"),
            "router": _agg_mode(rows, window, "router"),
            "trend_only": _agg_mode(rows, window, "trend_only"),
        },
    }


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    errors = []
    print(f"regime-router P1 offline  start={datetime.now().isoformat(timespec='seconds')}", flush=True)
    for i, coin in enumerate(COINS, 1):
        if coin not in COIN_MAP:
            errors.append(f"{coin}:missing_coin_map")
            print(f"[{i:02d}/23] {coin} SKIP", flush=True)
            continue
        try:
            rec = run_coin(coin)
            rows.append(rec)
            d = rec["windows"]["d3"]
            print(
                f"[{i:02d}/23] {coin:7} {rec['elapsed_s']:5.1f}s  "
                f"MR {d['modes']['mr_only']['n_trades']:3} R={d['modes']['mr_only']['total_R']:+6.1f}  "
                f"RT {d['modes']['router']['n_trades']:3} R={d['modes']['router']['total_R']:+6.1f}  "
                f"denySU {d['mr_denied']['short_in_STRONG_UP']['n_trades']:2} "
                f"R={d['mr_denied']['short_in_STRONG_UP']['total_R']:+5.1f}  "
                f"dA={d['case_A_trend']['delta_R_strong']:+5.1f} dB={d['case_B_range']['delta_R_range']:+5.1f}",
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
            "router": (
                "RANGE→MR; STRONG_UP/DOWN→first breakout/breakdown episode; "
                "TRANSITION→none. Symbol-local regime (no BTC blend offline)."
            ),
            "note": (
                "P1 offline only. Not live R. Goal: Case A stop MR death + recover trend; "
                "Case B keep RANGE MR intact."
            ),
        },
        "portfolio": {w: _agg_case(rows, w) for w in WINDOWS},
        "by_coin": rows,
    }
    out_path = OUT_DIR / "latest.json"
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    (OUT_DIR / f"run_{stamp}.json").write_text(out_path.read_text(encoding="utf-8"), encoding="utf-8")

    print("\nPORTFOLIO (do not judge by total R alone)", flush=True)
    for w, rec in report["portfolio"].items():
        m = rec["modes"]
        d = rec["mr_denied"]
        a = rec["case_A"]
        b = rec["case_B"]
        print(
            f"  {w:4} MR n={m['mr_only']['n_trades']} R={m['mr_only']['total_R']:+.1f} | "
            f"ROUTER n={m['router']['n_trades']} R={m['router']['total_R']:+.1f} | "
            f"TREND n={m['trend_only']['n_trades']} R={m['trend_only']['total_R']:+.1f}",
            flush=True,
        )
        print(
            f"       deny short@UP n={d['short_in_STRONG_UP']['n_trades']} "
            f"R={d['short_in_STRONG_UP']['total_R']:+.1f} | "
            f"deny long@DN n={d['long_in_STRONG_DOWN']['n_trades']} "
            f"R={d['long_in_STRONG_DOWN']['total_R']:+.1f} | "
            f"CaseA ΔR={a['delta_R_strong']:+.1f} CaseB ΔR={b['delta_R_range']:+.1f}",
            flush=True,
        )
    print(f"wrote {out_path}", flush=True)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
