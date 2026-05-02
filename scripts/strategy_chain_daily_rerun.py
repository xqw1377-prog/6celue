from __future__ import annotations

import argparse
import json
from pathlib import Path

import sys
from pathlib import Path as _Path

_ROOT = _Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.strategy_chain import run_strategy_chain, write_strategy_chain_report
from engine.strategy_pack import read_strategy_pack
from engine.v8_strategy import get_v8_mother_definition_dict

DEFAULT_STATE_DIR = _ROOT / "state_live"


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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay-feed-dir", required=True)
    ap.add_argument("--window-start-utc", required=True)
    ap.add_argument("--window-end-utc", required=True)
    ap.add_argument("--out", default="")
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR), help="State dir containing strategy_pack.json and run_env.json")
    ap.add_argument("--strategy-pack", default="", help="Explicit strategy_pack.json path. Default: <state-dir>/strategy_pack.json")
    ap.add_argument("--symbols", default="", help="Comma-separated symbols override. Default: run_env symbols, then V5_ACTIVE_SYMBOLS")
    ap.add_argument("--allow-tiers", default="", help="Override allow_tiers. Default: strategy_pack allow_tiers")
    ap.add_argument("--daily-top-n", type=int, default=-1, help="Override daily_top_n. Default: strategy_pack daily_top_n")
    ap.add_argument("--enable-btc-master-gate", action="store_true")
    ap.add_argument("--disable-btc-master-gate", action="store_true")
    ap.add_argument("--enable-grm", action="store_true")
    ap.add_argument("--disable-grm", action="store_true")
    ap.add_argument("--wallet-balance-usd", type=float, default=0.0)
    ap.add_argument("--default-leverage", type=int, default=0)
    ap.add_argument("--max-notional-usd", type=float, default=0.0)
    ap.add_argument("--warmup-bars", type=int, default=500)
    ap.add_argument("--signal-tier-s-omega", type=float, default=0.0)
    ap.add_argument("--signal-tier-a-omega", type=float, default=0.0)
    ap.add_argument("--no-events", action="store_true")
    ap.add_argument("--no-strict-live-parity", action="store_true")
    args = ap.parse_args()

    state_dir = Path(str(args.state_dir or "").strip() or DEFAULT_STATE_DIR)
    pack_path = Path(str(args.strategy_pack or "").strip()) if str(args.strategy_pack or "").strip() else (state_dir / "strategy_pack.json")
    run_env = _load_json(state_dir / "run_env.json")
    strategy_pack = read_strategy_pack(str(pack_path)) if pack_path.exists() else None

    env_symbols = [s.strip().upper() for s in str(Path if False else __import__('os').environ.get("V5_ACTIVE_SYMBOLS", "")).split(",") if s.strip()]
    cli_symbols = [s.strip().upper() for s in str(args.symbols or "").split(",") if s.strip()]
    state_symbols = [str(s).strip().upper() for s in (run_env.get("symbols") or []) if str(s).strip()]
    symbols = cli_symbols or state_symbols or env_symbols

    pack_allow_tiers = str(getattr(strategy_pack, "allow_tiers", "") or "").strip().upper() if strategy_pack is not None else ""
    allow_tiers = str(args.allow_tiers or "").strip().upper() or pack_allow_tiers or "SA"
    pack_daily_top_n = int(getattr(strategy_pack, "daily_top_n", 0) or 0) if strategy_pack is not None else 0
    daily_top_n = int(args.daily_top_n) if int(args.daily_top_n) >= 0 else int(pack_daily_top_n)
    pack_enable_btc = bool(getattr(strategy_pack, "enable_btc_master_gate", True)) if strategy_pack is not None else True
    pack_enable_grm = bool(getattr(strategy_pack, "enable_grm", True)) if strategy_pack is not None else True
    wallet_balance_usd = float(args.wallet_balance_usd or getattr(strategy_pack, "wallet_balance_usd", 2000.0) or 2000.0)
    default_leverage = int(args.default_leverage or getattr(strategy_pack, "default_leverage", 60) or 60)
    max_notional_usd = float(args.max_notional_usd or getattr(strategy_pack, "max_notional_usd_per_trade", 10.0) or 10.0)
    signal_tier_s_omega = float(args.signal_tier_s_omega or getattr(strategy_pack, "signal_tier_s_omega", 2.0) or 2.0)
    signal_tier_a_omega = float(args.signal_tier_a_omega or getattr(strategy_pack, "signal_tier_a_omega", 1.0) or 1.0)
    strategy_statuses = _load_strategy_statuses(symbols, _ROOT / "config" / "strategies") if symbols else {}
    seed_symbols = sorted([sym for sym, meta in strategy_statuses.items() if str(meta.get("status") or "") == "seed_for_optimization"])

    enable_btc = True
    if args.enable_btc_master_gate:
        enable_btc = True
    elif args.disable_btc_master_gate:
        enable_btc = False
    else:
        enable_btc = bool(pack_enable_btc)

    enable_grm = True
    if args.enable_grm:
        enable_grm = True
    elif args.disable_grm:
        enable_grm = False
    else:
        enable_grm = bool(pack_enable_grm)

    report = run_strategy_chain(
        replay_feed_dir=args.replay_feed_dir,
        window_start_utc=args.window_start_utc,
        window_end_utc=args.window_end_utc,
        warmup_bars=int(args.warmup_bars),
        allow_tiers=allow_tiers,
        daily_top_n=daily_top_n,
        enable_btc_master_gate=bool(enable_btc),
        enable_grm=bool(enable_grm),
        wallet_balance_usd=wallet_balance_usd,
        default_leverage=default_leverage,
        max_notional_usd_per_trade=max_notional_usd,
        signal_tier_s_omega=signal_tier_s_omega,
        signal_tier_a_omega=signal_tier_a_omega,
        emit_events=(not bool(args.no_events)),
        strict_live_parity=(not bool(args.no_strict_live_parity)),
        symbols=symbols or None,
    )

    out = str(args.out or "").strip()
    if not out:
        stamp = Path(args.replay_feed_dir).name
        out = str(Path("docs") / "baselines" / f"strategy_chain_{stamp}.json")
    path = write_strategy_chain_report(report, out)
    print(json.dumps({
        "ok": True,
        "out": path,
        "summary": report.get("summary", {}),
        "v8_mother": get_v8_mother_definition_dict(),
        "strategy_pack_path": str(pack_path) if strategy_pack is not None else "",
        "strategy_pack_id": str(getattr(strategy_pack, "pack_id", "") or "") if strategy_pack is not None else "",
        "symbols": symbols,
        "strategy_statuses": strategy_statuses,
        "seed_symbols": seed_symbols,
        "config": {
            "allow_tiers": allow_tiers,
            "daily_top_n": daily_top_n,
            "enable_btc_master_gate": bool(enable_btc),
            "enable_grm": bool(enable_grm),
            "wallet_balance_usd": wallet_balance_usd,
            "default_leverage": default_leverage,
            "max_notional_usd": max_notional_usd,
            "signal_tier_s_omega": signal_tier_s_omega,
            "signal_tier_a_omega": signal_tier_a_omega,
        },
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
