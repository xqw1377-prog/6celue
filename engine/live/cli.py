"""CLI entry for V5 live trading."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

from dotenv import find_dotenv, load_dotenv

from dashboard.state import STATE_DIR as DASHBOARD_STATE_DIR
from engine.exception_tracker import EXCEPTION_LOG
from exchange.binance_client import BinanceClient
from utils.logger import setup_logging

from engine.live.constants import DEFAULT_LEVERAGE, DEFAULT_SYMBOLS, DAILY_LOSS_LIMIT_PCT, MAX_CONCURRENT_POSITIONS, ROOT
from engine.live.helpers import _env_truthy, _maybe_reset_event_state_on_boot, _reset_history_keep_positions
from engine.live.orchestrator import run_v5_trading_system

logger = logging.getLogger(__name__)

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="V5 Trading System")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Clear local dashboard/trade history state and restart tracking from now",
    )
    parser.add_argument(
        "--reset-history-keep-positions",
        action="store_true",
        help="Clear historical trades/signals/statistics but preserve current position snapshots and balances",
    )
    parser.add_argument(
        "--flatten-all",
        action="store_true",
        help="Cancel all open orders and close all open positions on the exchange before starting (DANGEROUS)",
    )
    parser.add_argument(
        "--flatten-only",
        action="store_true",
        help="With --flatten-all, exit after flattening the exchange account",
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=DEFAULT_SYMBOLS,
        help="Trading symbols (default: curated 24-symbol pool)",
    )
    env_live = str(os.environ.get("LIVE_TRADING", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
    parser.add_argument(
        "--live",
        action="store_true",
        default=env_live,
        help="Enable live trading (default: dry run; or set LIVE_TRADING=true in env)",
    )
    parser.add_argument(
        "--no-backfill",
        action="store_true",
        default=False,
        help="Skip exchange trade history backfill on startup",
    )
    parser.add_argument(
        "--testnet",
        action="store_true",
        help="Use Binance testnet",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Use Binance demo environment (demo-fapi.binance.com, real market data + virtual funds)",
    )
    parser.add_argument(
        "--leverage",
        type=int,
        default=DEFAULT_LEVERAGE,
        help=f"Leverage multiplier (default: {DEFAULT_LEVERAGE})",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Log level (default: INFO)",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Binance API key (or set BINANCE_API_KEY env var)",
    )
    parser.add_argument(
        "--api-secret",
        default="",
        help="Binance API secret (or set BINANCE_API_SECRET env var)",
    )
    parser.add_argument(
        "--max-notional-usd",
        type=float,
        default=None,
        help="Optional max notional per trade in USDT (default: use MAX_NOTIONAL_USD_PER_TRADE; 0 = disabled)",
    )
    parser.add_argument(
        "--risk-usd",
        type=float,
        default=float(os.environ.get("RISK_USD_PER_TRADE", "20") or 20),
        help="Fixed risk per trade in USDT (default: 20; or set RISK_USD_PER_TRADE)",
    )
    return parser.parse_args()


async def _flatten_exchange_account(
    api_key: str,
    api_secret: str,
    testnet: bool,
    *,
    demo: bool = False,
    flatten_all: bool,
    symbols: list[str],
) -> None:
    if not api_key or not api_secret:
        raise RuntimeError("Flatten requires BINANCE_API_KEY and BINANCE_API_SECRET.")

    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet, demo=demo) as client:
        await _flatten_with_claims(
            client,
            DASHBOARD_STATE_DIR,
            symbols=None if flatten_all else list(symbols),
        )


def _open_legs(positions: list[dict[str, Any]], scope: set[str] | None) -> list[tuple[str, str, float]]:
    legs = []
    for p in positions or []:
        sym = str(p.get("symbol", "") or "").upper()
        amt = float(p.get("positionAmt", 0) or 0)
        if abs(amt) <= 1e-12 or (scope is not None and sym not in scope):
            continue
        ps = str(p.get("positionSide", "BOTH") or "BOTH").upper()
        legs.append((sym, ps if ps in {"LONG", "SHORT"} else ("LONG" if amt > 0 else "SHORT"), abs(amt)))
    return legs


async def _flatten_with_claims(
    client: Any,
    state_dir: Path | str,
    *,
    symbols: list[str] | None,
    settle_polls: int = 10,
    poll_s: float = 2.0,
) -> dict[str, Any]:
    """One claimed close per leg; protective orders stay until that symbol is seen flat.

    A leg whose claim is held by an earlier exit is skipped, never sent twice.
    """
    from engine.live.protection_sm import guarded_close

    scope = {str(s).upper() for s in symbols} if symbols else None
    legs = _open_legs(await client.get_positions(), scope)
    out: dict[str, Any] = {"sent": [], "skipped": [], "remaining": [], "cancelled": []}
    if not legs:
        logger.warning("[Flatten] No open positions detected; skipping.")
        return out

    for sym, sd, qty in legs:
        res = await guarded_close(client, state_dir, sym, sd, reason="CLI_FLATTEN", coid="")
        logger.warning("[Flatten] %s %s qty=%s -> %s %s", sym, sd, qty, res.status, res.why)
        (out["sent"] if res.sent or res.status == "UNKNOWN" else out["skipped"]).append((sym, sd, res.status, res.why))

    touched = sorted({sym for sym, _, _ in legs})
    remaining: list[tuple[str, str, float]] = []
    for i in range(max(1, settle_polls)):
        try:
            remaining = _open_legs(await client.get_positions(), set(touched))
        except Exception as e:
            logger.warning("[Flatten] verification get_positions failed: %s", e)
            remaining = [(s, "?", 0.0) for s in touched]
        if not remaining:
            break
        if i + 1 < settle_polls:
            await asyncio.sleep(poll_s)

    still = {sym for sym, _, _ in remaining}
    for sym in touched:
        if sym in still:
            continue
        try:
            await client.cancel_all_orders(sym)
            out["cancelled"].append(sym)
        except Exception as e:
            logger.warning("[Flatten] cancel_all_orders failed for %s: %s", sym, e)
    out["remaining"] = remaining
    if remaining:
        logger.error("[Flatten] Still open (protective orders kept): %s", remaining[:20])
    else:
        logger.warning("[Flatten] Account is flat for requested scope.")
    return out


def _mark_parity_window_state_file(reason: str, *, state_dir: Path | None = None) -> None:
    sdir = Path(state_dir or DASHBOARD_STATE_DIR)
    path = sdir / "state.json"
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        data["parity_window_start_ts"] = float(time.time())
        data["parity_window_reason"] = str(reason or "")[:200]
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception as e:
        logger.warning("[ParityWindow] Failed to persist state.json parity window after %s: %s", reason, e)


def main() -> None:
    # Load environment variables.
    from engine.live.runtime_pin import (
        apply_parity_defaults_if_missing,
        config_pin_enabled,
        restore_pinned_env,
        restore_router_invariants,
        snapshot_pinned_env,
        snapshot_router_invariants,
    )

    pinned_env = snapshot_pinned_env() if config_pin_enabled() else {}
    router_invariants = snapshot_router_invariants()
    # Prefer the nearest .env from the current working directory (common in Windows IDE runs),
    # then fall back to the repository-local .env beside this script.
    env_found = find_dotenv(usecwd=True)
    loaded_env_path: str | None = None
    # override=True：保证仓库 .env 覆盖进程里残留的旧 V5_*（曾导致日亏 3%/Hermes 关漂移）
    if env_found:
        load_dotenv(env_found, override=True)
        loaded_env_path = env_found
    else:
        script_dir = Path(__file__).resolve().parent
        env_candidates = [
            script_dir / ".env",
            script_dir.parent / ".env",
            script_dir.parent / "6celue" / ".env",
        ]
        for env_path in env_candidates:
            if env_path.exists():
                load_dotenv(env_path, override=True)
                loaded_env_path = str(env_path)
                break

    if pinned_env:
        restore_pinned_env(pinned_env)
    restore_router_invariants(router_invariants)
    apply_parity_defaults_if_missing()

    try:
        if loaded_env_path and (str(os.environ.get("BINANCE_API_KEY") or "").strip() or str(os.environ.get("BINANCE_API_SECRET") or "").strip()):
            logger.warning("Security: Binance API keys loaded from %s;建议迁移到系统安全存储/注入，并轮换已暴露密钥", loaded_env_path)
    except Exception as _e:
        EXCEPTION_LOG.record("main.security_key_warning", _e)

    global MAX_CONCURRENT_POSITIONS, DAILY_LOSS_LIMIT_PCT
    try:
        MAX_CONCURRENT_POSITIONS = int(os.environ.get("V5_MAX_CONCURRENT_POSITIONS", str(MAX_CONCURRENT_POSITIONS)) or MAX_CONCURRENT_POSITIONS)
    except Exception:
        MAX_CONCURRENT_POSITIONS = int(MAX_CONCURRENT_POSITIONS or 3)
    try:
        DAILY_LOSS_LIMIT_PCT = float(os.environ.get("V5_DAILY_LOSS_LIMIT_PCT", str(DAILY_LOSS_LIMIT_PCT)) or DAILY_LOSS_LIMIT_PCT)
    except Exception:
        DAILY_LOSS_LIMIT_PCT = float(DAILY_LOSS_LIMIT_PCT or 3.0)

    args = parse_args()
    # Wire CLI flags into env early so orchestrator / client URL selection agree.
    if getattr(args, "demo", False):
        os.environ["V5_DEMO"] = "1"
        os.environ["V5_TESTNET"] = "0"
        args.testnet = False
    elif getattr(args, "testnet", False):
        os.environ["V5_TESTNET"] = "1"
    setup_logging(level=args.log_level, console=True)
    logging.raiseExceptions = False

    import dashboard.state as dashboard_state
    logger.info("Env LIVE_TRADING: %s", os.environ.get("LIVE_TRADING", "<none>"))
    logger.info("Args live: %s", args.live)
    logger.info("Args demo: %s testnet: %s", getattr(args, "demo", False), getattr(args, "testnet", False))
    logger.info("Runtime main: %s", Path(__file__).resolve())
    logger.info("Runtime root: %s", ROOT)
    logger.info("dashboard.state: %s", Path(dashboard_state.__file__).resolve())
    logger.info("dashboard.STATE_DIR: %s", dashboard_state.STATE_DIR)

    if args.reset:
        # Use same STATE_DIR as dashboard/state.py
        from dashboard.state import STATE_DIR as DASHBOARD_STATE_DIR
        reset_paths = [
            DASHBOARD_STATE_DIR / "state.json",
            ROOT / "logs" / "trading_system.log",
            ROOT / "logs" / "main_v5_stdout.log",
            ROOT / "logs" / "main_v5_stderr.log",
            ROOT / "shared" / "vault" / "stargold" / "diagnostics.log",
        ]
        logger.error("[BOOT] --reset must not delete event_state.json; file is preserved")
        for p in reset_paths:
            try:
                if p.exists():
                    p.unlink()
            except Exception as e:
                logger.warning("Reset cleanup failed for %s: %s", p, e)

    if args.reset_history_keep_positions:
        try:
            _reset_history_keep_positions()
        except Exception as e:
            logger.error("History reset failed: %s", e)
            raise

    logger.info("Dotenv loaded: %s", loaded_env_path or "<none>")
    try:
        allow_proxy = _env_truthy("V5_ALLOW_PROXY", "0")
        if not allow_proxy:
            os.environ["BINANCE_TRUST_ENV"] = "0"
            os.environ["HTTP_PROXY"] = ""
            os.environ["HTTPS_PROXY"] = ""
            os.environ["ALL_PROXY"] = ""
            if not os.environ.get("NO_PROXY"):
                os.environ["NO_PROXY"] = "*"
    except Exception as _e:
        EXCEPTION_LOG.record("main.no_proxy_setup", _e)
    logger.info(
        "Proxy env: HTTP_PROXY=%s HTTPS_PROXY=%s",
        "set" if os.environ.get("HTTP_PROXY") else "<none>",
        "set" if os.environ.get("HTTPS_PROXY") else "<none>",
    )

    if not args.api_key:
        if getattr(args, "demo", False):
            args.api_key = (
                os.environ.get("BINANCE_DEMO_API_KEY", "")
                or os.environ.get("BINANCE_API_KEY", "")
            )
        elif args.testnet:
            args.api_key = os.environ.get("BINANCE_TESTNET_API_KEY", "") or os.environ.get(
                "BINANCE_API_KEY", ""
            )
        else:
            args.api_key = os.environ.get("BINANCE_API_KEY", "")
    if not args.api_secret:
        if getattr(args, "demo", False):
            args.api_secret = (
                os.environ.get("BINANCE_DEMO_API_SECRET", "")
                or os.environ.get("BINANCE_API_SECRET", "")
            )
        elif args.testnet:
            args.api_secret = os.environ.get(
                "BINANCE_TESTNET_API_SECRET", ""
            ) or os.environ.get("BINANCE_API_SECRET", "")
        else:
            args.api_secret = os.environ.get("BINANCE_API_SECRET", "")

    try:
        if allow_proxy and (not os.environ.get("HTTPS_PROXY")) and os.environ.get("HTTP_PROXY"):
            os.environ["HTTPS_PROXY"] = str(os.environ.get("HTTP_PROXY") or "")
            logger.warning("HTTPS_PROXY was missing; mirrored from HTTP_PROXY for Binance HTTPS connectivity.")
        elif (not os.environ.get("HTTPS_PROXY")) and os.environ.get("HTTP_PROXY"):
            logger.warning("HTTPS_PROXY is not set (HTTP_PROXY is set). HTTPS requests may not use the proxy.")
    except Exception as _e:
        EXCEPTION_LOG.record("main.proxy_env_mirror", _e)

    logger.info("API key loaded: %s", "yes" if args.api_key else "no")
    logger.info("API secret loaded: %s", "yes" if args.api_secret else "no")

    leverage_cap = 60
    if int(args.leverage or 0) <= 0:
        args.leverage = leverage_cap
    elif int(args.leverage) > leverage_cap:
        logger.warning("Capping leverage from %dx to %dx", int(args.leverage), leverage_cap)
        args.leverage = leverage_cap

    if args.max_notional_usd is None:
        try:
            args.max_notional_usd = float(os.environ.get("MAX_NOTIONAL_USD_PER_TRADE", "0") or 0.0)
        except Exception:
            args.max_notional_usd = 0.0
    if float(args.max_notional_usd or 0.0) <= 0:
        args.max_notional_usd = 0.0
    try:
        os.environ["MAX_NOTIONAL_USD_PER_TRADE"] = str(float(args.max_notional_usd or 0.0))
    except Exception:
        pass

    risk_cap = 20.0
    if float(args.risk_usd or 0.0) <= 0:
        args.risk_usd = risk_cap
    elif float(args.risk_usd) > risk_cap:
        logger.warning("Capping risk_usd from $%.2f to $%.2f", float(args.risk_usd), risk_cap)
        args.risk_usd = risk_cap

    dry_run = not args.live
    if not dry_run and (not args.api_key or not args.api_secret):
        logger.error(
            "Live trading requires BINANCE_API_KEY and BINANCE_API_SECRET."
        )
        sys.exit(1)

    from engine.live.instance_lock import acquire_or_exit
    acquire_or_exit(
        api_key=str(args.api_key or ""),
        demo=bool(getattr(args, "demo", False)),
        testnet=bool(args.testnet),
        dry_run=bool(dry_run),
    )

    (ROOT / "data").mkdir(exist_ok=True)

    loop = asyncio.new_event_loop()

    def shutdown_handler(sig: int, frame: Any) -> None:
        logger.info("Received signal %s, shutting down...", sig)
        for task in asyncio.all_tasks(loop):
            task.cancel()

    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)

    try:
        if args.flatten_all:
            asyncio.run(
                _flatten_exchange_account(
                    api_key=args.api_key,
                    api_secret=args.api_secret,
                    testnet=args.testnet,
                    demo=bool(getattr(args, "demo", False)),
                    flatten_all=True,
                    symbols=args.symbols,
                )
            )
            _mark_parity_window_state_file("flatten_all")
            if args.flatten_only:
                return
        loop.run_until_complete(
            run_v5_trading_system(
                symbols=args.symbols,
                api_key=args.api_key,
                api_secret=args.api_secret,
                dry_run=dry_run,
                testnet=args.testnet,
                leverage=args.leverage,
                max_notional_usd=args.max_notional_usd,
                risk_usd=args.risk_usd,
                no_backfill=args.no_backfill,
            )
        )
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt, exiting...")
    finally:
        loop.close()


if __name__ == "__main__":
    main()
