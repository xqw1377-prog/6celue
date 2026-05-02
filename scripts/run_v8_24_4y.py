from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.strategy_chain import run_strategy_chain
from engine.strategy_pack import read_strategy_pack
from engine.strategy_rules_summary import load_strategy_baselines
from engine.v8_strategy import get_v8_mother_definition_dict
from run_24_dc_baseline_gate import BASELINE

RUN24_SYMBOLS = [
    "HYPEUSDT",
    "ENAUSDT",
    "NEARUSDT",
    "TAOUSDT",
    "LINKUSDT",
    "AAVEUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "XMRUSDT",
    "SUIUSDT",
    "FETUSDT",
    "ORDIUSDT",
    "SOLUSDT",
    "ETHUSDT",
    "XRPUSDT",
    "LTCUSDT",
    "AVAXUSDT",
    "WLDUSDT",
    "BNBUSDT",
    "OPUSDT",
    "TIAUSDT",
    "RENDERUSDT",
    "BTCUSDT",
    "BCHUSDT",
]

DEFAULT_STATE_DIR = ROOT / "state_live"


def _load_reference_strategy_rows(strategy_dir: Path, symbols: list[str]) -> list[dict]:
    wanted = {str(s).upper() for s in symbols}
    rows = load_strategy_baselines(str(strategy_dir))
    out: list[dict] = []
    for row in rows:
        if str(row.symbol).upper() not in wanted:
            continue
        out.append({
            "symbol": row.symbol,
            "strategy_id": row.strategy_id,
            "version": row.version,
            "status": row.status,
            "data_range": row.data_range,
            "omega_low": row.omega_low,
            "omega_high": row.omega_high,
            "edge_threshold": row.edge_threshold,
            "volume_ratio_max": row.volume_ratio_max,
            "atr_sl_multiplier": row.atr_sl_multiplier,
            "trailing_step": row.trailing_step,
            "max_rr": row.max_rr,
            "cooldown_bars": row.cooldown_bars,
            "confirm_bars": row.confirm_bars,
            "max_hold_bars": row.max_hold_bars,
            "risk_pct": row.risk_pct,
            "trades_per_year": row.trades_per_year,
            "win_rate": row.win_rate,
            "profit_factor": row.profit_factor,
            "max_consec_loss": row.max_consec_loss,
            "exit_rules_key_dup_count": row.exit_rules_key_dup_count,
        })
    out.sort(key=lambda x: x["symbol"])
    return out


def _load_reference_baseline(symbols: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for sym in symbols:
        coin = str(sym).replace("USDT", "").upper()
        if coin in BASELINE:
            out[str(sym).upper()] = dict(BASELINE[coin])
    return out


def _utc_iso(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    ap.add_argument("--strategy-pack", default="")
    ap.add_argument("--start", default="2022-04-26")
    ap.add_argument("--end", default="")
    ap.add_argument("--no-grm", action="store_true")
    ap.add_argument("--no-btc-master", action="store_true")
    ap.add_argument("--no-rolling", action="store_true")
    ap.add_argument("--no-events", action="store_true")
    ap.add_argument("--out-dir", default="outputs/v8_24_4y")
    args = ap.parse_args()

    state_dir = Path(str(args.state_dir or "").strip() or DEFAULT_STATE_DIR)
    pack_path = Path(str(args.strategy_pack or "").strip()) if str(args.strategy_pack or "").strip() else (state_dir / "strategy_pack.json")
    strategy_pack = read_strategy_pack(str(pack_path)) if pack_path.exists() else None

    start_dt = datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if args.end:
        end_dt = datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        end_dt = (datetime.now(tz=timezone.utc) - timedelta(days=3)).replace(hour=0, minute=0, second=0, microsecond=0)

    symbols = list(RUN24_SYMBOLS)
    out_dir = ROOT / args.out_dir / datetime.now(tz=timezone.utc).strftime("v8_24coin_%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)

    pack_allow_tiers = str(getattr(strategy_pack, "allow_tiers", "SA") or "SA").strip().upper() if strategy_pack is not None else "SA"
    pack_daily_top_n = int(getattr(strategy_pack, "daily_top_n", 0) or 0) if strategy_pack is not None else 0
    pack_enable_btc = bool(getattr(strategy_pack, "enable_btc_master_gate", True)) if strategy_pack is not None else True
    pack_enable_grm = bool(getattr(strategy_pack, "enable_grm", True)) if strategy_pack is not None else True
    pack_wallet = float(getattr(strategy_pack, "wallet_balance_usd", 2000.0) or 2000.0) if strategy_pack is not None else 2000.0
    pack_leverage = int(getattr(strategy_pack, "default_leverage", 60) or 60) if strategy_pack is not None else 60
    pack_max_notional = float(getattr(strategy_pack, "max_notional_usd_per_trade", 10.0) or 10.0) if strategy_pack is not None else 10.0
    tier_s_omega = float(getattr(strategy_pack, "signal_tier_s_omega", 2.0) or 2.0) if strategy_pack is not None else 2.0
    tier_a_omega = float(getattr(strategy_pack, "signal_tier_a_omega", 1.0) or 1.0) if strategy_pack is not None else 1.0

    print("=== V8 24-Coin 4Y Replay ===", flush=True)
    print(f"Symbols ({len(symbols)}): {', '.join(symbols)}", flush=True)
    print(f"Window: {args.start} -> {end_dt.strftime('%Y-%m-%d')}", flush=True)
    print(f"StrategyPack: {pack_path if strategy_pack is not None else 'NONE'}", flush=True)
    print(f"Output: {out_dir}", flush=True)

    t0 = time.time()
    def progress_cb(stage: str, cur: int, total: int) -> None:
        try:
            payload = {"ts": time.time(), "stage": str(stage), "cur": int(cur), "total": int(total)}
            (out_dir / "progress.jsonl").open("a", encoding="utf-8").write(json.dumps(payload) + "\n")
        except Exception:
            pass

    report = run_strategy_chain(
        replay_feed_dir="",
        window_start_utc=_utc_iso(start_dt),
        window_end_utc=_utc_iso(end_dt),
        warmup_bars=480,
        allow_tiers=pack_allow_tiers,
        daily_top_n=pack_daily_top_n,
        enable_btc_master_gate=(pack_enable_btc and (not args.no_btc_master)),
        enable_grm=(pack_enable_grm and (not args.no_grm)),
        wallet_balance_usd=pack_wallet,
        wallet_rolling=(not args.no_rolling),
        default_leverage=pack_leverage,
        max_notional_usd_per_trade=pack_max_notional,
        signal_tier_s_omega=tier_s_omega,
        signal_tier_a_omega=tier_a_omega,
        emit_events=False,
        strict_live_parity=True,
        symbols=symbols,
        progress_cb=progress_cb,
    )
    elapsed = time.time() - t0

    report_payload = {
        "v8_mother": get_v8_mother_definition_dict(),
        "strategy_pack_path": str(pack_path) if strategy_pack is not None else "",
        "strategy_pack_id": str(getattr(strategy_pack, "pack_id", "") or "") if strategy_pack is not None else "",
        "reference_strategy_rows": _load_reference_strategy_rows(ROOT / "config" / "strategies", symbols),
        "reference_baseline": _load_reference_baseline(symbols),
        "report": report,
    }
    (out_dir / "report.json").write_text(json.dumps(report_payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    metrics = report.get("metrics") or {}
    summary = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "v8_mother": get_v8_mother_definition_dict(),
        "mode": "v8_24coin_4y",
        "symbols": symbols,
        "window_start_utc": _utc_iso(start_dt),
        "window_end_utc": _utc_iso(end_dt),
        "strategy_pack_path": str(pack_path) if strategy_pack is not None else "",
        "strategy_pack_id": str(getattr(strategy_pack, "pack_id", "") or "") if strategy_pack is not None else "",
        "config": {
            "allow_tiers": pack_allow_tiers,
            "daily_top_n": pack_daily_top_n,
            "enable_btc_master_gate": (pack_enable_btc and (not args.no_btc_master)),
            "enable_grm": (pack_enable_grm and (not args.no_grm)),
            "wallet_rolling": (not args.no_rolling),
            "default_leverage": pack_leverage,
            "max_notional_usd_per_trade": pack_max_notional,
            "signal_tier_s_omega": tier_s_omega,
            "signal_tier_a_omega": tier_a_omega,
        },
        "reference_strategy_rows": _load_reference_strategy_rows(ROOT / "config" / "strategies", symbols),
        "reference_baseline": _load_reference_baseline(symbols),
        "strategy_chain_summary": report.get("summary", {}),
        "by_symbol_chain": report.get("by_symbol", []),
        "metrics": metrics,
        "elapsed_seconds": round(elapsed, 1),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(json.dumps({
        "ok": True,
        "out_dir": str(out_dir),
        "summary_path": str(out_dir / 'summary.json'),
        "report_path": str(out_dir / 'report.json'),
        "elapsed_seconds": round(elapsed, 1),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
