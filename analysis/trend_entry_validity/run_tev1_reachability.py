"""TEV1 offline candidate-reachability diagnostic.

Read-only. Places no orders, grants no entry permission, tunes no threshold.

At every candidate trigger (existing RegimeRouter trend_allowed transition) it
records, per symbol and strictly as-of the decision bar: the visible native
setup, the post-decision executable reference price, the structural
invalidation and its distance, local extension, any as-of identifiable target
space (UNKNOWN when no structure exists), and the cost-adjusted reward/risk.

Post-hoc outcomes (MFE/MAE, invalidation-vs-target first touch) are computed in
a separate section and never feed the as-of fields.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

PREREG = ROOT / "tests" / "fixtures" / "trend_entry_validity" / "tev1_preregistration.json"
SPEC: dict[str, Any] = json.loads(PREREG.read_text(encoding="utf-8"))

for _k, _v in SPEC["frozen_env"].items():
    if _k != "note":
        os.environ[_k] = str(_v)
os.environ["V5_STRATEGY_PARITY_MODE"] = "1"
os.environ["V5_REGIME_ROUTER_SHADOW"] = "0"
os.environ["V5_DIAGNOSTICS_LOG_DISABLE"] = "1"

COST_PCT = float(SPEC["cost_model"]["round_trip_cost_pct"])
WARMUP = int(SPEC["replay_params"]["warmup_bars_3m"])
PERMIT_WINDOW = int(SPEC["replay_params"]["permit_window_bars_3m"])
LOOKBACK = int(SPEC["structure_params"]["lookback_bars_3m"])
SWING_W = int(SPEC["structure_params"]["swing_window_bars_3m"])
HORIZON = int(SPEC["post_hoc_section"]["horizon_bars_3m"])

UNIVERSE = [
    "AAVE", "ADA", "AVAX", "BCH", "BNB", "DOGE", "ENA", "ETH", "FET", "HYPE",
    "LINK", "LTC", "NEAR", "OP", "ORDI", "RENDER", "SOL", "SUI", "TAO", "TIA",
    "WLD", "XMR", "XRP",
]

BAR_MS = 180_000


# ---------------------------------------------------------------- bar loading
def _parquet_path(coin: str) -> Path | None:
    for name in (f"{coin.lower()}_futures_3m_4y.parquet", f"{coin.lower()}_futures_3m_2y.parquet"):
        p = ROOT / "data" / name
        if p.exists():
            return p
    return None


def load_parquet_bars(coin: str, start_ms: int, end_ms: int) -> list[dict]:
    """Warmup bars before start_ms plus the window itself."""
    import polars as pl

    p = _parquet_path(coin)
    if p is None:
        return []
    df = (
        pl.read_parquet(p)
        .select(["timestamp", "open", "high", "low", "close", "volume"])
        .sort("timestamp")
    )
    warm_from = int(start_ms) - WARMUP * BAR_MS
    df = df.filter((pl.col("timestamp") >= warm_from) & (pl.col("timestamp") <= int(end_ms)))
    return [
        {
            "timestamp": int(r[0]), "open": float(r[1]), "high": float(r[2]),
            "low": float(r[3]), "close": float(r[4]), "volume": float(r[5]),
        }
        for r in df.iter_rows()
    ]


def load_rest_bars(symbol: str, start_ms: int, end_ms: int) -> list[dict]:
    """Public REST pages for windows newer than the local parquet snapshot."""
    import urllib.parse
    import urllib.request

    from exchange.kline_parse import parse_usdm_rest_kline

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    cur = int(start_ms) - WARMUP * BAR_MS
    out: list[dict] = []
    seen: set[int] = set()
    while cur <= int(end_ms):
        q = urllib.parse.urlencode(
            {"symbol": symbol, "interval": "3m", "limit": 1500, "startTime": cur, "endTime": int(end_ms)}
        )
        url = f"https://fapi.binance.com/fapi/v1/klines?{q}"
        raw = None
        for attempt in range(4):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                with opener.open(req, timeout=30) as r:
                    raw = json.loads(r.read().decode("utf-8"))
                break
            except Exception:
                time.sleep(1.0 * (attempt + 1))
        if not raw:
            break
        page = 0
        for k in raw:
            parsed = parse_usdm_rest_kline(k) if isinstance(k, list) else None
            if not parsed:
                continue
            ts = int(parsed.get("timestamp", 0) or 0)
            if ts <= 0 or ts in seen:
                continue
            seen.add(ts)
            out.append(
                {
                    "timestamp": ts, "open": float(parsed["open"]), "high": float(parsed["high"]),
                    "low": float(parsed["low"]), "close": float(parsed["close"]),
                    "volume": float(parsed.get("volume", 0.0) or 0.0),
                }
            )
            page += 1
        if page == 0:
            break
        cur = out[-1]["timestamp"] + BAR_MS
        time.sleep(0.15)
    out.sort(key=lambda b: b["timestamp"])
    return out


# ------------------------------------------------------------ as-of structure
def _swing_highs(bars: list[dict], window: int) -> list[float]:
    out: list[float] = []
    n = len(bars)
    for i in range(window, n - window):
        h = bars[i]["high"]
        if h >= max(b["high"] for b in bars[i - window:i + window + 1]):
            out.append(h)
    return out


def _swing_lows(bars: list[dict], window: int) -> list[float]:
    out: list[float] = []
    n = len(bars)
    for i in range(window, n - window):
        low = bars[i]["low"]
        if low <= min(b["low"] for b in bars[i - window:i + window + 1]):
            out.append(low)
    return out


def as_of_target(past: list[dict], side: str, ref_px: float) -> tuple[Any, str]:
    """Nearest prior opposing structure ahead of price. UNKNOWN when none."""
    if ref_px <= 0 or len(past) < 3 * SWING_W:
        return None, "UNKNOWN_NO_HTF"
    seg = past[-LOOKBACK:]
    if side == "LONG":
        levels = [h for h in _swing_highs(seg, SWING_W) if h > ref_px]
        if not levels:
            return None, "UNKNOWN_NO_OVERHEAD_STRUCTURE"
        lvl = min(levels)
        return (lvl - ref_px) / ref_px, "PRIOR_OPPOSING_STRUCTURE"
    levels = [low for low in _swing_lows(seg, SWING_W) if low < ref_px]
    if not levels:
        return None, "UNKNOWN_NO_OVERHEAD_STRUCTURE"
    lvl = max(levels)
    return (ref_px - lvl) / ref_px, "PRIOR_OPPOSING_STRUCTURE"


def as_of_extension(past: list[dict], side: str, ref_px: float) -> Any:
    if ref_px <= 0 or not past:
        return None
    seg = past[-LOOKBACK:]
    if side == "LONG":
        base = min(b["low"] for b in seg)
        return (ref_px - base) / base if base > 0 else None
    base = max(b["high"] for b in seg)
    return (base - ref_px) / base if base > 0 else None


# ----------------------------------------------------------------- post-hoc
def post_hoc(fwd: list[dict], side: str, ref_px: float, inval: Any, target_pct: Any) -> dict[str, Any]:
    if not fwd or ref_px <= 0:
        return {"mfe_pct": None, "mae_pct": None, "first_touch": "UNEVALUABLE"}
    if side == "LONG":
        mfe = max((b["high"] - ref_px) / ref_px for b in fwd)
        mae = max((ref_px - b["low"]) / ref_px for b in fwd)
    else:
        mfe = max((ref_px - b["low"]) / ref_px for b in fwd)
        mae = max((b["high"] - ref_px) / ref_px for b in fwd)
    tgt_px = None
    if isinstance(target_pct, (int, float)):
        tgt_px = ref_px * (1 + float(target_pct)) if side == "LONG" else ref_px * (1 - float(target_pct))
    first = "NEITHER"
    for b in fwd:
        hit_inval = (
            isinstance(inval, (int, float))
            and ((side == "LONG" and b["low"] <= float(inval)) or (side == "SHORT" and b["high"] >= float(inval)))
        )
        hit_tgt = (
            tgt_px is not None
            and ((side == "LONG" and b["high"] >= tgt_px) or (side == "SHORT" and b["low"] <= tgt_px))
        )
        if hit_inval and hit_tgt:
            first = "INTRABAR_UNKNOWN"
            break
        if hit_inval:
            first = "INVALIDATION"
            break
        if hit_tgt:
            first = "TARGET"
            break
    if not isinstance(inval, (int, float)) and tgt_px is None:
        first = "UNEVALUABLE"
    return {"mfe_pct": round(mfe, 6), "mae_pct": round(mae, 6), "first_touch": first}


# ------------------------------------------------------------------- replay
@dataclass
class Pending:
    side: str
    candidate_ts_ms: int
    candidate_idx: int
    stage_at_candidate: str
    ext_atr4h: Any = None
    fired: bool = False
    rows: list = field(default_factory=list)


def replay_symbol(coin: str, bars: list[dict], btc_bias_at: dict[int, str], window_start_ms: int) -> list[dict]:
    from engine.regime_router import decision_from_trader
    from engine.trader import Bar, V4LiveTrader
    from engine.trend_continuation_engine import TrendContinuationEngine

    cfg = ROOT / "config" / "strategies" / f"{coin.lower()}02_golden.json"
    if not cfg.exists():
        return [{"symbol": f"{coin}USDT", "record": "SKIPPED_NO_CONFIG"}]
    trader = V4LiveTrader.from_config(str(cfg), coin=coin)
    fsm = TrendContinuationEngine()
    symbol = f"{coin}USDT"

    out: list[dict] = []
    prev_allowed = False
    pending: Pending | None = None

    for i, b in enumerate(bars):
        trader.on_bar(
            Bar(
                timestamp=str(b["timestamp"]), open=b["open"], high=b["high"],
                low=b["low"], close=b["close"], volume=b["volume"],
            )
        )
        bias = btc_bias_at.get(int(b["timestamp"]), "FLAT")
        dec = decision_from_trader(trader, symbol=symbol, price=float(b["close"]), btc_bias=bias)
        if dec is None:
            prev_allowed = False
            continue

        snap = None
        try:
            snap = trader._htf.snapshot()
        except Exception:
            snap = None

        st, sig = fsm.on_bar(
            regime=str(dec.regime),
            bar_idx=int(getattr(trader, "_bar_idx", i) or i),
            open_=float(b["open"]), high=float(b["high"]),
            low=float(b["low"]), close=float(b["close"]),
            ema50=float(getattr(trader, "_ema_50", 0.0) or 0.0),
            ema200=float(getattr(trader, "_ema_200", 0.0) or 0.0),
            atr=float(getattr(trader, "_cur_atr", 0.0) or 0.0),
            vol_ratio=float(getattr(trader, "_cur_vol_ratio", 1.0) or 1.0),
            htf_ema20=float(getattr(snap, "ema20_4h", 0.0) or 0.0) if snap is not None else 0.0,
            htf_ema50=float(getattr(snap, "ema50_4h", 0.0) or 0.0) if snap is not None else 0.0,
            htf_atr=float(getattr(snap, "atr_4h", 0.0) or 0.0) if snap is not None else 0.0,
            btc_bias=bias,
            symbol=symbol,
        )

        in_window = int(b["timestamp"]) >= int(window_start_ms)
        allowed = bool(dec.trend_allowed)

        if in_window and allowed and not prev_allowed:
            if pending is not None and not pending.fired:
                out.append(_no_setup_row(symbol, pending, bars))
            _side = "LONG" if dec.regime == "STRONG_UP" else "SHORT"
            pending = Pending(
                side=_side,
                candidate_ts_ms=int(b["timestamp"]),
                candidate_idx=i,
                stage_at_candidate=str(st.stage),
                ext_atr4h=_ext_atr(snap, _side, float(bars[i + 1]["open"]) if i + 1 < len(bars) else 0.0),
            )
        prev_allowed = allowed

        if pending is None or pending.fired:
            continue
        if i - pending.candidate_idx > PERMIT_WINDOW:
            out.append(_no_setup_row(symbol, pending, bars))
            pending = None
            continue
        if sig is None:
            continue

        # native CONTINUATION fired: measure strictly as-of this decision bar
        if i + 1 >= len(bars):
            out.append(
                {
                    "symbol": symbol, "side": pending.side, "record": "UNEVALUABLE_NO_NEXT_BAR",
                    "candidate_ts_ms": pending.candidate_ts_ms, "setup_state": "SETUP_READY",
                }
            )
            pending.fired = True
            continue

        exec_ref = float(bars[i + 1]["open"])
        past = bars[: i + 1]
        inval = float(sig.stop_loss) if sig.stop_loss else None
        inval_dist = abs(exec_ref - inval) / exec_ref if (inval and exec_ref > 0) else None
        tgt_pct, tgt_src = as_of_target(past, pending.side, exec_ref)
        rr = None
        if isinstance(tgt_pct, float) and inval_dist and inval_dist > 0:
            rr = (tgt_pct - COST_PCT) / inval_dist
        delay = i - pending.candidate_idx

        row = {
            "symbol": symbol,
            "side": pending.side,
            "record": "CANDIDATE_WITH_SETUP",
            "candidate_ts_ms": pending.candidate_ts_ms,
            "candidate_time": time.strftime("%m-%d %H:%M", time.localtime(pending.candidate_ts_ms / 1000)),
            "setup_state": "SETUP_READY" if delay == 0 else "SETUP_LATE",
            "setup_stage_at_candidate": pending.stage_at_candidate,
            "setup_delay_bars": delay,
            "setup_reason": str(sig.reason)[:80],
            "exec_ref_price": exec_ref,
            "invalidation_price": inval,
            "invalidation_dist_pct": round(inval_dist, 6) if inval_dist else None,
            "extension_from_extreme_pct": _r(as_of_extension(past, pending.side, exec_ref)),
            "extension_atr4h": _ext_atr(snap, pending.side, exec_ref),
            "extension_atr4h_at_candidate": pending.ext_atr4h,
            "target_space_pct": _r(tgt_pct),
            "target_source": tgt_src,
            "cost_pct": COST_PCT,
            "rr_after_cost": round(rr, 3) if rr is not None else None,
        }
        row["post_hoc"] = post_hoc(bars[i + 1: i + 1 + HORIZON], pending.side, exec_ref, inval, tgt_pct)
        out.append(row)
        pending.fired = True

    if pending is not None and not pending.fired:
        out.append(_no_setup_row(symbol, pending, bars))
    return out


def _r(v: Any) -> Any:
    return round(float(v), 6) if isinstance(v, (int, float)) else None


def _ext_atr(snap: Any, side: str, ref_px: float) -> Any:
    try:
        e20 = float(getattr(snap, "ema20_4h", 0.0) or 0.0)
        atr4 = float(getattr(snap, "atr_4h", 0.0) or 0.0)
    except Exception:
        return None
    if e20 <= 0 or atr4 <= 0 or ref_px <= 0:
        return None
    d = (ref_px - e20) / atr4
    return round(d if side == "LONG" else -d, 3)


def _no_setup_row(symbol: str, p: Pending, bars: list[dict]) -> dict:
    """Candidate that never produced a native entry inside the permit window."""
    idx = p.candidate_idx
    exec_ref = float(bars[idx + 1]["open"]) if idx + 1 < len(bars) else None
    past = bars[: idx + 1]
    tgt_pct, tgt_src = as_of_target(past, p.side, exec_ref or 0.0)
    row = {
        "symbol": symbol,
        "side": p.side,
        "record": "CANDIDATE_NO_SETUP",
        "candidate_ts_ms": p.candidate_ts_ms,
        "candidate_time": time.strftime("%m-%d %H:%M", time.localtime(p.candidate_ts_ms / 1000)),
        "setup_state": "NO_SETUP",
        "setup_stage_at_candidate": p.stage_at_candidate,
        "setup_delay_bars": None,
        "exec_ref_price": exec_ref,
        "invalidation_price": None,
        "invalidation_dist_pct": None,
        "extension_from_extreme_pct": _r(as_of_extension(past, p.side, exec_ref or 0.0)),
        "extension_atr4h": p.ext_atr4h,
        "extension_atr4h_at_candidate": p.ext_atr4h,
        "target_space_pct": _r(tgt_pct),
        "target_source": tgt_src,
        "cost_pct": COST_PCT,
        "rr_after_cost": None,
    }
    if exec_ref:
        row["post_hoc"] = post_hoc(bars[idx + 1: idx + 1 + HORIZON], p.side, exec_ref, None, tgt_pct)
    else:
        row["post_hoc"] = {"mfe_pct": None, "mae_pct": None, "first_touch": "UNEVALUABLE"}
    return row


def build_btc_bias(bars: list[dict]) -> dict[int, str]:
    import engine.live.btc_observer as bo

    out: dict[int, str] = {}
    for b in bars:
        bo.feed_kline(
            {
                "timestamp": b["timestamp"], "open": b["open"], "high": b["high"],
                "low": b["low"], "close": b["close"], "volume": b["volume"], "is_closed": True,
            }
        )
        out[int(b["timestamp"])] = str(bo.current_bias() or "FLAT")
    return out


# ------------------------------------------------------------------ reporting
def summarize(rows: list[dict]) -> dict[str, Any]:
    def agg(sel: list[dict]) -> dict[str, Any]:
        n = len(sel)
        with_setup = [r for r in sel if r.get("record") == "CANDIDATE_WITH_SETUP"]
        no_setup = [r for r in sel if r.get("record") == "CANDIDATE_NO_SETUP"]
        rr = [r["rr_after_cost"] for r in with_setup if isinstance(r.get("rr_after_cost"), (int, float))]
        unk = [r for r in with_setup if r.get("target_source", "").startswith("UNKNOWN")]
        dists = [r["invalidation_dist_pct"] for r in with_setup if isinstance(r.get("invalidation_dist_pct"), (int, float))]
        ext = [r["extension_from_extreme_pct"] for r in sel if isinstance(r.get("extension_from_extreme_pct"), (int, float))]
        ext4 = [r["extension_atr4h_at_candidate"] for r in sel if isinstance(r.get("extension_atr4h_at_candidate"), (int, float))]
        delays = [r["setup_delay_bars"] for r in with_setup if isinstance(r.get("setup_delay_bars"), int)]
        touch: dict[str, int] = {}
        for r in sel:
            t = str((r.get("post_hoc") or {}).get("first_touch") or "UNEVALUABLE")
            touch[t] = touch.get(t, 0) + 1
        return {
            "candidates": n,
            "with_setup": len(with_setup),
            "no_setup": len(no_setup),
            "no_setup_share": round(len(no_setup) / n, 3) if n else None,
            "target_unknown_among_setups": len(unk),
            "target_unknown_share": round(len(unk) / len(with_setup), 3) if with_setup else None,
            "rr_after_cost_n": len(rr),
            "rr_after_cost_median": round(sorted(rr)[len(rr) // 2], 3) if rr else None,
            "invalidation_dist_pct_median": round(sorted(dists)[len(dists) // 2], 5) if dists else None,
            "extension_from_extreme_pct_median": round(sorted(ext)[len(ext) // 2], 5) if ext else None,
            "extension_atr4h_at_candidate_median": round(sorted(ext4)[len(ext4) // 2], 2) if ext4 else None,
            "setup_delay_bars_median": sorted(delays)[len(delays) // 2] if delays else None,
            "post_hoc_first_touch": touch,
        }

    return {
        "all": agg(rows),
        "LONG": agg([r for r in rows if r.get("side") == "LONG"]),
        "SHORT": agg([r for r in rows if r.get("side") == "SHORT"]),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True, help="window start, e.g. 2026-09-18T00:00")
    ap.add_argument("--end", required=True)
    ap.add_argument("--label", required=True, help="process label, e.g. DEV_TODAY / TRUE_TREND / CHOP")
    ap.add_argument("--source", choices=["parquet", "rest"], default="parquet")
    ap.add_argument("--coins", default="")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    def _ms(s: str) -> int:
        return int(time.mktime(time.strptime(s, "%Y-%m-%dT%H:%M")) * 1000)

    start_ms, end_ms = _ms(args.start), _ms(args.end)
    coins = [c.strip().upper() for c in args.coins.split(",") if c.strip()] or list(UNIVERSE)

    loader = load_parquet_bars if args.source == "parquet" else (
        lambda c, s, e: load_rest_bars(f"{c}USDT", s, e)
    )

    btc_bars = loader("BTC", start_ms, end_ms)
    if not btc_bars:
        print(f"[TEV1] no BTC bars for window; source={args.source}")
        return
    print(f"[TEV1] label={args.label} btc_bars={len(btc_bars)} "
          f"span={time.strftime('%m-%d %H:%M', time.localtime(btc_bars[0]['timestamp']/1000))}"
          f"..{time.strftime('%m-%d %H:%M', time.localtime(btc_bars[-1]['timestamp']/1000))}")
    btc_bias_at = build_btc_bias(btc_bars)

    rows: list[dict] = []
    for coin in coins:
        bars = loader(coin, start_ms, end_ms)
        if len(bars) < WARMUP // 2:
            rows.append({"symbol": f"{coin}USDT", "record": "SKIPPED_INSUFFICIENT_BARS", "bars": len(bars)})
            print(f"  {coin}: insufficient bars ({len(bars)})")
            continue
        try:
            r = replay_symbol(coin, bars, btc_bias_at, start_ms)
        except Exception as e:
            rows.append({"symbol": f"{coin}USDT", "record": "SKIPPED_REPLAY_ERROR", "error": f"{type(e).__name__}: {e}"[:160]})
            print(f"  {coin}: replay error {type(e).__name__}: {e}")
            continue
        rows.extend(r)
        cands = [x for x in r if str(x.get("record", "")).startswith("CANDIDATE")]
        ready = [x for x in cands if x.get("record") == "CANDIDATE_WITH_SETUP"]
        print(f"  {coin}: candidates={len(cands)} with_setup={len(ready)}")

    result = {
        "program": "TEV1_CANDIDATE_REACHABILITY",
        "prereg_version": SPEC["version"],
        "authority": SPEC["authority"],
        "label": args.label,
        "window": {"start": args.start, "end": args.end, "source": args.source},
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "summary": summarize([r for r in rows if str(r.get("record", "")).startswith("CANDIDATE")]),
        "rows": rows,
    }
    out = Path(args.out) if args.out else (
        ROOT / "analysis" / "trend_entry_validity_tev1_20260918" / f"tev1_{args.label.lower()}.json"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[TEV1] wrote {out}")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
