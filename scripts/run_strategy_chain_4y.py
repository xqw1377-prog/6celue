"""
Portfolio Track B 4 年回跑（按 STRATEGY_CHAIN_CONTRACT.md §3）

跑 strategy_chain 全套门禁（GRM + BTCMaster + DirectionLock + TopN + TierGate）
在保守 12 币（或 24 币）+ BTC overlay 上做 4 年 portfolio 回测。

用法:
    python scripts/run_strategy_chain_4y.py                     # 12 币保守
    python scripts/run_strategy_chain_4y.py --loose             # 21 币宽松
    python scripts/run_strategy_chain_4y.py --start 2024-01-01  # 短窗口
    python scripts/run_strategy_chain_4y.py --no-grm            # 关 GRM 对照

输出:
    outputs/4y_portfolio/<run_id>/
        report.json    完整 strategy_chain 报告
        summary.json   portfolio + per-symbol 关键指标
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.strategy_chain import run_strategy_chain  # noqa: E402
from engine.strategy_pack import read_strategy_pack  # noqa: E402
from engine.v8_strategy import get_v8_mother_definition_dict  # noqa: E402

# 12 币保守白名单（per docs/TRADING_CHAIN_SYNC_v1.md，规则化分桶）
WHITELIST_CONSERVATIVE = [
    "DOGEUSDT", "ADAUSDT", "FETUSDT", "ETHUSDT", "XRPUSDT", "LTCUSDT", "SOLUSDT",
    "XMRUSDT", "SUIUSDT", "WLDUSDT", "RENDERUSDT", "TIAUSDT"
]
# 9 币灰色地带
GRAY_ZONE = ["AVAXUSDT", "BCHUSDT", "ENAUSDT", "LINKUSDT", "NEARUSDT", "OPUSDT", "ORDIUSDT", "TAOUSDT"]

DEFAULT_STATE_DIR = ROOT / "state_live"


def _load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _load_strategy_statuses(symbols: list[str], strategy_dir: Path) -> dict[str, dict[str, str | int]]:
    out: dict[str, dict[str, str | int]] = {}
    for sym in symbols:
        cfg_path = strategy_dir / f"{sym[:-4].lower()}02_golden.json"
        raw = _load_json(cfg_path)
        out[str(sym).upper()] = {
            "strategy_id": str(raw.get("strategy_id") or ""),
            "status": str(raw.get("status") or ""),
            "version": int(raw.get("version") or 0),
        }
    return out


def _utc_iso(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _compute_portfolio_metrics(events: list, starting_balance: float = 2000.0) -> dict:
    """从 events 计算 portfolio + per-symbol 指标."""
    # Filter close events
    close_events = []
    for ev in events:
        kind = str(ev.get("event") or ev.get("event_type") or "")
        if "CLOSE" in kind.upper():
            close_events.append(ev)

    close_events.sort(key=lambda e: int(e.get("ts_ms") or 0))

    # Per-symbol PnL series
    per_sym: dict[str, list[float]] = {}
    portfolio_pnl: list[float] = []
    portfolio_ts: list[int] = []

    for ev in close_events:
        sym = str(ev.get("symbol") or "")
        ts = int(ev.get("ts_ms") or 0)
        try:
            pnl = float(ev.get("realized_pnl_usd") or ev.get("realized") or ev.get("pnl_usd") or 0.0)
        except Exception:
            pnl = 0.0
        per_sym.setdefault(sym, []).append(pnl)
        portfolio_pnl.append(pnl)
        portfolio_ts.append(ts)

    def _agg(pnls: list[float], starting: float, span_days: float = 0.0) -> dict:
        n = len(pnls)
        if n == 0:
            return {"trades": 0}
        wins = sum(1 for p in pnls if p > 0)
        losses = sum(1 for p in pnls if p < 0)
        wr = wins / n * 100.0
        pos = sum(p for p in pnls if p > 0)
        neg = sum(p for p in pnls if p < 0)
        pf = (pos / abs(neg)) if neg < 0 else float("inf")
        # Consec losses
        cur_cl = max_cl = 0
        for p in pnls:
            if p <= 0:
                cur_cl += 1
                max_cl = max(max_cl, cur_cl)
            else:
                cur_cl = 0
        # Equity curve
        equity = [starting]
        for p in pnls:
            equity.append(equity[-1] + p)
        # Max DD
        peak = equity[0]
        peak_at_max_dd = peak
        max_dd_usd = 0.0
        for v in equity:
            if v > peak:
                peak = v
            dd = peak - v
            if dd > max_dd_usd:
                max_dd_usd = dd
                peak_at_max_dd = peak
        max_dd_pct = (max_dd_usd / peak_at_max_dd * 100.0) if peak_at_max_dd > 0 else 0.0
        # Annualized return
        final_balance = equity[-1]
        total_return_pct = (final_balance / starting - 1.0) * 100.0 if starting > 0 else 0.0
        years = span_days / 365.25 if span_days > 0 else 0.0
        ann_pct = ((final_balance / starting) ** (1.0 / years) - 1.0) * 100.0 if years > 0 and starting > 0 and final_balance > 0 else 0.0
        # R/DD
        r_dd = (total_return_pct / max_dd_pct) if max_dd_pct > 0 else float("inf")
        return {
            "trades": n,
            "wins": wins,
            "losses": losses,
            "wr_pct": round(wr, 2),
            "pf": round(pf, 2) if pf != float("inf") else None,
            "max_consec_losses": int(max_cl),
            "starting_balance_usd": round(starting, 2),
            "ending_balance_usd": round(final_balance, 2),
            "total_pnl_usd": round(final_balance - starting, 2),
            "total_return_pct": round(total_return_pct, 2),
            "max_dd_usd": round(max_dd_usd, 2),
            "max_dd_pct": round(max_dd_pct, 2),
            "ann_return_pct": round(ann_pct, 2) if ann_pct != 0.0 else None,
            "r_over_dd": round(r_dd, 2) if r_dd != float("inf") else None,
        }

    # Portfolio span
    if portfolio_ts:
        span_days = (portfolio_ts[-1] - portfolio_ts[0]) / 1000.0 / 86400.0
    else:
        span_days = 0.0

    portfolio = _agg(portfolio_pnl, starting_balance, span_days)
    by_symbol = {sym: _agg(pnls, starting_balance, span_days) for sym, pnls in per_sym.items()}

    return {
        "portfolio": portfolio,
        "by_symbol": by_symbol,
        "n_close_events": len(close_events),
        "span_days": round(span_days, 1),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loose", action="store_true", help="Use 21-coin loose whitelist")
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="State dir containing strategy_pack.json and run_env.json")
    ap.add_argument("--strategy-pack", default="", help="Explicit strategy_pack.json path. Default: <state-dir>/strategy_pack.json")
    ap.add_argument(
        "--symbols",
        default="",
        help="Comma-separated symbols to override whitelist. Example: ETHUSDT,SOLUSDT",
    )
    ap.add_argument("--start", default="2022-04-26", help="Window start date (UTC)")
    ap.add_argument("--end", default="", help="Window end date (UTC). Default: T-3 days")
    ap.add_argument("--wallet-balance", type=float, default=2000.0)
    ap.add_argument("--no-rolling", action="store_true", help="Disable wallet_rolling")
    ap.add_argument("--no-grm", action="store_true", help="Disable GRM (control test)")
    ap.add_argument("--no-btc-master", action="store_true")
    ap.add_argument("--leverage", type=int, default=60)
    ap.add_argument("--max-notional", type=float, default=10.0)
    ap.add_argument("--no-events", action="store_true", help="Skip events (faster)")
    ap.add_argument("--out-dir", default="outputs/4y_portfolio")
    args = ap.parse_args()

    state_dir = Path(str(args.state_dir or "").strip() or DEFAULT_STATE_DIR)
    pack_path = Path(str(args.strategy_pack or "").strip()) if str(args.strategy_pack or "").strip() else (state_dir / "strategy_pack.json")
    run_env_path = state_dir / "run_env.json"
    run_env = _load_json(run_env_path)
    strategy_pack = read_strategy_pack(str(pack_path)) if pack_path.exists() else None

    # Window
    start_dt = datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if args.end:
        end_dt = datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        end_dt = (datetime.now(tz=timezone.utc) - timedelta(days=3)).replace(hour=0, minute=0, second=0, microsecond=0)

    env_symbols = [s.strip().upper() for s in os.environ.get("V5_ACTIVE_SYMBOLS", "").split(",") if s.strip()]
    state_symbols = [str(s).strip().upper() for s in (run_env.get("symbols") or []) if str(s).strip()]
    cli_symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    if cli_symbols:
        symbols = cli_symbols
        mode_label = f"custom_{len(symbols)}coin"
    elif env_symbols:
        symbols = env_symbols
        mode_label = f"env_{len(symbols)}coin"
    elif state_symbols:
        symbols = state_symbols
        mode_label = f"state_{len(symbols)}coin"
    else:
        symbols = WHITELIST_CONSERVATIVE + (GRAY_ZONE if args.loose else [])
        mode_label = "loose_21coin" if args.loose else "conservative_12coin"

    pack_allow_tiers = str(getattr(strategy_pack, "allow_tiers", "") or "").strip().upper() if strategy_pack is not None else ""
    pack_daily_top_n = int(getattr(strategy_pack, "daily_top_n", 0) or 0) if strategy_pack is not None else 0
    pack_enable_btc = bool(getattr(strategy_pack, "enable_btc_master_gate", True)) if strategy_pack is not None else True
    pack_enable_grm = bool(getattr(strategy_pack, "enable_grm", True)) if strategy_pack is not None else True
    pack_wallet = float(getattr(strategy_pack, "wallet_balance_usd", args.wallet_balance) or args.wallet_balance) if strategy_pack is not None else float(args.wallet_balance)
    pack_leverage = int(getattr(strategy_pack, "default_leverage", args.leverage) or args.leverage) if strategy_pack is not None else int(args.leverage)
    pack_max_notional = float(getattr(strategy_pack, "max_notional_usd_per_trade", args.max_notional) or args.max_notional) if strategy_pack is not None else float(args.max_notional)
    strategy_statuses = _load_strategy_statuses(symbols, ROOT / "config" / "strategies")
    seed_symbols = sorted([sym for sym, meta in strategy_statuses.items() if str(meta.get("status") or "") == "seed_for_optimization"])

    out_dir = ROOT / args.out_dir / f"{mode_label}_{datetime.now(tz=timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"=== Portfolio Track B 4y Backtest ===")
    print(f"Mode: {mode_label}")
    print(f"Symbols ({len(symbols)}): {', '.join(symbols)}")
    print(f"Window: {args.start} -> {end_dt.strftime('%Y-%m-%d')}")
    print(f"StrategyPack: {pack_path if strategy_pack is not None else 'NONE'}")
    if strategy_pack is not None:
        print(f"StrategyPack ID: {getattr(strategy_pack, 'pack_id', '')}")
    print(f"Starting balance: ${pack_wallet}")
    print(f"Allow tiers: {pack_allow_tiers or os.environ.get('OPEN_ALLOW_TIERS', 'SAB')}")
    print(f"GRM: {'OFF' if (args.no_grm or not pack_enable_grm) else 'ON'}, BTCMaster: {'OFF' if (args.no_btc_master or not pack_enable_btc) else 'ON'}, "
          f"WalletRolling: {'OFF' if args.no_rolling else 'ON'}")
    print(f"Leverage: {pack_leverage}x, MaxNotional: ${pack_max_notional}")
    if seed_symbols:
        print(f"Seed strategies in set: {', '.join(seed_symbols)}")
    print(f"Output: {out_dir}")
    print(f"-" * 60, flush=True)

    t0 = time.time()
    last_progress_ts = [time.time()]

    def progress_cb(stage: str, cur: int, total: int) -> None:
        now = time.time()
        if now - last_progress_ts[0] >= 5.0 or cur == total:
            pct = cur / total * 100.0 if total > 0 else 0.0
            print(f"  [{stage}] {cur}/{total} ({pct:.1f}%) elapsed={now - t0:.1f}s", flush=True)
            last_progress_ts[0] = now

    try:
        report = run_strategy_chain(
            replay_feed_dir="",  # Use parquet directly
            window_start_utc=_utc_iso(start_dt),
            window_end_utc=_utc_iso(end_dt),
            warmup_bars=480,
            allow_tiers=pack_allow_tiers or os.environ.get("OPEN_ALLOW_TIERS", "SAB"),
            daily_top_n=pack_daily_top_n,
            enable_btc_master_gate=(pack_enable_btc and (not args.no_btc_master)),
            enable_grm=(pack_enable_grm and (not args.no_grm)),
            wallet_balance_usd=pack_wallet,
            wallet_rolling=not args.no_rolling,
            default_leverage=pack_leverage,
            max_notional_usd_per_trade=pack_max_notional,
            signal_tier_s_omega=float(getattr(strategy_pack, "signal_tier_s_omega", 2.0) or 2.0) if strategy_pack is not None else 2.0,
            signal_tier_a_omega=float(getattr(strategy_pack, "signal_tier_a_omega", 1.0) or 1.0) if strategy_pack is not None else 1.0,
            emit_events=not args.no_events,
            strict_live_parity=True,
            progress_cb=progress_cb,
            symbols=symbols,
        )
    except Exception as e:
        print(f"\nFATAL: {type(e).__name__}: {e}", flush=True)
        import traceback
        traceback.print_exc()
        return 1

    elapsed = time.time() - t0
    print(f"\nrun_strategy_chain done in {elapsed:.1f}s", flush=True)

    # Save report
    (out_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    # Compute metrics
    events = report.get("events") or []
    metrics = _compute_portfolio_metrics(events, starting_balance=float(pack_wallet))

    summary = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "mode": mode_label,
        "v8_mother": get_v8_mother_definition_dict(),
        "symbols": symbols,
        "strategy_pack_path": str(pack_path) if strategy_pack is not None else "",
        "strategy_pack_id": str(getattr(strategy_pack, "pack_id", "") or "") if strategy_pack is not None else "",
        "window_start_utc": _utc_iso(start_dt),
        "window_end_utc": _utc_iso(end_dt),
        "wallet_balance_start_usd": float(pack_wallet),
        "config": {
            "allow_tiers": pack_allow_tiers or os.environ.get("OPEN_ALLOW_TIERS", "SAB"),
            "enable_grm": (pack_enable_grm and (not args.no_grm)),
            "enable_btc_master": (pack_enable_btc and (not args.no_btc_master)),
            "daily_top_n": int(pack_daily_top_n),
            "wallet_rolling": not args.no_rolling,
            "leverage": int(pack_leverage),
            "max_notional_per_trade": float(pack_max_notional),
            "signal_tier_s_omega": float(getattr(strategy_pack, "signal_tier_s_omega", 2.0) or 2.0) if strategy_pack is not None else 2.0,
            "signal_tier_a_omega": float(getattr(strategy_pack, "signal_tier_a_omega", 1.0) or 1.0) if strategy_pack is not None else 1.0,
        },
        "strategy_statuses": strategy_statuses,
        "seed_symbols": seed_symbols,
        "strategy_chain_summary": report.get("summary", {}),
        "by_symbol_chain": report.get("by_symbol", []),
        "metrics": metrics,
        "elapsed_seconds": round(elapsed, 1),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    (Path(args.out_dir) / "latest.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    # Console output
    p = metrics["portfolio"]
    print(f"\n{'=' * 60}")
    print(f"Portfolio Performance")
    print(f"{'=' * 60}")
    if p.get("trades", 0) > 0:
        print(f"Trades:          {p['trades']}  (W={p['wins']} / L={p['losses']})")
        print(f"WR:              {p['wr_pct']}%")
        print(f"PF:              {p.get('pf')}")
        print(f"Max Consec Loss: {p['max_consec_losses']}")
        print(f"Starting bal:    ${p['starting_balance_usd']}")
        print(f"Ending bal:      ${p['ending_balance_usd']}")
        print(f"Total PnL:       ${p['total_pnl_usd']}  ({p['total_return_pct']}%)")
        print(f"Max DD:          ${p['max_dd_usd']}  ({p['max_dd_pct']}%)")
        print(f"Annualized:      {p.get('ann_return_pct')}%")
        print(f"R/DD:            {p.get('r_over_dd')}")
        print(f"Span:            {metrics['span_days']} days")
    else:
        print("No trades executed.")

    s = report.get("summary", {})
    print(f"\nStrategy Chain Internals:")
    print(f"  Executed opens: {s.get('executed_opens', 0)}")
    print(f"  Rejected opens: {s.get('rejected_opens', 0)}")
    print(f"  Close events:   {s.get('close_events', 0)}")
    print(f"  Realized PnL:   ${s.get('realized_pnl_usd_total', 0):.2f}")

    top_rejects = s.get("top_reject_reasons", [])[:10]
    if top_rejects:
        print(f"\nTop reject reasons:")
        for reason, cnt in top_rejects:
            print(f"  {cnt:>6}x {reason}")

    print(f"\n{'=' * 60}")
    print(f"Per-symbol breakdown:")
    print(f"{'=' * 60}")
    print(f"{'Symbol':<10} {'Trades':>8} {'WR%':>7} {'PF':>7} {'PnL$':>10} {'DD%':>7}")
    for sym in sorted(metrics["by_symbol"].keys()):
        m = metrics["by_symbol"][sym]
        if m.get("trades", 0) == 0:
            continue
        print(f"{sym:<10} {m['trades']:>8} {m.get('wr_pct', 0):>6.2f}% {str(m.get('pf', '-')):>7} "
              f"{m.get('total_pnl_usd', 0):>9.2f}$ {m.get('max_dd_pct', 0):>6.2f}%")

    print(f"\nReport: {out_dir / 'report.json'}")
    print(f"Summary: {out_dir / 'summary.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
