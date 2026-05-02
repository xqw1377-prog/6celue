from __future__ import annotations

import argparse
import json
import shutil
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
from run_24_dc_baseline_gate import BASELINE, evaluate_gates_two_layer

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


def _utc_iso(dt: datetime) -> str:
    return dt.replace(tzinfo=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def _coin(sym: str) -> str:
    return str(sym).upper().replace("USDT", "")


def _load_reference_strategy_rows(strategy_dir: Path, symbols: list[str]) -> dict[str, dict]:
    wanted = {str(s).upper() for s in symbols}
    rows = load_strategy_baselines(str(strategy_dir))
    out: dict[str, dict] = {}
    for row in rows:
        s = str(row.symbol).upper()
        if s not in wanted:
            continue
        out[s] = {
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
        }
    return out


def _metric_to_gate_row(m: dict) -> dict:
    wr_pct = float(m.get("wr_pct", 0.0) or 0.0)
    return {
        "wr": wr_pct / 100.0,
        "pf": float(m.get("pf", 0.0) or 0.0),
        "max_cl": int(m.get("max_consec_losses", 99) or 99),
        "dd_pct": float(m.get("max_dd_pct", 999.0) or 999.0),
        "ann_pct": float(m.get("ann_return_pct", 0.0) or 0.0),
        "r_dd": float(m.get("r_over_dd", 0.0) or 0.0),
    }


def _read_strategy_json(strategy_dir: Path, sym: str) -> dict:
    fp = strategy_dir / f"{_coin(sym).lower()}02_golden.json"
    if not fp.exists():
        return {}
    try:
        return json.loads(fp.read_text(encoding="utf-8"))
    except Exception:
        return {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", default=str(ROOT / "state_live"))
    ap.add_argument("--strategy-dir", default=str(ROOT / "config" / "strategies"))
    ap.add_argument("--strategy-pack", default="")
    ap.add_argument("--start", default="2022-04-26")
    ap.add_argument("--end", default="")
    ap.add_argument("--symbols", default="")
    ap.add_argument("--no-grm", action="store_true")
    ap.add_argument("--no-btc-master", action="store_true")
    ap.add_argument("--no-rolling", action="store_true")
    ap.add_argument("--allow-tiers", default="", help="Override allow_tiers (e.g. SA). Default: from strategy_pack")
    ap.add_argument("--emit-events", action="store_true")
    ap.add_argument("--out-dir", default="outputs/v8_library_build")
    ap.add_argument("--resume-dir", default="")
    ap.add_argument("--order-matching", action="store_true")
    ap.add_argument("--order-ttl-bars", type=int, default=3)
    ap.add_argument("--write-library", action="store_true")
    args = ap.parse_args()

    state_dir = Path(str(args.state_dir or "").strip() or (ROOT / "state_live"))
    pack_path = Path(str(args.strategy_pack or "").strip()) if str(args.strategy_pack or "").strip() else (state_dir / "strategy_pack.json")
    strategy_pack = read_strategy_pack(str(pack_path)) if pack_path.exists() else None

    if str(args.symbols or "").strip():
        symbols_all = [str(s).strip().upper() for s in str(args.symbols).replace(" ", "").split(",") if str(s).strip()]
    else:
        symbols_all = list(RUN24_SYMBOLS if not str(args.symbols or "").strip() else symbols_all)

    symbols_all = [s if s.endswith("USDT") else (s + "USDT") for s in symbols_all]
    symbols_all = [s.upper() for s in symbols_all]
    if "BTCUSDT" not in symbols_all:
        symbols_all = ["BTCUSDT"] + symbols_all

    strategy_dir = Path(str(args.strategy_dir or "").strip() or (ROOT / "config" / "strategies"))
    if not strategy_dir.is_absolute():
        strategy_dir = (ROOT / strategy_dir).resolve()
    ref_rows = _load_reference_strategy_rows(strategy_dir, symbols_all)

    resume_dir = str(args.resume_dir or "").strip()
    if resume_dir:
        out_dir = Path(resume_dir)
        if not out_dir.is_absolute():
            out_dir = (ROOT / out_dir).resolve()
        meta_fp = out_dir / "meta.json"
        if not meta_fp.exists():
            raise SystemExit(f"resume meta.json not found: {meta_fp}")
        header = json.loads(meta_fp.read_text(encoding="utf-8"))
        start_dt = datetime.strptime(str(header["window_start_utc"])[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        end_dt = datetime.strptime(str(header["window_end_utc"])[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
        cfg = header.get("config") or {}
        pack_allow_tiers = str(cfg.get("allow_tiers", "SAB") or "SAB").strip().upper()
        pack_daily_top_n = int(cfg.get("daily_top_n", 0) or 0)
        enable_btc_master_gate = bool(cfg.get("enable_btc_master_gate", True))
        enable_grm = bool(cfg.get("enable_grm", True))
        wallet_rolling = bool(cfg.get("wallet_rolling", True))
        pack_wallet = float(cfg.get("wallet_balance_usd", 2000.0) or 2000.0)
        pack_leverage = int(cfg.get("default_leverage", 60) or 60)
        pack_max_notional = float(cfg.get("max_notional_usd_per_trade", 0.0) or 0.0)
        tier_s_omega = float(cfg.get("signal_tier_s_omega", 2.0) or 2.0)
        tier_a_omega = float(cfg.get("signal_tier_a_omega", 1.0) or 1.0)
        enable_order_matching = bool(cfg.get("enable_order_matching", False))
        order_ttl_bars = int(cfg.get("order_ttl_bars", 3) or 3)
    else:
        start_dt = datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        if args.end:
            end_dt = datetime.strptime(args.end, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        else:
            end_dt = (datetime.now(tz=timezone.utc) - timedelta(days=3)).replace(hour=0, minute=0, second=0, microsecond=0)

        pack_allow_tiers = str(getattr(strategy_pack, "allow_tiers", "SAB") or "SAB").strip().upper() if strategy_pack is not None else "SAB"
        if str(args.allow_tiers or "").strip():
            pack_allow_tiers = str(args.allow_tiers).strip().upper()
        pack_daily_top_n = int(getattr(strategy_pack, "daily_top_n", 0) or 0) if strategy_pack is not None else 0
        pack_enable_btc = bool(getattr(strategy_pack, "enable_btc_master_gate", True)) if strategy_pack is not None else True
        pack_enable_grm = bool(getattr(strategy_pack, "enable_grm", True)) if strategy_pack is not None else True
        pack_wallet = float(getattr(strategy_pack, "wallet_balance_usd", 2000.0) or 2000.0) if strategy_pack is not None else 2000.0
        pack_leverage = int(getattr(strategy_pack, "default_leverage", 60) or 60) if strategy_pack is not None else 60
        pack_max_notional = float(getattr(strategy_pack, "max_notional_usd_per_trade", 0.0) or 0.0) if strategy_pack is not None else 0.0
        tier_s_omega = float(getattr(strategy_pack, "signal_tier_s_omega", 2.0) or 2.0) if strategy_pack is not None else 2.0
        tier_a_omega = float(getattr(strategy_pack, "signal_tier_a_omega", 1.0) or 1.0) if strategy_pack is not None else 1.0

        out_dir = ROOT / str(args.out_dir) / datetime.now(tz=timezone.utc).strftime("v8_run24_per_coin_%Y%m%d_%H%M%S")
        out_dir.mkdir(parents=True, exist_ok=True)

        header = {
            "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
            "v8_mother": get_v8_mother_definition_dict(),
            "window_start_utc": _utc_iso(start_dt),
            "window_end_utc": _utc_iso(end_dt),
            "strategy_dir": str(strategy_dir),
            "strategy_pack_path": str(pack_path) if strategy_pack is not None else "",
            "strategy_pack_id": str(getattr(strategy_pack, "pack_id", "") or "") if strategy_pack is not None else "",
            "config": {
                "allow_tiers": pack_allow_tiers,
                "daily_top_n": pack_daily_top_n,
                "enable_btc_master_gate": (pack_enable_btc and (not args.no_btc_master)),
                "enable_grm": (pack_enable_grm and (not args.no_grm)),
                "wallet_rolling": (not args.no_rolling),
                "wallet_balance_usd": pack_wallet,
                "default_leverage": pack_leverage,
                "max_notional_usd_per_trade": pack_max_notional,
                "signal_tier_s_omega": tier_s_omega,
                "signal_tier_a_omega": tier_a_omega,
                "enable_order_matching": bool(args.order_matching),
                "order_ttl_bars": int(args.order_ttl_bars or 3),
            },
        }

        (out_dir / "meta.json").write_text(json.dumps(header, ensure_ascii=False, indent=2), encoding="utf-8")
        enable_btc_master_gate = bool(header["config"]["enable_btc_master_gate"])
        enable_grm = bool(header["config"]["enable_grm"])
        wallet_rolling = bool(header["config"]["wallet_rolling"])
        enable_order_matching = bool(header["config"]["enable_order_matching"])
        order_ttl_bars = int(header["config"]["order_ttl_bars"] or 3)

    results_by_symbol: dict[str, dict] = {}
    passed: list[str] = []
    per_coin_dir = out_dir / "per_coin"
    if per_coin_dir.exists():
        for fp in sorted(per_coin_dir.glob("*.json")):
            try:
                item = json.loads(fp.read_text(encoding="utf-8"))
                sym = str(item.get("symbol", "") or "").upper()
                if sym:
                    results_by_symbol[sym] = item
            except Exception:
                continue
    t0 = time.time()

    eval_symbols = [s for s in symbols_all if s != "BTCUSDT"]
    total = len(eval_symbols)
    for i, sym in enumerate(eval_symbols, start=1):
        if sym in results_by_symbol:
            progress_payload = {"ts": time.time(), "stage": "skip", "cur": i, "total": total, "symbol": sym}
            (out_dir / "progress.jsonl").open("a", encoding="utf-8").write(json.dumps(progress_payload) + "\n")
            continue

        progress_payload = {"ts": time.time(), "stage": "per_coin", "cur": i, "total": total, "symbol": sym}
        (out_dir / "progress.jsonl").open("a", encoding="utf-8").write(json.dumps(progress_payload) + "\n")

        report = run_strategy_chain(
            replay_feed_dir="",
            window_start_utc=_utc_iso(start_dt),
            window_end_utc=_utc_iso(end_dt),
            strategy_dir=str(strategy_dir),
            warmup_bars=480,
            allow_tiers=pack_allow_tiers,
            daily_top_n=pack_daily_top_n,
            enable_btc_master_gate=enable_btc_master_gate,
            enable_grm=enable_grm,
            wallet_balance_usd=pack_wallet,
            wallet_rolling=wallet_rolling,
            default_leverage=pack_leverage,
            max_notional_usd_per_trade=pack_max_notional,
            signal_tier_s_omega=tier_s_omega,
            signal_tier_a_omega=tier_a_omega,
            emit_events=bool(args.emit_events),
            strict_live_parity=True,
            enable_order_matching=bool(enable_order_matching),
            order_ttl_bars=int(order_ttl_bars or 3),
            symbols=["BTCUSDT", sym],
        )

        metrics = (report.get("metrics") or {}).get("by_symbol") or {}
        m_sym = metrics.get(sym) or {}
        gate_row = _metric_to_gate_row(m_sym)
        b = BASELINE.get(_coin(sym), None)
        if b is None:
            gate = {"ok": False, "rigorous_ok": False, "profit_ok": False, "rigorous_fails": ["no baseline"], "profit_fails": [], "near_miss": [], "eps_profit": {}}
        else:
            gate = evaluate_gates_two_layer(_coin(sym), gate_row, b, eps_profit={"wr": 0.0, "pf": 0.0, "ann": 0.0, "r_dd": 0.1})
        ref = ref_rows.get(sym) or {}
        strat_json = _read_strategy_json(strategy_dir, sym)
        item = {
            "symbol": sym,
            "baseline": dict(b) if b is not None else {},
            "reference_row": ref,
            "v8_metrics": m_sym,
            "strategy_dir": str(strategy_dir),
            "gate_input": gate_row,
            "gate": gate,
            "strategy_json": {
                "strategy_id": str(strat_json.get("strategy_id", "") or ""),
                "version": int(strat_json.get("version", 0) or 0),
                "status": str(strat_json.get("status", "") or ""),
                "signal": strat_json.get("signal", {}) or {},
                "exit_rules": strat_json.get("exit_rules", {}) or {},
                "backtest_metrics_rmultiple": strat_json.get("backtest_metrics_rmultiple", {}) or {},
            },
            "strategy_chain_summary": report.get("summary", {}) or {},
            "gate_penetration": report.get("gate_penetration") or {},
        }
        results_by_symbol[sym] = item
        per_coin_dir.mkdir(parents=True, exist_ok=True)
        (per_coin_dir / f"{sym}.json").write_text(json.dumps(item, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    elapsed = round(time.time() - t0, 1)
    results = list(results_by_symbol.values())
    results.sort(key=lambda x: str(x.get("symbol", "")))
    for item in results:
        sym = str(item.get("symbol", "") or "").upper()
        gate = item.get("gate") or {}
        if sym and bool(gate.get("ok")):
            passed.append(sym)
    passed.sort()
    payload = {
        "meta": header,
        "elapsed_seconds": elapsed,
        "passed_symbols": passed,
        "results": results,
    }
    (out_dir / "results.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    (out_dir / "passed_symbols.json").write_text(json.dumps({"symbols": passed}, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.write_library:
        lib_dir = ROOT / "config" / "v8_strategy_library"
        (lib_dir / "strategies").mkdir(parents=True, exist_ok=True)
        for sym in passed:
            src = strategy_dir / f"{_coin(sym).lower()}02_golden.json"
            if src.exists():
                shutil.copy2(src, lib_dir / "strategies" / src.name)
        (lib_dir / "index.json").write_text(
            json.dumps(
                {
                    "generated_at_utc": header["generated_at_utc"],
                    "source_run_dir": str(out_dir),
                    "strategy_pack_path": header["strategy_pack_path"],
                    "strategy_pack_id": header["strategy_pack_id"],
                    "window_start_utc": header["window_start_utc"],
                    "window_end_utc": header["window_end_utc"],
                    "symbols": passed,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "v8_strategy_library.json").write_text(
            json.dumps(
                {
                    "generated_at_utc": header["generated_at_utc"],
                    "symbols": passed,
                    "source_run_dir": str(out_dir),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    print(json.dumps({"ok": True, "out_dir": str(out_dir), "passed": len(passed), "elapsed_seconds": elapsed}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
