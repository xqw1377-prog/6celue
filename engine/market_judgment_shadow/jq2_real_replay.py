"""JQ2A real episode replay. JQ0 selects samples. J1 is overlay only.

Does not grant live authority. Does not retune L3. Does not regenerate MR
with a newer kernel. Historical timing is 3m bar-close, not 15s.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

import numpy as np

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER, coin_to_symbol, symbol_to_coin
from engine.market_judgment_shadow.jq2_l3_timing import (
    CounterMREvent,
    ProcessCase,
    classify_counter_mr,
    evaluate_jq2a,
    load_jq2_prereg,
)
from engine.market_judgment_shadow.snapshot import DecisionSnapshot
from engine.market_judgment_shadow.truth_contract import (
    FORWARD_DOWN,
    FORWARD_INCOMPLETE,
    FORWARD_MIXED,
    FORWARD_RANGE,
    FORWARD_UP,
    INTRABAR_NOT_VALIDATED,
    load_jq0_prereg,
)
from engine.orthogonal.directional_guard import (
    CORE_SYMBOLS,
    DirectionalGuardManager,
    GuardEvidence,
)
from engine.orthogonal.judgment_router import JudgmentRouter, RouterFacts, tick
from engine.three_early_shadow.p36_data import ASSUMED_DELAY_MS, BAR_3M_MS, intersection_span, load_symbol_3m

ROOT = Path(__file__).resolve().parents[2]
STRATEGIES = ROOT / "config" / "strategies"
BARS_4H = 80
BARS_8H = 160
MIN_RANGE_BARS = 40  # 2h of same JQ0 label = independent process
PERSIST_BARS = 10  # 30m hold before a label change starts a new episode
REPLAY_RESOLUTION = "3m"
ARRIVAL = "BAR_CLOSE_PLUS_1000MS"


def _i(v: Any, default: int = 0) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return default


def _f(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x or x in (float("inf"), float("-inf")):
        return default
    return x


def _hash(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def arrival_ms(close_time_ms: int) -> int:
    return int(close_time_ms) + int(ASSUMED_DELAY_MS)


def frame_to_bars(frame: Any) -> list[dict[str, Any]]:
    out = []
    for row in frame.itertuples(index=False):
        out.append({
            "open_time_ms": int(row.timestamp),
            "close_time_ms": int(row.close_time),
            "open": float(row.open),
            "high": float(row.high),
            "low": float(row.low),
            "close": float(row.close),
            "volume": float(row.volume),
        })
    return out


def label_2h_path_series(bars: list[dict[str, Any]], *, prereg: dict[str, Any] | None = None) -> list[str]:
    """JQ0 2h path labels at every 3m close. Future window only. Not J1."""
    cfg = prereg or load_jq0_prereg()
    spec = cfg["horizons"]["2h"]
    horizon_ms = int(spec["ms"])
    valid_atr = float(spec["valid_path_atr"])
    lookback = int(cfg.get("atr_lookback_bars") or 14)
    n = len(bars)
    if n == 0:
        return []
    close = np.array([_f(b["close"]) for b in bars], dtype=np.float64)
    high = np.array([_f(b["high"]) for b in bars], dtype=np.float64)
    low = np.array([_f(b["low"]) for b in bars], dtype=np.float64)
    tms = np.array([_i(b["close_time_ms"]) for b in bars], dtype=np.int64)
    tr = np.empty(n, dtype=np.float64)
    tr[0] = high[0] - low[0]
    for i in range(1, n):
        tr[i] = max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
    labels = [FORWARD_INCOMPLETE] * n
    future_need = horizon_ms - int(cfg.get("bar_ms") or BAR_3M_MS)
    for i in range(n):
        lo = max(0, i + 1 - lookback)
        window = tr[lo : i + 1]
        atr = float(np.mean(window)) if len(window) else 0.0
        if atr <= 1e-12 or close[i] <= 0:
            labels[i] = FORWARD_INCOMPLETE
            continue
        end_t = int(tms[i]) + horizon_ms
        j = i + 1
        t_up = t_down = None
        last_t = int(tms[i])
        while j < n and int(tms[j]) <= end_t:
            last_t = int(tms[j])
            if t_up is None and high[j] >= close[i] + valid_atr * atr:
                t_up = last_t
            if t_down is None and low[j] <= close[i] - valid_atr * atr:
                t_down = last_t
            if t_up is not None and t_down is not None:
                break
            j += 1
        complete = last_t >= end_t - int(cfg.get("bar_ms") or BAR_3M_MS)
        if t_up is not None and t_down is not None:
            labels[i] = FORWARD_MIXED
        elif t_up is not None:
            labels[i] = FORWARD_UP
        elif t_down is not None:
            labels[i] = FORWARD_DOWN
        elif not complete:
            labels[i] = FORWARD_INCOMPLETE
        else:
            labels[i] = FORWARD_RANGE
        _ = future_need
    return labels


@dataclass(frozen=True)
class Jq0Episode:
    episode_id: str
    truth_side: str
    jq0_origin: str
    start_ms: int
    end_ms: int
    start_idx: int
    end_idx: int
    jq0_2h: str
    split: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _side_of_label(label: str) -> str:
    if label == FORWARD_UP:
        return "UP"
    if label == FORWARD_DOWN:
        return "DOWN"
    if label == FORWARD_MIXED:
        return "MIXED"
    if label == FORWARD_RANGE:
        return "RANGE"
    return ""


def debounce_sides(sides: list[str], *, persist_bars: int = PERSIST_BARS) -> list[str]:
    """Hold the current process until a new JQ0 side persists. Not J1 persistence."""
    need = max(1, int(persist_bars))
    out: list[str] = []
    current = ""
    pending = ""
    held = 0
    for side in sides:
        if not current:
            current = side
            pending = side
            held = need
            out.append(current)
            continue
        if side == current:
            pending = side
            held = need
            out.append(current)
            continue
        if side == pending:
            held += 1
            if held >= need:
                current = pending
            out.append(current)
            continue
        pending = side
        held = 1
        out.append(current)
    return out


def build_jq0_episodes(
    bars: list[dict[str, Any]],
    labels: list[str] | None = None,
    *,
    prereg: dict[str, Any] | None = None,
    min_range_bars: int = MIN_RANGE_BARS,
    persist_bars: int = PERSIST_BARS,
) -> list[Jq0Episode]:
    """Independent RANGE→path episodes. J1 output is not an input."""
    cfg = prereg or load_jq0_prereg()
    labs = labels if labels is not None else label_2h_path_series(bars, prereg=cfg)
    if len(labs) != len(bars):
        raise ValueError("label/bar length mismatch")
    last = "RANGE"
    filled: list[str] = []
    for lab in labs:
        side = _side_of_label(lab)
        if side:
            last = side
            filled.append(side)
        else:
            filled.append(last)
    filled = debounce_sides(filled, persist_bars=persist_bars)
    if not filled:
        return []
    runs: list[tuple[str, int, int]] = []
    start = 0
    prev_side = filled[0]
    for i, side in enumerate(filled[1:], start=1):
        if side != prev_side:
            runs.append((prev_side, start, i - 1))
            start = i
            prev_side = side
    runs.append((prev_side, start, len(filled) - 1))

    embargo = int(cfg.get("embargo_ms") or 8 * 3600 * 1000)
    lock = set(cfg.get("regression_lock_only") or [])
    span_start = arrival_ms(int(bars[0]["close_time_ms"]))
    span_end = arrival_ms(int(bars[-1]["close_time_ms"]))
    cut = int(span_start + (span_end - span_start) * 0.70)

    out: list[Jq0Episode] = []
    prev_side = ""
    range_len = 0
    min_run = max(2, int(min_range_bars))
    for side, a, b in runs:
        run_bars = b - a + 1
        if side == "RANGE":
            range_len = run_bars
            origin = "RANGE_TO_RANGE"
        elif side == "MIXED":
            origin = "RANGE_TO_MIXED" if range_len >= min_run or prev_side in {"", "RANGE"} else f"{prev_side}_TO_MIXED"
            range_len = 0
        else:
            origin = f"RANGE_TO_{side}" if range_len >= min_run or prev_side in {"", "RANGE"} else f"{prev_side}_TO_{side}"
            range_len = 0
        if run_bars < min_run:
            prev_side = side
            continue
        start_ms = arrival_ms(int(bars[a]["close_time_ms"]))
        end_ms = arrival_ms(int(bars[b]["close_time_ms"]))
        eid = f"jq0_{origin}_{start_ms}"
        if eid in lock:
            split = "REGRESSION_LOCK"
        elif end_ms + embargo <= cut:
            split = "DEV_TRAIN"
        elif start_ms >= cut + embargo:
            split = "DEV_VALIDATION"
        else:
            split = "DEV_PURGED"
        jq0 = FORWARD_UP if side == "UP" else FORWARD_DOWN if side == "DOWN" else FORWARD_MIXED if side == "MIXED" else FORWARD_RANGE
        out.append(Jq0Episode(
            episode_id=eid, truth_side=side, jq0_origin=origin,
            start_ms=start_ms, end_ms=end_ms, start_idx=a, end_idx=b,
            jq0_2h=jq0, split=split,
        ))
        prev_side = side
    return out


def _vote(ret: float, band: float = 0.004) -> str:
    if ret > band:
        return "UP"
    if ret < -band:
        return "DOWN"
    return "NEUTRAL"


def _combine_vote(r4: float, r8: float, band: float = 0.004) -> tuple[str, float]:
    v4, v8 = _vote(r4, band), _vote(r8, band)
    if v4 == v8:
        return v4, r4
    if v4 == "NEUTRAL":
        return v8, r8
    if v8 == "NEUTRAL":
        return v4, r4
    return "NEUTRAL", (r4 + r8) / 2.0


def _trimmed_median(xs: list[float], trim: float = 0.10) -> float:
    if not xs:
        return 0.0
    ys = sorted(xs)
    if len(ys) >= 6:
        k = max(1, int(len(ys) * trim))
        if 2 * k < len(ys):
            ys = ys[k: len(ys) - k]
    return ys[len(ys) // 2]


def build_p0_j1_timeline(
    close_by_symbol: dict[str, np.ndarray],
    ts_ms: np.ndarray,
    *,
    band: float = 0.004,
) -> dict[str, np.ndarray]:
    """Tick frozen P0 then frozen J1 once per 3m close. Same-bar 15s repeats are not emitted."""
    n = len(ts_ms)
    symbols = [s for s in close_by_symbol if s != "BTCUSDT"]
    DirectionalGuardManager.reset()
    JudgmentRouter.reset()
    guard = DirectionalGuardManager.get()
    as_of = np.zeros(n, dtype=np.int64)
    p0_state = np.empty(n, dtype=object)
    j1_obs_lv = np.empty(n, dtype=object)
    j1_obs_sd = np.empty(n, dtype=object)
    j1_cmt_lv = np.empty(n, dtype=object)
    j1_cmt_sd = np.empty(n, dtype=object)
    j1_cmt_st = np.empty(n, dtype=object)
    flow_sd = np.empty(n, dtype=object)
    flow_st = np.empty(n, dtype=object)
    ratio = np.zeros(n, dtype=np.float64)
    btc_c = close_by_symbol.get("BTCUSDT")
    btc_role_a = np.empty(n, dtype=object)
    core_up_a = np.zeros(n, dtype=np.int16)
    core_dn_a = np.zeros(n, dtype=np.int16)
    n_valid_a = np.zeros(n, dtype=np.int16)
    n_up_a = np.zeros(n, dtype=np.int16)
    n_dn_a = np.zeros(n, dtype=np.int16)
    for i in range(n):
        as_of[i] = int(ts_ms[i]) + int(ASSUMED_DELAY_MS)
        if i < BARS_8H:
            ev = GuardEvidence(n_valid=0, fresh=False)
            snap = guard.note_window(ev)
            facts = RouterFacts(
                as_of_ms=int(as_of[i]), fresh=False, n_valid=0,
                quality_inputs={"replay_skip_jq1_embed": True},
            )
            j1 = tick(facts)
            p0_state[i] = snap.guard_state
            j1_obs_lv[i], j1_obs_sd[i] = j1.observed_level, j1.observed_side
            j1_cmt_lv[i], j1_cmt_sd[i], j1_cmt_st[i] = j1.committed_level, j1.committed_side, j1.committed_state
            flow_sd[i], flow_st[i], ratio[i] = "NONE", "STALE", 0.0
            btc_role_a[i] = "UNTICKED"
            continue
        votes: list[tuple[str, str, float]] = []
        for sym in symbols:
            series = close_by_symbol[sym]
            c0, c4, c8 = float(series[i]), float(series[i - BARS_4H]), float(series[i - BARS_8H])
            if c4 <= 0 or c8 <= 0 or c0 <= 0:
                continue
            vote, ret = _combine_vote(c0 / c4 - 1.0, c0 / c8 - 1.0, band)
            votes.append((sym, vote, ret))
        n_valid = len(votes)
        n_up = sum(1 for _, v, _ in votes if v == "UP")
        n_dn = sum(1 for _, v, _ in votes if v == "DOWN")
        n_neu = sum(1 for _, v, _ in votes if v == "NEUTRAL")
        mid = _trimmed_median([r for _, _, r in votes])
        core_up = core_dn = core_known = 0
        by_sym = {s: (v, r) for s, v, r in votes}
        for sym in CORE_SYMBOLS:
            row = by_sym.get(sym)
            if not row:
                continue
            v = row[0]
            if v == "UP":
                core_up += 1
                core_known += 1
            elif v == "DOWN":
                core_dn += 1
                core_known += 1
            elif v == "NEUTRAL":
                core_known += 1
        btc_trend = "NONE"
        if btc_c is not None:
            c0, c4, c8 = float(btc_c[i]), float(btc_c[i - BARS_4H]), float(btc_c[i - BARS_8H])
            if c4 > 0 and c8 > 0 and c0 > 0:
                btc_trend, _ = _combine_vote(c0 / c4 - 1.0, c0 / c8 - 1.0, band)
                if btc_trend == "NEUTRAL":
                    btc_trend = "NONE"
        ev = GuardEvidence(
            n_valid=n_valid, n_up=n_up, n_down=n_dn, n_neutral=n_neu,
            median_ret=mid, fresh=n_valid >= 16, btc_trend=btc_trend,
            core_up=core_up, core_down=core_dn, core_known=core_known,
        )
        snap = guard.note_window(ev)
        side = "DOWN" if n_dn >= n_up else "UP"
        share = (n_dn / n_valid) if n_dn >= n_up and n_valid else (n_up / n_valid if n_valid else 0.0)
        if n_valid < 16:
            side = "NONE"
        facts = RouterFacts(
            as_of_ms=int(as_of[i]),
            fresh=bool(ev.fresh),
            n_valid=n_valid,
            direction=side if side in {"UP", "DOWN"} else "NONE",
            direction_ratio=float(share),
            median_return=float(mid),
            guard_state=snap.guard_state,
            btc_role=str(snap.btc_role or ""),
            core_aligned=str(snap.btc_role or "") == "SUPPORT",
            quality_inputs={"replay_skip_jq1_embed": True, "btc_trend_proxy": "4H_8H_RETURN_VOTE"},
        )
        j1 = tick(facts)
        p0_state[i] = snap.guard_state
        j1_obs_lv[i], j1_obs_sd[i] = j1.observed_level, j1.observed_side
        j1_cmt_lv[i], j1_cmt_sd[i], j1_cmt_st[i] = j1.committed_level, j1.committed_side, j1.committed_state
        flow_sd[i] = side if side in {"UP", "DOWN"} else "NONE"
        flow_st[i] = "ALIGNED" if side in {"UP", "DOWN"} and share >= 0.70 else ("BIASED" if side in {"UP", "DOWN"} else "NONE")
        ratio[i] = float(share)
        btc_role_a[i] = str(snap.btc_role or "")
        core_up_a[i] = int(core_up)
        core_dn_a[i] = int(core_dn)
        n_valid_a[i] = int(n_valid)
        n_up_a[i] = int(n_up)
        n_dn_a[i] = int(n_dn)
    return {
        "as_of_ms": as_of,
        "p0_state": p0_state,
        "observed_level": j1_obs_lv,
        "observed_side": j1_obs_sd,
        "committed_level": j1_cmt_lv,
        "committed_side": j1_cmt_sd,
        "committed_state": j1_cmt_st,
        "flow_side": flow_sd,
        "flow_status": flow_st,
        "direction_ratio": ratio,
        "btc_role": btc_role_a,
        "core_up": core_up_a,
        "core_down": core_dn_a,
        "n_valid": n_valid_a,
        "n_up": n_up_a,
        "n_down": n_dn_a,
    }


def native_mr_path(
    *,
    side: int,
    sb: int,
    O: np.ndarray,
    H: np.ndarray,
    L: np.ndarray,
    C: np.ndarray,
    atr: np.ndarray,
    atr_sl: float,
    trail: float,
    max_rr: float,
    confirm: int,
    max_hold: int,
    cost: float,
) -> dict[str, Any] | None:
    n = len(C)
    eb = int(sb) + max(1, int(confirm))
    if eb >= n or np.isnan(atr[sb]):
        return None
    ep_raw = float(O[eb])
    sd = float(atr[sb]) * float(atr_sl)
    if sd < 1e-12 or ep_raw < 1e-12:
        return None
    ep = ep_raw * (1.0 + cost) if int(side) == 0 else ep_raw * (1.0 - cost)
    best_r = 0.0
    tsl = ep - sd if int(side) == 0 else ep + sd
    mae_px = 0.0
    mfe_px = 0.0
    hit_inv = False
    xb = min(eb + int(max_hold), n) - 1
    exited = False
    pr = 0.0
    for k in range(eb, min(eb + int(max_hold), n)):
        if int(side) == 0:
            mae_px = max(mae_px, ep - float(L[k]))
            mfe_px = max(mfe_px, float(H[k]) - ep)
            if L[k] <= tsl:
                pr = max(best_r - trail, 0.0) if best_r > 0 else -1.0
                xb = k
                hit_inv = best_r <= 0
                exited = True
                break
            cr = (H[k] - ep) / sd
        else:
            mae_px = max(mae_px, float(H[k]) - ep)
            mfe_px = max(mfe_px, ep - float(L[k]))
            if H[k] >= tsl:
                pr = max(best_r - trail, 0.0) if best_r > 0 else -1.0
                xb = k
                hit_inv = best_r <= 0
                exited = True
                break
            cr = (ep - L[k]) / sd
        if cr > best_r:
            best_r = cr
            if best_r >= trail:
                if int(side) == 0:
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
        pr = ((C[xb] - ep) / sd) if int(side) == 0 else ((ep - C[xb]) / sd)
        if xb >= n - 1:
            return None
    pnl_pct = (float(C[xb]) / ep - 1.0) if int(side) == 0 else (1.0 - float(C[xb]) / ep)
    return {
        "mae_pct": mae_px / ep if ep else 0.0,
        "mfe_pct": mfe_px / ep if ep else 0.0,
        "realized_pnl_pct": float(pnl_pct),
        "hit_invalidation_first": bool(hit_inv),
        "data_ok": True,
        "exit_bar": int(xb),
        "entry_bar": int(eb),
        "native_r": float(pr),
    }


def load_golden(coin: str) -> dict[str, Any]:
    path = STRATEGIES / f"{coin.lower()}02_golden.json"
    return json.loads(path.read_text(encoding="utf-8"))


def build_mr_universe(
    symbols: Iterable[str],
    start_ms: int,
    end_ms: int,
) -> list[dict[str, Any]]:
    """Frozen golden kernel, all eligible signals. Not fills. No new omega clip. No VPE."""
    from engine.backtest import gen_signals, precompute

    out: list[dict[str, Any]] = []
    for symbol in symbols:
        coin = symbol_to_coin(symbol)
        cfg_path = STRATEGIES / f"{coin.lower()}02_golden.json"
        if not cfg_path.exists():
            continue
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        sig = cfg.get("signal") or {}
        ex = cfg.get("exit_rules") or {}
        frame = load_symbol_3m(symbol, start_ms, end_ms)
        if frame.empty or len(frame) < 500:
            continue
        import polars as pl
        pdf = pl.from_pandas(frame.rename(columns={"timestamp": "timestamp"}))
        if "open" not in pdf.columns:
            continue
        ind = precompute(pdf)
        ts = frame["timestamp"].to_numpy().astype(np.int64)
        close_t = frame["close_time"].to_numpy().astype(np.int64)
        omega_lo = float(sig["omega_range"][0])
        omega_hi = float(sig["omega_range"][1])
        rows, sides = gen_signals(
            ind["omega"], ind["is_event"], ind["vol_ratio"], ind["h_max_4h"], ind["l_min_4h"],
            ind["kappa_mom5"], ind["c"], ind["adx"], ind["pdi"], ind["mdi"],
            omega_lo, omega_hi, float(sig["volume_ratio_max"]), float(sig["edge_threshold"]),
            bool(sig["kappa_direction_filter"]), bool(sig.get("adx_filter", False)),
            float(sig.get("adx_threshold", 25.0)),
        )
        policy = {
            "mr_policy_version": _hash({"coin": coin, "signal": sig}),
            "omega_threshold_version": _hash({"omega_range": sig.get("omega_range")}),
            "native_invalidation": "ATR_SL",
            "native_exit_policy": _hash(ex),
        }
        cost = float((cfg.get("cost_model") or {}).get("total_per_side") or 0.0006)
        atr_period = int(ex.get("atr_period") or 60)
        H, Larr, C, O = ind["h"], ind["lo"], ind["c"], ind["o"]
        tr = np.empty(len(C))
        tr[0] = H[0] - Larr[0]
        for i in range(1, len(C)):
            tr[i] = max(H[i] - Larr[i], abs(H[i] - C[i - 1]), abs(Larr[i] - C[i - 1]))
        atr = np.full(len(C), np.nan)
        cs = np.cumsum(tr)
        for i in range(atr_period - 1, len(C)):
            atr[i] = (cs[i] - (cs[i - atr_period] if i >= atr_period else 0.0)) / atr_period
        for sb, side in zip(rows.tolist(), sides.tolist()):
            path = native_mr_path(
                side=int(side), sb=int(sb), O=O, H=H, L=Larr, C=C, atr=atr,
                atr_sl=float(ex.get("atr_sl_multiplier") or 12),
                trail=float(ex.get("trailing_step") or 0.18),
                max_rr=float(ex.get("max_rr") or 2.0),
                confirm=int(ex.get("confirm_bars") or 1),
                max_hold=int(ex.get("max_hold_bars") or 2880),
                cost=cost,
            )
            data_ok = path is not None
            rec = {
                "symbol": symbol,
                "coin": coin,
                "signal_time": int(close_t[int(sb)]) + int(ASSUMED_DELAY_MS),
                "market_data_as_of": int(close_t[int(sb)]),
                "bar_open_time": int(ts[int(sb)]),
                "side": "LONG" if int(side) == 0 else "SHORT",
                "data_ok": data_ok,
                **policy,
            }
            if path:
                rec.update(path)
            else:
                rec.update({"mae_pct": None, "mfe_pct": None, "realized_pnl_pct": None, "hit_invalidation_first": None})
            rec["classification"] = classify_counter_mr(rec)
            rec["fill_status"] = "THEORETICAL_ELIGIBLE"
            rec["vpe_applied"] = False
            rec["live_omega_clip"] = False
            rec["capacity_filter"] = False
            rec["p0_not_used_for_universe"] = True
            out.append(rec)
        print(f"JQ2A mr {symbol} signals={len(rows)}", flush=True)
    return out


def _slice_timeline(timeline: dict[str, np.ndarray], start_ms: int, end_ms: int) -> list[DecisionSnapshot]:
    as_of = timeline["as_of_ms"]
    lo = int(np.searchsorted(as_of, start_ms, side="left"))
    hi = int(np.searchsorted(as_of, end_ms, side="right"))
    snaps: list[DecisionSnapshot] = []
    for i in range(lo, hi):
        snaps.append(DecisionSnapshot(
            as_of_ms=int(as_of[i]),
            observed_side=str(timeline["observed_side"][i]),
            observed_level=str(timeline["observed_level"][i]),
            committed_side=str(timeline["committed_side"][i]),
            committed_level=str(timeline["committed_level"][i]),
            committed_state=str(timeline["committed_state"][i]),
            extra={
                "flow_side": str(timeline["flow_side"][i]),
                "flow_status": str(timeline["flow_status"][i]),
                "p0_guard_state": str(timeline["p0_state"][i]),
                "replay_resolution": REPLAY_RESOLUTION,
                "arrival_assumption": ARRIVAL,
                "intrabar_timing": INTRABAR_NOT_VALIDATED,
            },
        ))
    return snaps


def _p0_on_ms(timeline: dict[str, np.ndarray], start_ms: int, end_ms: int, side: str) -> int | None:
    want = "DIRECTIONAL_UP" if side == "UP" else "DIRECTIONAL_DOWN" if side == "DOWN" else ""
    if not want:
        return None
    as_of = timeline["as_of_ms"]
    lo = int(np.searchsorted(as_of, start_ms, side="left"))
    hi = int(np.searchsorted(as_of, end_ms, side="right"))
    for i in range(lo, hi):
        if str(timeline["p0_state"][i]) == want:
            return int(as_of[i])
    return None


def cases_from_frozen(
    episodes: list[Jq0Episode],
    timeline: dict[str, np.ndarray],
    signals: list[dict[str, Any]],
    *,
    include_splits: Iterable[str] | None = None,
) -> list[ProcessCase]:
    import bisect

    allow = set(include_splits) if include_splits else None
    ordered = sorted(signals, key=lambda s: int(s.get("signal_time") or 0))
    times = [int(s.get("signal_time") or 0) for s in ordered]
    cases: list[ProcessCase] = []
    for ep in episodes:
        if allow is not None and ep.split not in allow:
            continue
        if ep.split == "REGRESSION_LOCK":
            continue
        snaps = _slice_timeline(timeline, ep.start_ms, ep.end_ms)
        want = "SHORT" if ep.truth_side == "UP" else "LONG" if ep.truth_side == "DOWN" else ""
        mr: list[CounterMREvent] = []
        if ep.truth_side in {"UP", "DOWN"} and times:
            lo = bisect.bisect_left(times, ep.start_ms)
            hi = bisect.bisect_right(times, ep.end_ms)
            for sig in ordered[lo:hi]:
                if want and str(sig.get("side") or "") != want:
                    continue
                mr.append(CounterMREvent(
                    as_of_ms=int(sig.get("signal_time") or 0),
                    side=str(sig.get("side") or ""),
                    mae_pct=sig.get("mae_pct"),
                    mfe_pct=sig.get("mfe_pct"),
                    realized_pnl_pct=sig.get("realized_pnl_pct"),
                    hit_invalidation_first=sig.get("hit_invalidation_first"),
                    data_ok=bool(sig.get("data_ok", True)),
                    classification=str(sig.get("classification") or ""),
                ))
        cases.append(ProcessCase(
            market_episode_id=ep.episode_id,
            scenario=ep.jq0_origin,
            split=ep.split,
            snapshots=snaps,
            counter_mr=mr,
            p0_guard_on_ms=_p0_on_ms(timeline, ep.start_ms, ep.end_ms, ep.truth_side),
            jq0_2h=ep.jq0_2h,
            expected_side=ep.truth_side,
            episode_start_ms=ep.start_ms,
            episode_end_ms=ep.end_ms,
            jq0_origin=ep.jq0_origin,
        ))
    return cases


def freeze_manifest(
    episodes: list[Jq0Episode],
    signals: list[dict[str, Any]],
    *,
    span_start_ms: int,
    span_end_ms: int,
) -> dict[str, Any]:
    jq0 = load_jq0_prereg()
    jq2 = load_jq2_prereg()
    return {
        "jq2_step": "JQ2A_REAL_REPLAY",
        "replay_resolution": REPLAY_RESOLUTION,
        "arrival_assumption": ARRIVAL,
        "timing_validity": INTRABAR_NOT_VALIDATED,
        "episode_selection": "JQ0_MARKET_FACTS_ONLY",
        "j1_used_for_sample_selection": False,
        "span_start_ms": int(span_start_ms),
        "span_end_ms": int(span_end_ms),
        "jq0_prereg_version": jq0.get("version"),
        "jq2_prereg_version": jq2.get("version"),
        "n_episodes": len(episodes),
        "n_mr_signals": len(signals),
        "mr_universe": "FROZEN_KERNEL_ALL_ELIGIBLE_NOT_FILLS_ONLY",
        "live_omega_clip": False,
        "vpe_applied": False,
        "episodes": [e.to_dict() for e in episodes],
        "grants_entry_permission": False,
        "live_authority": "P0_ONLY",
        "jq3": "HOLD",
    }


def run_real_replay(*, symbols: list[str] | None = None, start_ms: int | None = None, end_ms: int | None = None) -> dict[str, Any]:
    import logging

    logging.getLogger("engine.orthogonal.directional_guard").setLevel(logging.ERROR)
    logging.getLogger("engine.orthogonal.judgment_router").setLevel(logging.ERROR)
    pool = list(symbols or DEFAULT_SYMBOLS_ORDER)
    span0, span1 = intersection_span(pool)
    start_ms = int(start_ms or span0)
    end_ms = int(end_ms or span1)
    print(f"JQ2A span {start_ms}..{end_ms} symbols={len(pool)}", flush=True)
    btc_frame = load_symbol_3m("BTCUSDT", start_ms, end_ms)
    btc_bars = frame_to_bars(btc_frame)
    print(f"JQ2A btc_bars={len(btc_bars)} labeling 2h path", flush=True)
    labels = label_2h_path_series(btc_bars)
    episodes = build_jq0_episodes(btc_bars, labels)
    print(
        "JQ2A jq0_episodes="
        f"{len(episodes)} UP={sum(1 for e in episodes if e.truth_side=='UP')} "
        f"DOWN={sum(1 for e in episodes if e.truth_side=='DOWN')} "
        f"RANGE={sum(1 for e in episodes if e.truth_side=='RANGE')} "
        f"MIXED={sum(1 for e in episodes if e.truth_side=='MIXED')}",
        flush=True,
    )
    ts_ms = np.array([int(b["close_time_ms"]) for b in btc_bars], dtype=np.int64)
    close_by: dict[str, np.ndarray] = {}
    btc_index = {int(r.timestamp): i for i, r in enumerate(btc_frame.itertuples(index=False))}
    n = len(ts_ms)
    btc_open_ts = btc_frame["timestamp"].to_numpy().astype(np.int64)
    for sym in pool:
        fr = load_symbol_3m(sym, start_ms, end_ms)
        series = np.full(n, np.nan)
        if fr.empty:
            close_by[sym] = series
            continue
        m = {int(r.timestamp): float(r.close) for r in fr.itertuples(index=False)}
        for i, ot in enumerate(btc_open_ts.tolist()):
            if ot in m:
                series[i] = m[ot]
        close_by[sym] = series
        print(f"JQ2A loaded closes {sym}", flush=True)
    _ = btc_index
    print("JQ2A ticking P0+J1 at 3m", flush=True)
    timeline = build_p0_j1_timeline(close_by, ts_ms)
    mr_syms = [s for s in pool if s != "BTCUSDT"]
    print(f"JQ2A building frozen MR universe n={len(mr_syms)}", flush=True)
    signals = build_mr_universe(mr_syms, start_ms, end_ms)
    print(f"JQ2A mr_signals={len(signals)} scoring", flush=True)
    cases = cases_from_frozen(episodes, timeline, signals)
    scored = evaluate_jq2a(cases, enforce_coverage=True)
    scored["replay"] = {
        "replay_resolution": REPLAY_RESOLUTION,
        "arrival_assumption": ARRIVAL,
        "timing_validity": INTRABAR_NOT_VALIDATED,
        "episode_selection": "JQ0_MARKET_FACTS_ONLY",
        "j1_used_for_sample_selection": False,
        "n_episodes": len(episodes),
        "n_cases": len(cases),
        "n_mr_signals": len(signals),
        "span_start_ms": start_ms,
        "span_end_ms": end_ms,
        "btc_trend_proxy": "4H_8H_RETURN_VOTE_NOT_FULL_COINTREND",
        "shock_replay": "NOT_RECONSTRUCTED",
        "same_3m_bar_15s_repeats": False,
        "cannot_claim_sub_bar_lead": True,
    }
    scored["manifest"] = freeze_manifest(episodes, signals, span_start_ms=start_ms, span_end_ms=end_ms)
    scored["live_authority"] = "P0_ONLY"
    scored["jq2a_real_replay"] = "COMPLETE"
    return scored
