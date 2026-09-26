#!/usr/bin/env python3
"""
V5 六币种回测运行器
==================

V5 多维精调优化: 出场4D + 信号5D + confirm_bars/max_hold 微调。
目标: 年化+20%, 胜率+3%, 同时保持风控约束。

读取 config/strategies/*.json 配置, 加载 data/*.parquet 数据,
运行回测引擎, 输出各币种指标。

用法:
    python run_v5.py                    # 运行全部 6 币种
    python run_v5.py --coin BTC         # 只跑 BTC
    python run_v5.py --coin BTC ETH     # 跑 BTC + ETH
    python run_v5.py --json             # JSON 格式输出
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import sys
import time
import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean

import numpy as np
import polars as pl

from engine.backtest import bt_v4, bt_v4_trader_parity, bt_v4_trader_parity_trace, bt_triple_engine, gen_signals, gen_edge_touch_signals, filter_signals_post_vpe, precompute, calc_metrics, vpe_filter_signals
from engine.coin_registry import COIN_MAP
from engine.dynamic_universe import build_daily_top_n_universe, filter_signals_by_daily_universe
from fetch_coin_data import sync_backtest_data

ROOT = Path(__file__).resolve().parent

# COIN_MAP: see engine/coin_registry.py (single source of truth)

def load_config(coin: str) -> dict:
    cfg_file = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    if not cfg_file.exists():
        raise FileNotFoundError(f"配置文件不存在: {cfg_file}")
    with open(cfg_file, "r", encoding="utf-8") as f:
        return json.load(f)


def load_data(coin: str) -> pl.DataFrame:
    replay_feed = str(os.environ.get("REPLAY_FEED_PATH") or "").strip()
    df: pl.DataFrame | None = None
    if replay_feed:
        df = _load_data_from_replay_feed(coin, replay_feed)
    if df is None:
        data_file = ROOT / "data" / COIN_MAP[coin][1]
        if not data_file.exists():
            alt = str(COIN_MAP[coin][1]).replace("_4y.parquet", "_2y.parquet")
            alt_file = ROOT / "data" / alt
            if alt != COIN_MAP[coin][1] and alt_file.exists():
                data_file = alt_file
            else:
                raise FileNotFoundError(f"数据文件不存在: {data_file}")
        df = pl.read_parquet(data_file)

    start_ms = _parse_ts_ms_env("BACKTEST_START_TS_MS", "BACKTEST_START_DATE", is_end=False)
    end_excl_ms = _parse_ts_ms_env("BACKTEST_END_TS_MS", "BACKTEST_END_DATE", is_end=True)
    if start_ms is not None:
        warmup_bars = 480
        try:
            extra = int(float(os.environ.get("V5_HTF_WARMUP_BARS", "0") or 0))
        except (TypeError, ValueError):
            extra = 0
        if extra > 0:
            warmup_bars = max(warmup_bars, extra)
        warmup_ms = int(warmup_bars) * 180000
        df = df.filter(pl.col("timestamp") >= int(start_ms) - warmup_ms)
    if end_excl_ms is not None:
        df = df.filter(pl.col("timestamp") < int(end_excl_ms))
    return df


def _parse_ts_ms_env(ms_key: str, date_key: str, *, is_end: bool) -> int | None:
    ms_raw = os.environ.get(ms_key)
    if ms_raw is not None and str(ms_raw).strip() != "":
        try:
            ms_val = int(float(str(ms_raw).strip()))
        except ValueError:
            ms_val = None
        if ms_val is not None:
            return ms_val

    date_raw = os.environ.get(date_key)
    if date_raw is None or str(date_raw).strip() == "":
        return None

    s = str(date_raw).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"

    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        d = datetime.fromisoformat(s).replace(tzinfo=timezone.utc)
        if is_end:
            d = d + timedelta(days=1)
        return int(d.timestamp() * 1000)

    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    if is_end:
        return int(dt.timestamp() * 1000)
    return int(dt.timestamp() * 1000)


def _resolve_replay_feed_file(coin: str, replay_feed_path: str) -> Path:
    base = Path(replay_feed_path)
    if base.is_file():
        return base
    symbol = _coin_to_symbol(coin)
    cands = [
        base / f"{symbol}.jsonl",
        base / f"{symbol.lower()}.jsonl",
        base / f"{coin}.jsonl",
        base / f"{coin.lower()}.jsonl",
        base / "bars" / f"{symbol}.jsonl",
        base / "bars" / f"{symbol.lower()}.jsonl",
        base / "bars" / f"{coin}.jsonl",
        base / "bars" / f"{coin.lower()}.jsonl",
    ]
    for p in cands:
        if p.exists() and p.is_file():
            return p
    raise FileNotFoundError(f"Replay feed 文件不存在: {replay_feed_path} (coin={coin})")


def _load_data_from_replay_feed(coin: str, replay_feed_path: str) -> pl.DataFrame | None:
    feed_file = _resolve_replay_feed_file(coin, replay_feed_path)
    symbol = _coin_to_symbol(coin)
    rows: list[dict] = []
    with open(feed_file, "r", encoding="utf-8") as f:
        for ln in f:
            s = ln.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue
            evt = str(obj.get("event_type") or obj.get("event") or "bar").lower().strip()
            if evt not in {"bar", "kline", "candlestick"}:
                continue
            sym = str(obj.get("symbol") or obj.get("s") or "").upper().strip()
            if sym and sym != symbol:
                continue
            ts = obj.get("timestamp")
            if ts is None:
                ts = obj.get("ts")
            if ts is None:
                ts = obj.get("t")
            if ts is None:
                ts = obj.get("kline_start_ms")
            if ts is None:
                raw = obj.get("raw_payload") if isinstance(obj.get("raw_payload"), dict) else {}
                ts = raw.get("timestamp") if isinstance(raw, dict) else None
            if ts is None:
                continue
            try:
                ts_i = int(float(ts))
                o = float(obj.get("open"))
                h = float(obj.get("high"))
                l = float(obj.get("low"))
                c = float(obj.get("close"))
                v = float(obj.get("volume"))
            except (TypeError, ValueError):
                continue
            rows.append(
                {
                    "timestamp": ts_i,
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "volume": v,
                }
            )
    if not rows:
        return None
    df = pl.DataFrame(rows).sort("timestamp").unique(subset=["timestamp"], keep="last")
    try:
        sig = hashlib.sha256(str(feed_file).encode("utf-8")).hexdigest()[:12]
        print(f"[REPLAY_FEED] {coin} <- {feed_file.as_posix()} (rows={len(df)} sig={sig})")
    except Exception:
        pass
    return df


def _coin_to_symbol(coin: str) -> str:
    return f"{str(coin).upper()}USDT"


def _serialize_universe_diag_by_date(universe_diag_by_date: dict[str, list] | None) -> dict[str, list[dict]]:
    if not universe_diag_by_date:
        return {}
    out: dict[str, list[dict]] = {}
    for dt, items in universe_diag_by_date.items():
        out[dt] = [
            {
                "date": str(getattr(item, "date", dt)),
                "rank": int(getattr(item, "rank", 0) or 0),
                "coin": str(getattr(item, "coin", "") or ""),
                "score": float(getattr(item, "score", 0.0) or 0.0),
                "edge_score": float(getattr(item, "edge_score", 0.0) or 0.0),
                "turnover_score": float(getattr(item, "turnover_score", 0.0) or 0.0),
                "atr_score": float(getattr(item, "atr_score", 0.0) or 0.0),
                "omega_score": float(getattr(item, "omega_score", 0.0) or 0.0),
                "selected": bool(getattr(item, "selected", False)),
            }
            for item in items
        ]
    return out


def _export_universe_diag(universe_diag_by_date: dict[str, list] | None, export_path: Path) -> None:
    payload = _serialize_universe_diag_by_date(universe_diag_by_date)
    export_path.parent.mkdir(parents=True, exist_ok=True)
    with open(export_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def _parity_trace_dir() -> Path | None:
    raw = str(os.environ.get("V5_PARITY_TRACE_DIR", "") or "").strip()
    if not raw:
        return None
    return Path(raw)


def _write_parity_trace(coin: str, cfg_path: Path, trades: list[dict[str, object]]) -> Path | None:
    trace_dir = _parity_trace_dir()
    if trace_dir is None:
        return None
    trace_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "coin": str(coin or "").upper(),
        "config_path": str(cfg_path),
        "trade_count": int(len(trades)),
        "trades": trades,
    }
    out_path = trace_dir / f"{str(coin or '').lower()}_parity_trace.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out_path


def _aggregate_results(results: dict[str, dict]) -> dict[str, float]:
    if not results:
        return {
            "coins": 0,
            "n_trades": 0,
            "avg_wr_pct": 0.0,
            "avg_pf": 0.0,
            "avg_dd_pct": 0.0,
            "avg_ann_pct": 0.0,
            "avg_max_cl": 0.0,
            "avg_avg_r": 0.0,
        }
    metrics = list(results.values())
    return {
        "coins": len(metrics),
        "n_trades": int(sum(int(m.get("n_trades", 0) or 0) for m in metrics)),
        "avg_wr_pct": float(mean(float(m.get("wr", 0.0) or 0.0) * 100.0 for m in metrics)),
        "avg_pf": float(mean(float(m.get("pf", 0.0) or 0.0) for m in metrics)),
        "avg_dd_pct": float(mean(float(m.get("dd_pct", 0.0) or 0.0) for m in metrics)),
        "avg_ann_pct": float(mean(float(m.get("ann_pct", 0.0) or 0.0) for m in metrics)),
        "avg_max_cl": float(mean(float(m.get("max_cl", 0.0) or 0.0) for m in metrics)),
        "avg_avg_r": float(mean(float(m.get("avg_R", 0.0) or 0.0) for m in metrics)),
    }


def _run_batch(
    coins: list[str],
    *,
    json_mode: bool,
    dynamic_universe_top_n: int,
) -> tuple[dict[str, dict], dict[str, list] | None]:
    universe_selected_by_date: dict[str, set[str]] | None = None
    universe_diag_by_date: dict[str, list] | None = None
    if int(dynamic_universe_top_n or 0) > 0:
        coin_inputs: dict[str, dict] = {}
        for coin in coins:
            try:
                df = load_data(coin)
                ind = precompute(df)
                coin_inputs[coin] = {
                    "timestamps_ms": df["timestamp"].to_numpy().astype(np.int64),
                    "close": ind["c"],
                    "h_max_4h": ind["h_max_4h"],
                    "l_min_4h": ind["l_min_4h"],
                    "vol_ratio": ind["vol_ratio"],
                    "omega": ind["omega"],
                    "atr": ind["atr"],
                }
            except FileNotFoundError:
                continue
        if coin_inputs:
            universe_selected_by_date, universe_diag_by_date = build_daily_top_n_universe(
                coin_inputs,
                int(dynamic_universe_top_n),
            )
            print(
                f"[Universe] Dynamic Universe v1 enabled: Top-{int(dynamic_universe_top_n)} | "
                f"dates={len(universe_selected_by_date)} | coins={len(coin_inputs)}"
            )

    results: dict[str, dict] = {}
    for coin in coins:
        try:
            m = run_coin(
                coin,
                verbose=not json_mode,
                universe_selected_by_date=universe_selected_by_date,
                universe_diag_by_date=universe_diag_by_date,
            )
            if m:
                results[coin] = m
        except FileNotFoundError as e:
            print(f"\n[SKIP] {coin}: {e}", file=sys.stderr)
    return results, universe_diag_by_date


def ensure_backtest_data_fresh(coins: list[str], *, years: int = 2, min_fresh_hours: float = 18.0) -> None:
    symbols = [_coin_to_symbol(c) for c in coins]
    print(f"[DATA] Checking freshness for {len(symbols)} symbols (threshold={min_fresh_hours:.1f}h)")
    asyncio.run(
        sync_backtest_data(
            symbols,
            interval="3m",
            years=years,
            force_full=False,
            min_fresh_hours=min_fresh_hours,
        )
    )


def run_coin(
    coin: str,
    verbose: bool = True,
    universe_selected_by_date: dict[str, set[str]] | None = None,
    universe_diag_by_date: dict[str, list] | None = None,
    cfg: dict | None = None,
    precomputed: tuple[pl.DataFrame, dict] | None = None,
    triple_engine: bool | None = None,
) -> dict | None:
    """运行单个币种的 V5 回测, 返回指标 dict。

    cfg: 若传入则使用该完整配置（会做 deepcopy），否则从磁盘加载。
    precomputed: 若传入 (df, ind) 则跳过 load_data/precompute，用于逐币参数搜索加速。
    """
    t0 = time.time()

    cfg_provided = cfg is not None
    cfg = copy.deepcopy(cfg) if cfg_provided else load_config(coin)
    cfg_path = ROOT / "config" / "strategies" / COIN_MAP[coin][0]
    if cfg_provided:
        try:
            tmp_dir = ROOT / "outputs" / "tmp_run_coin_cfg"
            tmp_dir.mkdir(parents=True, exist_ok=True)
            sig = hashlib.sha256(json.dumps(cfg, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:12]
            cfg_path = tmp_dir / f"{coin.lower()}_{sig}.json"
            cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
    sig = cfg["signal"]
    ex = cfg.get("exit_rules") or cfg.get("exit") or {}
    risk_cfg = cfg.get("risk") or {}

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

    # 信号层参数
    omega_low = sig["omega_range"][0]
    omega_high = sig["omega_range"][1]
    edge_thr = sig["edge_threshold"]
    use_kf = sig["kappa_direction_filter"]
    adx_threshold = sig.get("adx_threshold", 25.0)
    vol_max = sig["volume_ratio_max"]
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

    # 出场层参数 (兼容两种 schema)
    atr_sl = ex.get("atr_sl_multiplier", ex.get("atr_sl"))
    atr_period = ex.get("atr_period", 60)
    trail = ex.get("trailing_step")
    max_rr = ex.get("max_rr")
    cooldown = ex.get("cooldown_bars")
    confirm = ex.get("confirm_bars", 1)
    max_hold = ex.get("max_hold_bars")
    risk_pct = ex.get("risk_pct", risk_cfg.get("risk_pct", 0.05))

    missing = [
        name
        for name, val in {
            "atr_sl": atr_sl,
            "trailing_step": trail,
            "max_rr": max_rr,
            "cooldown_bars": cooldown,
            "max_hold_bars": max_hold,
        }.items()
        if val is None
    ]
    if missing:
        raise KeyError(f"配置缺少字段: {missing} (coin={coin}, file={COIN_MAP[coin][0]})")

    # 成本
    cost_per_side = cfg["cost_model"]["total_per_side"]

    try:
        # 加载数据 + 预计算指标
        if precomputed is not None:
            df, ind = precomputed
            n_bars = len(df)
            years = n_bars / (365.25 * 24 * 20)  # 3M bars -> years
        else:
            df = load_data(coin)
            n_bars = len(df)
            years = n_bars / (365.25 * 24 * 20)  # 3M bars -> years

            ind = precompute(df)

        # 生成信号（use_kf 已在第386行读取，此处不再重复赋值以防误导）
        use_af = sig.get("adx_filter", False)
        sig_r, sig_s = gen_edge_touch_signals(
            ind["h_max_4h"], ind["l_min_4h"], ind["c"], edge_thr,
        )
        sig_r, sig_s, vpe_diag = vpe_filter_signals(ind["o"], ind["h"], ind["lo"], ind["c"], ind["v"], ind["regime_state"], sig_r, sig_s)
        sig_r, sig_s = filter_signals_post_vpe(
            sig_r, sig_s,
            ind["omega"], ind["is_event"], ind["vol_ratio"], ind["kappa_mom5"], ind["adx"], ind["pdi"], ind["mdi"],
            post_omega_low, post_omega_high, post_vol_max, use_kf, use_af, adx_threshold,
        )
        universe_diag = {"enabled": 0, "input_signals": int(len(sig_r)), "kept_signals": int(len(sig_r)), "universe_filtered": 0}
        if universe_selected_by_date is not None:
            sig_r, sig_s, universe_diag = filter_signals_by_daily_universe(
                sig_r,
                sig_s,
                df["timestamp"].to_numpy().astype(np.int64),
                coin,
                universe_selected_by_date,
            )
            universe_diag["enabled"] = 1

        use_triple = triple_engine
        if use_triple is None:
            use_triple = str(os.environ.get("V5_BT_TRIPLE_ENGINE", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}

        if use_triple:
            if precomputed is None:
                df = load_data(coin)
                n_bars = len(df)
                years = n_bars / (365.25 * 24 * 20)
            else:
                df, ind = precomputed
                n_bars = len(df)
                years = n_bars / (365.25 * 24 * 20)
            prs, trade_trace = bt_triple_engine(df, str(cfg_path), coin=coin)
            m = calc_metrics(prs, years, risk_pct)
            elapsed = time.time() - t0
            if verbose and m:
                print(f"\n{'='*50} {coin} triple-engine {'='*50}")
                print(f"  K线: {n_bars:,} | 年数: {years:.2f} | trades: {len(prs)} | 耗时: {elapsed:.1f}s")
                print(f"  交易/年: {m['n_yr']:>7.1f} | avg_R: {m['avg_R']:.4f} | WR: {m['wr']*100:.1f}%")
            if m:
                m["years"] = float(years)
                m["engine"] = "triple"
                srcs = {}
                for tr in trade_trace:
                    k = str(tr.get("engine_source") or "?")
                    srcs[k] = srcs.get(k, 0) + 1
                m["engine_source_counts"] = srcs
            return m

        # 运行回测
        trace_path: Path | None = None
        eval_from_raw = str(os.environ.get("_BACKTEST_EVAL_FROM_MS") or "").strip()
        eval_until_raw = str(os.environ.get("_BACKTEST_EVAL_UNTIL_EXCL_MS") or "").strip()
        use_eval_slice = bool(eval_from_raw or eval_until_raw)

        if use_eval_slice or _parity_trace_dir() is not None:
            prs_arr, trade_trace = bt_v4_trader_parity_trace(
                df,
                str(cfg_path),
                sig_r,
                sig_s,
                coin=coin,
            )
            prs = prs_arr
            if _parity_trace_dir() is not None:
                trace_path = _write_parity_trace(coin, cfg_path, trade_trace)
            if use_eval_slice:
                efv = int(float(eval_from_raw)) if eval_from_raw else -(10**18)
                euv = int(float(eval_until_raw)) if eval_until_raw else (10**18)
                filt_trades = [t for t in trade_trace if efv <= int(t.get("entry_ts", 0) or 0) < euv]
                prs = np.asarray([float(t.get("pnl_r", 0.0) or 0.0) for t in filt_trades], dtype=np.float64)
                ts_arr = df["timestamp"].to_numpy().astype(np.int64)
                lo = efv if eval_from_raw else int(ts_arr.min())
                hi = euv if eval_until_raw else int(ts_arr.max()) + 1
                eval_bars = int(np.sum((ts_arr >= lo) & (ts_arr < hi)))
                years = max(eval_bars, 1) / (365.25 * 24 * 20)
        else:
            prs = bt_v4_trader_parity(
                df,
                str(cfg_path),
                sig_r,
                sig_s,
                coin=coin,
            )

        # 计算指标
        m = calc_metrics(prs, years, risk_pct)
        elapsed = time.time() - t0
    finally:
        for key, old_value in prev_env.items():
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old_value

    if verbose and m:
        probe = vpe_diag.get("probe", {})

        def _fmt_probe(section: str) -> str:
            sec = probe.get(section, {})
            vq = sec.get("v", {})
            kq = sec.get("k", {})
            eq = sec.get("e", {})
            return (
                f"{section}: "
                f"V[p75={vq.get('p75', 0.0):.2f}, p90={vq.get('p90', 0.0):.2f}, p95={vq.get('p95', 0.0):.2f}] "
                f"K[p75={kq.get('p75', 0.0):.2f}, p90={kq.get('p90', 0.0):.2f}, p95={kq.get('p95', 0.0):.2f}] "
                f"E[p75={eq.get('p75', 0.0):.2f}, p90={eq.get('p90', 0.0):.2f}, p95={eq.get('p95', 0.0):.2f}]"
            )

        print(f"\n{'='*50} {coin} {'='*50}")
        print(f"  K线: {n_bars:,} | 年数: {years:.2f} | 信号: {len(sig_r):,} | 耗时: {elapsed:.1f}s")
        print(f"  配置: ATR={atr_sl} Trail={trail} Omega=[{omega_low},{omega_high}) edge={edge_thr} confirm={confirm} max_hold={max_hold}")
        if int(universe_diag.get("enabled", 0) or 0) == 1:
            print(
                "  Universe诊断: "
                f"input={universe_diag.get('input_signals', 0)} kept={universe_diag.get('kept_signals', 0)} "
                f"filtered={universe_diag.get('universe_filtered', 0)}"
            )
            if universe_diag_by_date:
                sample_dates = sorted(universe_diag_by_date.keys())[:3]
                for dt in sample_dates:
                    ranked = universe_diag_by_date.get(dt, [])
                    top_items = [item.coin for item in ranked if getattr(item, 'selected', False)][:5]
                    print(f"  Universe样本 {dt}: top={','.join(top_items)}")
        print(
            "  VPE诊断: "
            f"input={vpe_diag.get('input_signals', 0)} kept={vpe_diag.get('kept_signals', 0)} | "
            f"wall={vpe_diag.get('wall_hit_keep', 0)} trend_block={vpe_diag.get('trend_push_block', 0)} "
            f"rearm={vpe_diag.get('exhaustion_rearm_keep', 0)} vacuum={vpe_diag.get('vacuum_wait_block', 0)} "
            f"fallback={vpe_diag.get('fallback_keep', 0)}"
        )
        if int(vpe_diag.get("recheck_arm", 0) or 0) > 0 or int(vpe_diag.get("recheck_block", 0) or 0) > 0:
            print(
                "  VPE二次审查: "
                f"arm={vpe_diag.get('recheck_arm', 0)} "
                f"keep={vpe_diag.get('recheck_keep', 0)} "
                f"block={vpe_diag.get('recheck_block', 0)}"
            )
        if int(vpe_diag.get("dyn_enabled", 0) or 0) == 1:
            print(
                "  VPE动态阈值: "
                f"trend_pctl={vpe_diag.get('dyn_trend_pctl')} "
                f"k_trend_min={vpe_diag.get('dyn_k_trend_min')} "
                f"e_trend_min={vpe_diag.get('dyn_e_trend_min')}"
            )
        if int(vpe_diag.get("dyn_rev_enabled", 0) or 0) == 1:
            print(
                "  VPE动态反转阈值: "
                f"rev_v_pctl={vpe_diag.get('dyn_rev_v_pctl')} "
                f"v_rev_min={vpe_diag.get('dyn_v_rev_min')} "
                f"rev_vmax_pctl={vpe_diag.get('dyn_rev_vmax_pctl')} "
                f"v_rev_max={vpe_diag.get('dyn_v_rev_max')}"
            )
        if int(vpe_diag.get("fallback_keep_enabled", 1) or 1) == 0:
            print(
                "  VPE回退丢弃: "
                f"drop={vpe_diag.get('fallback_drop', 0)} "
                f"short_drop={vpe_diag.get('short_fallback_drop', 0)} "
                f"long_drop={vpe_diag.get('long_fallback_drop', 0)}"
            )
        print(
            "  VPE分侧: "
            f"short[wall={vpe_diag.get('short_wall_hit_keep', 0)} block={vpe_diag.get('short_trend_push_block', 0)} "
            f"rearm={vpe_diag.get('short_exhaustion_rearm_keep', 0)} vacuum={vpe_diag.get('short_vacuum_wait_block', 0)} "
            f"fallback={vpe_diag.get('short_fallback_keep', 0)}] | "
            f"long[wall={vpe_diag.get('long_wall_hit_keep', 0)} block={vpe_diag.get('long_trend_push_block', 0)} "
            f"rearm={vpe_diag.get('long_exhaustion_rearm_keep', 0)} vacuum={vpe_diag.get('long_vacuum_wait_block', 0)} "
            f"fallback={vpe_diag.get('long_fallback_keep', 0)}]"
        )
        print(
            "  Regime诊断: "
            f"range={vpe_diag.get('regime_range', 0)} trend={vpe_diag.get('regime_trend', 0)} "
            f"exhaust={vpe_diag.get('regime_exhaustion', 0)} early_keep={vpe_diag.get('early_keep_not_ready', 0)}"
        )
        print(f"  Probe总览: {_fmt_probe('all')}")
        print(f"  Probe分侧: {_fmt_probe('short')}")
        print(f"             {_fmt_probe('long')}")
        print(f"  Probe状态: {_fmt_probe('range')}")
        print(f"             {_fmt_probe('trend')}")
        print(f"             {_fmt_probe('exhaust')}")
        print(f"  ─────────────────────────────────────────────────")
        print(f"  交易/年: {m['n_yr']:>7.1f} | 总笔数: {m['n_trades']}")
        print(f"  年化%:   {m['ann_pct']:>7.1f}% | DD%: {m['dd_pct']:.1f}% | R/DD: {m['r_dd']:.1f}")
        print(f"  WR%:     {m['wr']*100:>7.1f}% | MaxCL: {m['max_cl']} | PF: {m['pf']:.2f}")
        print(f"  avg_R:   {m['avg_R']:>7.4f} | total_R: {m['total_R']:.2f}")

    if m:
        m["years"] = float(years)
        m["vpe_diag"] = vpe_diag
        m["universe_diag"] = universe_diag
        if 'trace_path' in locals() and trace_path is not None:
            m["parity_trace_path"] = str(trace_path)

    return m


def jit_warmup():
    """Numba JIT 编译预热"""
    d = np.array([100.0, 101.0, 99.0, 100.5, 102.0])
    db = np.zeros(5, dtype=np.bool_)
    di = np.array([0], dtype=np.int64)
    _ = bt_v4(d, d, d, d, di, di, 1.0, 2, 0.5, 8.0, 5, 0, 480, 0.0006)
    _ = gen_signals(d, db, d, d, d, d, d, d, d, d, 1.0, 5.0, 0.5, 0.001, True, False, 25.0)


def main():

    parser = argparse.ArgumentParser(description="V5 六币种回测运行器")
    parser.add_argument(
        "--coin", nargs="+", choices=list(COIN_MAP.keys()),
        help="指定币种 (默认全部)",
    )
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式结果")
    parser.add_argument("--skip-sync", action="store_true", help="Skip auto-sync of parquet data before backtest")
    parser.add_argument("--min-fresh-hours", type=float, default=18.0, help="Auto-sync when latest bar is older than this threshold")
    parser.add_argument("--dynamic-universe-top-n", type=int, default=0, help="Enable Dynamic Universe v1 offline filter with daily Top-N selection (0=disabled)")
    parser.add_argument("--export-universe-diag", type=str, default="", help="Export daily universe ranking diagnostics to a JSON file")
    parser.add_argument("--topn-scan", type=str, default="", help="Run comma-separated Dynamic Universe scan values, e.g. 8,10,12,14")
    parser.add_argument("--replay-feed", type=str, default="", help="Replay feed path (jsonl file or directory)")
    parser.add_argument("--triple-engine", action="store_true", help="Run router + MR + TREND continuation backtest")
    args = parser.parse_args()

    coins = [c.upper() for c in args.coin] if args.coin else list(COIN_MAP.keys())
    if args.triple_engine or str(os.environ.get("V5_BT_TRIPLE_ENGINE", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}:
        os.environ["V5_BT_TRIPLE_ENGINE"] = "1"

    print("=" * 110)
    print("  V5 六币种回测引擎 — 多维精调优化 (出场4D + 信号5D + confirm/maxhold)")
    print(f"  成本: fee=0.04%/side + slip=0.02%/side = 0.12% RT")
    print(f"  风险: 5% (固定金额, 非复利)")
    print("=" * 110)

    print("\n[JIT 预热...]", end=" ", flush=True)
    jit_warmup()
    print("OK\n")

    replay_feed = str(args.replay_feed or "").strip()
    if replay_feed:
        os.environ["REPLAY_FEED_PATH"] = replay_feed
        print(f"[REPLAY_FEED] enabled: {replay_feed}")

    if not args.skip_sync:
        ensure_backtest_data_fresh(coins, years=2, min_fresh_hours=float(args.min_fresh_hours))

    scan_values: list[int] = []
    if str(args.topn_scan or "").strip():
        for token in str(args.topn_scan).split(","):
            token = token.strip()
            if not token:
                continue
            scan_values.append(int(token))

    if scan_values:
        scan_plan = [0] + scan_values
        scan_output: dict[str, dict] = {}
        for top_n in scan_plan:
            label = "baseline" if top_n <= 0 else f"top_{top_n}"
            print(f"\n[SCAN] Running {label} ...")
            results, universe_diag_by_date = _run_batch(
                coins,
                json_mode=args.json,
                dynamic_universe_top_n=top_n,
            )
            summary = _aggregate_results(results)
            scan_output[label] = {
                "top_n": int(top_n),
                "summary": summary,
                "results": results,
            }
            if top_n > 0 and str(args.export_universe_diag or "").strip():
                export_base = Path(str(args.export_universe_diag))
                export_target = export_base.with_name(f"{export_base.stem}_{label}{export_base.suffix or '.json'}")
                _export_universe_diag(universe_diag_by_date, export_target)
                print(f"[Universe] diag exported: {export_target}")

        if args.json:
            print(json.dumps(scan_output, indent=2, ensure_ascii=False))
        else:
            print(f"\n{'='*110}")
            print("  Dynamic Universe Top-N 扫描汇总")
            print(f"{'='*110}")
            print(f"  {'方案':>10} | {'总交易':>8} | {'均年化%':>8} | {'均DD%':>7} | {'均WR%':>7} | {'均PF':>6} | {'均MaxCL':>8} | {'均avg_R':>8}")
            print(f"  {'-'*10}-+-{'-'*8}-+-{'-'*8}-+-{'-'*7}-+-{'-'*7}-+-{'-'*6}-+-{'-'*8}-+-{'-'*8}")
            for label, payload in scan_output.items():
                s = payload["summary"]
                print(
                    f"  {label:>10} | {s['n_trades']:>8} | {s['avg_ann_pct']:>7.1f}% | {s['avg_dd_pct']:>6.1f}% | "
                    f"{s['avg_wr_pct']:>6.1f}% | {s['avg_pf']:>6.2f} | {s['avg_max_cl']:>8.2f} | {s['avg_avg_r']:>8.4f}"
                )
        return

    results, universe_diag_by_date = _run_batch(
        coins,
        json_mode=args.json,
        dynamic_universe_top_n=int(args.dynamic_universe_top_n or 0),
    )

    if int(args.dynamic_universe_top_n or 0) > 0 and str(args.export_universe_diag or "").strip():
        export_target = Path(str(args.export_universe_diag))
        _export_universe_diag(universe_diag_by_date, export_target)
        print(f"[Universe] diag exported: {export_target}")

    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    else:
        # 汇总表
        print(f"\n{'='*110}")
        print(f"  V5 汇总 (risk=5%, 含成本 0.12% RT)")
        print(f"{'='*110}")
        print(f"  {'币种':>6} | {'交易/年':>7} | {'年化%':>8} | {'DD%':>6} | {'R/DD':>5} | {'WR%':>6} | {'MaxCL':>5} | {'PF':>5} | {'avg_R':>7}")
        print(f"  {'-'*6}-+-{'-'*7}-+-{'-'*8}-+-{'-'*6}-+-{'-'*5}-+-{'-'*6}-+-{'-'*5}-+-{'-'*5}-+-{'-'*7}")
        for coin in coins:
            if coin not in results:
                continue
            m = results[coin]
            print(
                f"  {coin:>6} | {m['n_yr']:>7.1f} | {m['ann_pct']:>7.1f}% | {m['dd_pct']:>5.1f}% | {m['r_dd']:>5.1f} | "
                f"{m['wr']*100:>5.1f}% | {m['max_cl']:>5} | {m['pf']:>5.2f} | {m['avg_R']:>7.4f}"
            )


if __name__ == "__main__":
    main()
