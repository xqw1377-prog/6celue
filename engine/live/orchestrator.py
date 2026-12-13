"""Live trading system orchestrator."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse

import polars as pl
import dashboard.state as dash_state
from dashboard.state import AccountBalance, ExchangePosition, StateWriter, read_event_state, verify_state_stability
from dashboard.state import STATE_DIR as DASHBOARD_STATE_DIR
from engine.config_resolver import apply_live_runtime, resolve_live_runtime
from engine.exception_tracker import EXCEPTION_LOG
from engine.global_risk_manager import CoinPosition, get_global_risk_manager, init_global_risk_manager
from exchange.binance_client import BinanceClient
from exchange.kline_parse import parse_usdm_rest_kline
from exchange.binance_ws import FUTURES_WS_URL, TESTNET_WS_URL, MultiStreamManager

from engine.run_env_snapshot import history_klines_limit
from engine.live.agent import V5TradingAgent
from engine.live.bootstrap import (
    _append_jsonl,
    _get_strategy_paths_cached,
    _load_strategy_paths,
    build_v5_trader,
    load_strategy_pack_for_live,
)
from engine.live.constants import (
    DEFAULT_LEVERAGE,
    DISABLE_TRADECHAIN_RISK,
    HEARTBEAT_INTERVAL_S,
    LIVE_ENABLE_GRM,
    LIVE_GRM_LEVERAGE_CAP,
    LIVE_GRM_NOTIONAL_CAP_USD,
    MAX_CONCURRENT_POSITIONS,
    PURE_EXECUTOR_MODE,
    ROOT,
    STRATEGY_PARITY_MODE,
    _ACTIVE_SYMBOLS,
    _DISABLED_SYMBOLS,
    _ROOT,
)
from engine.live.event_state import apply_event_state
from engine.live.helpers import (
    _backfill_trade_history_from_exchange,
    _maybe_reset_event_state_on_boot,
    mark_balance_sync_failed,
)
from engine.live.heartbeat import v5_heartbeat_loop
from engine.live.kline_warmup import (
    apply_merged_klines_to_agent,
    drop_coverage_hole_if_windows_ok,
    merge_klines_by_ts,
    rebuild_htf_from_klines,
    rest_fill_all_gaps,
    rest_refresh_stale_local_klines,
    windows_complete,
)
from engine.orthogonal.coverage import apply_startup_warmup_result, evaluate_startup_warmup, validate_required_windows
from engine.orthogonal.btc_quality import BAR_3M_MS
from engine.orthogonal.constants import BTC_Q_READY, COVERAGE_RULE_VERSION, is_btc_symbol
from engine.run_env_snapshot import enrich_run_env_boot_metadata, merge_extra_run_env_keys
from engine.live.restricted_boot import enforce_restricted_boot

logger = logging.getLogger(__name__)


def _warmup_inputs_from_agents(agents: dict, last_btc_ts: int) -> tuple[dict[str, bool], dict[str, bool], dict[str, int]]:
    """Build warmup windows. Shared BTC clock avoids stale parquet tip spread."""
    coin_ok: dict[str, bool] = {}
    htf_ok: dict[str, bool] = {}
    marks: dict[str, int] = {}
    clock = int(last_btc_ts or 0)
    for _sym, _ag in (agents or {}).items():
        su = str(_sym).upper()
        try:
            htf_ok[su] = bool(_ag.trader._htf.snapshot().ready)
        except Exception:
            htf_ok[su] = False
        if is_btc_symbol(su):
            continue
        kl = list(getattr(_ag, "_init_klines_3m", None) or [])
        ok, r4, _r8 = validate_required_windows(kl)
        coin_ok[su] = bool(ok)
        tip = int(getattr(r4, "latest_completed_ts", 0) or 0)
        marks[su] = clock if clock > 0 else tip
    if clock > 0:
        marks["BTCUSDT"] = clock
    return coin_ok, htf_ok, marks


def _fetch_public_klines_sync(
    symbol: str,
    *,
    interval: str = "3m",
    limit: int = 2,
    timeout_s: float = 8.0,
    testnet: bool = False,
    start_ms: int | None = None,
    end_ms: int | None = None,
) -> list[dict[str, Any]]:
    """Fetch public klines via stdlib HTTP to avoid long-running aiohttp poll stalls."""
    remaining = BinanceClient.rate_limit_cooldown_remaining_s()
    if remaining > 0:
        raise RuntimeError(f"RATE_LIMIT_COOLDOWN(remaining_s={remaining:.1f})")
    base_url = "https://testnet.binancefuture.com" if bool(testnet) else "https://fapi.binance.com"
    q: dict[str, Any] = {
        "symbol": str(symbol).upper().strip(),
        "interval": str(interval),
        "limit": int(limit),
    }
    if start_ms is not None:
        q["startTime"] = int(start_ms)
    if end_ms is not None:
        q["endTime"] = int(end_ms)
    params = urlencode(q)
    url = f"{base_url}/fapi/v1/klines?{params}"
    # Force direct access for market-data polling so a broken local proxy cannot freeze live bars.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with opener.open(req, timeout=max(2.0, float(timeout_s))) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        if int(getattr(exc, "code", 0) or 0) in {418, 429}:
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                body = str(exc)
            BinanceClient._note_rate_limit(int(exc.code), body)
        raise
    data = json.loads(raw)
    if not isinstance(data, list):
        return []
    rows: list[dict[str, Any]] = []
    for k in data:
        parsed = parse_usdm_rest_kline(k)
        if parsed is not None:
            rows.append(parsed)
    return rows


def _closed_kline_from_tail(kl: list[dict[str, Any]] | None, *, now_ms: int) -> dict[str, Any] | None:
    """Latest fully closed kline from a REST tail page (skip the forming bar)."""
    for k in reversed(list(kl or [])):
        try:
            ct1 = int((k or {}).get("close_time", 0) or 0)
        except (TypeError, ValueError):
            ct1 = 0
        if ct1 > 0 and ct1 <= (int(now_ms) - 1000):
            return dict(k)
    return None


class _PublicRangeKlineClient:
    """Async adapter so rest_fill_all_gaps can page public REST by start/end."""

    def __init__(self, *, testnet: bool, timeout_s: float) -> None:
        self._testnet = bool(testnet)
        self._timeout_s = float(timeout_s)

    async def get_klines(
        self,
        symbol: str,
        interval: str = "3m",
        limit: int = 500,
        startTime: int | None = None,
        endTime: int | None = None,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            _fetch_public_klines_sync,
            symbol,
            interval=interval,
            limit=limit,
            timeout_s=self._timeout_s,
            testnet=self._testnet,
            start_ms=startTime,
            end_ms=endTime,
        )


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    """Safely read and parse a JSON file, returning None on failure."""
    try:
        if path.exists():
            from engine.json_io import load_json

            raw = load_json(path)
            if isinstance(raw, dict):
                return raw
        return None
    except Exception:
        return None


def _verify_runtime_consistency(state_dir: Path, symbols: list[str]) -> list[str]:
    """Verify consistency between open_allow_symbols.json, strategy_paths.json, and run_env.json.

    Authority model:
    - open_allow_symbols.json defines who may open (if present)
    - strategy_paths.json is a catalog (superset of allow is OK)
    - startup ``symbols`` should cover the allowlist
    - run_env.json is a last-start snapshot; drift vs current startup is a warning

    Returns a list of issue descriptions (empty = all consistent).
    """
    issues: list[str] = []
    startup = {str(s).upper().strip() for s in (symbols or []) if str(s).strip()}

    # 1. strategy_paths.json: all referenced paths must exist
    sp = _read_json_safe(state_dir / "strategy_paths.json")
    paths_dict: dict[str, str] = {}
    if sp:
        if isinstance(sp.get("paths"), dict):
            paths_dict = {str(k).upper().strip(): str(v) for k, v in sp["paths"].items() if k and v}
        elif all(isinstance(v, str) for v in sp.values()):
            paths_dict = {str(k).upper().strip(): str(v) for k, v in sp.items() if k and v}
        for sym, path_str in paths_dict.items():
            if not Path(path_str).exists():
                issues.append(f"strategy_paths.json: {sym} -> {path_str} not found")

    # 2. open_allow_symbols.json: allowed symbols must have strategy paths + be in startup
    oas = _read_json_safe(state_dir / "open_allow_symbols.json")
    allowed: set[str] = set()
    if oas:
        for key in ("symbols", "allow_symbols"):
            raw = oas.get(key, [])
            if isinstance(raw, list):
                allowed.update(str(s).upper().strip() for s in raw if s)
        if allowed and paths_dict:
            missing_paths = allowed - set(paths_dict.keys())
            if missing_paths:
                issues.append(f"open_allow_symbols: {sorted(missing_paths)} not in strategy_paths.json")
        if allowed and startup:
            missing_startup = allowed - startup
            if missing_startup:
                issues.append(
                    f"open_allow_symbols: {sorted(missing_startup)} allowed but not in startup symbols "
                    f"(cannot open these)"
                )
            gated = startup - allowed
            if gated:
                issues.append(
                    f"startup has {len(gated)} open-gated symbol(s) not in allowlist: {sorted(gated)} "
                    f"(agents idle unless already in position)"
                )

    # 3. run_env.json: fingerprint should match current startup set (best-effort)
    re = _read_json_safe(state_dir / "run_env.json")
    if re:
        stored_symbols = {str(s).upper().strip() for s in re.get("symbols", []) if s}
        if stored_symbols and startup and stored_symbols != startup:
            diff_added = startup - stored_symbols
            diff_removed = stored_symbols - startup
            parts = []
            if diff_added:
                parts.append(f"+{sorted(diff_added)}")
            if diff_removed:
                parts.append(f"-{sorted(diff_removed)}")
            issues.append(f"run_env.json symbol mismatch vs startup: {', '.join(parts)}")

    return issues


def _write_run_env_snapshot(state_dir: Path, run_env: dict[str, Any]) -> tuple[Path, Path]:
    """Persist the latest run_env plus one archived snapshot."""
    from engine.json_io import dump_json

    run_env_path = state_dir / "run_env.json"
    dump_json(run_env_path, run_env)
    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    arc_dir = state_dir / "run_env_archive"
    arc_dir.mkdir(parents=True, exist_ok=True)
    archive_path = arc_dir / f"run_env_{stamp}.json"
    dump_json(archive_path, run_env)
    return run_env_path, archive_path



async def run_v5_trading_system(
    symbols: list[str],
    api_key: str,
    api_secret: str,
    dry_run: bool = True,
    testnet: bool = False,
    leverage: int = DEFAULT_LEVERAGE,
    max_notional_usd: float = 0.0,
    risk_usd: float = 20.0,
    no_backfill: bool = False,
) -> None:
    """Main V5 trading loop."""
    strategy_pack = load_strategy_pack_for_live()
    global LIVE_ENABLE_GRM, LIVE_GRM_NOTIONAL_CAP_USD, LIVE_GRM_LEVERAGE_CAP

    bootstrap = resolve_live_runtime(
        cli_leverage=leverage,
        cli_max_notional_usd=max_notional_usd,
        cli_risk_usd=risk_usd,
        strategy_pack=strategy_pack,
        symbols=symbols,
        max_concurrent_positions=MAX_CONCURRENT_POSITIONS,
        default_leverage_cap=DEFAULT_LEVERAGE,
    )
    apply_live_runtime(bootstrap)
    # Tradechain is permanently frozen as a pure executor of strategy-chain output.
    constitution_mode = True
    if constitution_mode:
        LIVE_ENABLE_GRM = False
        LIVE_GRM_NOTIONAL_CAP_USD = 0.0
        LIVE_GRM_LEVERAGE_CAP = 0
    else:
        LIVE_ENABLE_GRM = bool(bootstrap.live_enable_grm)
        LIVE_GRM_NOTIONAL_CAP_USD = float(bootstrap.live_grm_notional_cap_usd or 0.0)
        LIVE_GRM_LEVERAGE_CAP = int(bootstrap.live_grm_leverage_cap or 0)
    leverage = int(bootstrap.leverage)
    max_notional_usd = float(bootstrap.max_notional_usd or 0.0)
    risk_usd = float(bootstrap.risk_usd or 20.0)
    logger.debug("Resolved live config sources: %s", bootstrap.sources)
    if constitution_mode:
        logger.info("Tradechain constitution mode active: strategy parity + pure executor + tradechain risk disabled")

    if strategy_pack is not None and LIVE_ENABLE_GRM:
        logger.info("V5_GRM_TOTAL_SLOTS env(raw): %s", os.environ.get("V5_GRM_TOTAL_SLOTS", "<none>"))
        try:
            grm = init_global_risk_manager(total_slots=int(bootstrap.grm_total_slots))
        except Exception as _e:
            EXCEPTION_LOG.record("main.run_v5_init_grm", _e)
            grm = get_global_risk_manager()
        try:
            if float(bootstrap.grm_wallet_balance_usd or 0.0) > 0:
                grm.update_wallet_balance(float(bootstrap.grm_wallet_balance_usd))
        except Exception as _e:
            EXCEPTION_LOG.record("main.run_v5_grm_wallet_balance", _e)
    logger.info("=" * 60)
    logger.info("V5 TRADING SYSTEM - FULL V5LIVETRADER INTEGRATION")
    logger.info("=" * 60)
    # Symbol Confidence 加载 (独立于 GRM/constitution mode, 始终生效)
    # 来源: scripts/validation/symbol_confidence.py → outputs/symbol_confidence_*/risk_weight.json
    try:
        from pathlib import Path as _P
        import json as _json
        _conf_root = _P(os.environ.get("V5_SYMBOL_CONFIDENCE_DIR", "") or "").resolve() if os.environ.get("V5_SYMBOL_CONFIDENCE_DIR") else None
        if _conf_root is None:
            _out_base = _P(__file__).resolve().parents[2] / "outputs"
            _dirs = sorted(_out_base.glob("symbol_confidence_*")) if _out_base.is_dir() else []
            if _dirs:
                _conf_root = _dirs[-1]
        if _conf_root and (_conf_root / "risk_weight.json").exists():
            _data = _json.loads((_conf_root / "risk_weight.json").read_text(encoding="utf-8"))
            _rw = _data.get("risk_weight", {})
            if _rw:
                from engine.global_risk_manager import get_global_risk_manager as _get_grm
                _get_grm().load_symbol_confidence(_rw)
                logger.info("V5 Symbol Confidence loaded: %d symbols (constitution-independent)", len(_rw))
    except Exception as _e:
        EXCEPTION_LOG.record("main.run_v5_symbol_confidence_load", _e)
        logger.warning("Symbol Confidence load skipped: %s", _e)
    logger.info("Symbols: %s", ", ".join(symbols))
    # Log whitelist/blacklist configuration
    if _ACTIVE_SYMBOLS:
        logger.info("Symbol filter: WHITELIST mode (V5_ACTIVE_SYMBOLS)")
    elif _DISABLED_SYMBOLS:
        logger.info("Symbol filter: BLACKLIST mode (V5_DISABLED_SYMBOLS)")
    logger.info("Mode: %s", "DRY RUN" if dry_run else "LIVE TRADING")
    logger.info("Testnet: %s", testnet)
    if LIVE_ENABLE_GRM:
        logger.info("Leverage: DYNAMIC (GRM tier-based)")
    else:
        logger.info("Leverage: %dx", leverage)
    if strategy_pack is not None:
        logger.info("StrategyPack: %s", getattr(strategy_pack, "pack_id", ""))
        logger.info(
            "StrategyPack tiers: S>=%.4f A>=%.4f",
            float(getattr(strategy_pack, "signal_tier_s_omega", 0.0) or 0.0),
            float(getattr(strategy_pack, "signal_tier_a_omega", 0.0) or 0.0),
        )
    if LIVE_ENABLE_GRM:
        if float(LIVE_GRM_NOTIONAL_CAP_USD or 0.0) > 0:
            logger.info("Notional per trade: DYNAMIC (GRM), hard_cap=$%.2f", float(LIVE_GRM_NOTIONAL_CAP_USD))
        else:
            logger.info("Notional per trade: DYNAMIC (GRM), hard_cap=DISABLED")
    else:
        if float(max_notional_usd or 0.0) > 0:
            logger.info("Max notional per trade: $%.2f", max_notional_usd)
        else:
            logger.info("Max notional per trade: DISABLED")
    logger.info("Risk per trade: $%.2f", risk_usd)
    logger.info("Signal tiers: S>=%.4f A>=%.4f",
        float(os.environ.get("SIGNAL_TIER_S_OMEGA", 0.0) or 0.0),
        float(os.environ.get("SIGNAL_TIER_A_OMEGA", 0.0) or 0.0),
    )
    logger.info("=" * 60)

    from engine.live.instance_lock import acquire_or_exit
    _demo_lock = str(os.environ.get("V5_DEMO", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
    acquire_or_exit(api_key=api_key, demo=_demo_lock, testnet=bool(testnet), dry_run=bool(dry_run))

    # Initialize Binance client
    # demo 模式: 下单走 demo-fapi; 3m klines 必须走 fapi.binance.com (demo-fapi 行情量纲是 testnet)
    _demo = str(os.environ.get("V5_DEMO", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
    if _demo:
        testnet = False  # demo 和 testnet 互斥, demo 优先
        logger.info("Demo environment: demo-fapi.binance.com (real market data + virtual funds)")
    client = BinanceClient(
        api_key=api_key,
        api_secret=api_secret,
        testnet=testnet,
        demo=_demo,
    )

    # Initialize dashboard state writer
    state_writer = StateWriter()
    logger.info("[State] Using state directory: %s", getattr(state_writer, "_dir", "<unknown>"))
    try:
        _boot_state_dir = Path(getattr(state_writer, "_dir", None) or DASHBOARD_STATE_DIR)
        enforce_restricted_boot(state_dir=_boot_state_dir, state_writer=state_writer)
    except RuntimeError:
        raise
    except Exception as _e:
        EXCEPTION_LOG.record("main.run_v5_restricted_boot", _e)
    try:
        from engine.live.disk_gc import run_disk_gc

        run_disk_gc(Path(getattr(state_writer, "_dir", None) or DASHBOARD_STATE_DIR), force=True)
    except Exception as _e:
        EXCEPTION_LOG.record("main.startup_disk_gc", _e)
    try:
        from engine.live.boot_governance import (
            BootEventStateError,
            assert_p0a_trend_hold_on_boot,
            restore_event_state_on_boot,
        )

        _boot_es_dir = Path(getattr(state_writer, "_dir", None) or DASHBOARD_STATE_DIR)
        restore_event_state_on_boot(state_dir=_boot_es_dir, state_writer=state_writer)
        assert_p0a_trend_hold_on_boot()
        logger.info("[BOOT] OpenPermission shadow oracle armed; authority_cutover=false")
    except BootEventStateError:
        raise
    except Exception as _e:
        EXCEPTION_LOG.record("main.run_v5_restore_event_state", _e)
        raise
    try:
        _maybe_reset_event_state_on_boot(state_dir=Path(getattr(state_writer, "_dir", None) or DASHBOARD_STATE_DIR))
    except Exception as _e:
        EXCEPTION_LOG.record("main.run_v5_reset_event_state", _e)
    try:
        state_writer.flush()
    except Exception as _e:
        EXCEPTION_LOG.record("main.run_v5_flush_startup", _e)
    try:
        _startup_hb_sec = float(os.environ.get("V5_STARTUP_HEARTBEAT_SEC", "600") or 600)
    except Exception:
        _startup_hb_sec = 600.0
    try:
        _startup_hb_interval = float(os.environ.get("V5_STARTUP_HEARTBEAT_INTERVAL_S", "8") or 8)
    except Exception:
        _startup_hb_interval = 30.0
    if _startup_hb_sec > 0:
        _startup_hb_deadline = time.time() + float(_startup_hb_sec)
        logger.info(
            "[State] Startup heartbeat flush enabled: interval=%.0fs duration=%.0fs",
            float(_startup_hb_interval),
            float(_startup_hb_sec),
        )

        def _startup_flush_heartbeat() -> None:
            while time.time() < _startup_hb_deadline:
                try:
                    try:
                        es0 = read_event_state(state_dir=getattr(state_writer, "_dir", None) or None)
                        if es0 is not None and getattr(state_writer, "_state", None) is not None:
                            state_writer._state.event_state = es0
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.run_v5_startup_hb_event_state", _e)
                    state_writer.flush()
                except Exception as _e:
                    EXCEPTION_LOG.record("main.run_v5_startup_hb_flush", _e)
                time.sleep(max(5.0, float(_startup_hb_interval)))

        threading.Thread(target=_startup_flush_heartbeat, daemon=True).start()

    # Build agents (one per symbol)
    agents: dict[str, V5TradingAgent] = {}
    last_exchange_backfill_ts = 0.0
    exchange_backfill_cooldown_s = 600.0
    orphan_only_symbols: set[str] = set()

    async with client:
        balance_client: BinanceClient | None = None
        market_data_client: BinanceClient | None = None
        try:
            market_data_client = BinanceClient(
                api_key=api_key,
                api_secret=api_secret,
                testnet=testnet,
                demo=_demo,
            )
            await market_data_client.__aenter__()
        except Exception as e:
            logger.warning("[MarketDataClient] init failed: %s", e)
            market_data_client = None
        if bool(api_key and api_secret):
            # Read-only balance client: enabled in dry-run too so dashboard matches Binance.
            try:
                balance_client = BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet, demo=_demo)
                await balance_client.__aenter__()
            except Exception as e:
                logger.warning("[BalanceClient] init failed: %s", e)
                balance_client = None
        if balance_client:
            try:
                try:
                    tmo = float(os.environ.get("ACCOUNT_TIMEOUT_S", "8") or 8)
                except Exception:
                    tmo = 8.0
                tmo = max(2.0, float(tmo))
                info0 = await asyncio.wait_for(balance_client.get_account_info(), timeout=tmo)
                if isinstance(info0, dict) and info0:
                    wb = float(info0.get("totalWalletBalance", 0) or 0.0)
                    try:
                        if float(getattr(state_writer._state.balance, "initial_balance", 0.0) or 0.0) <= 0.0 and wb > 0.0:
                            state_writer._state.balance.initial_balance = float(wb)
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.run_v5_startup_balance", _e)
                    state_writer._state.balance = AccountBalance(
                        total_balance=float(wb),
                        available_balance=float(info0.get("availableBalance", 0) or 0.0),
                        margin_used=float(info0.get("totalInitialMargin", 0) or 0.0),
                        unrealized_pnl=float(info0.get("totalUnrealizedProfit", 0) or 0.0),
                        margin_ratio=float(info0.get("totalMaintMargin", 0) or 0.0)
                        / float(info0.get("totalMarginBalance", 1) or 1),
                        initial_balance=float(getattr(state_writer._state.balance, "initial_balance", 0.0) or 0.0),
                        timestamp=float(time.time()),
                        sync_ok=True,
                        sync_error="",
                    )
                    state_writer.flush()
                    logger.info("  [Balance] initial sync total=$%.2f avail=$%.2f upnl=$%.2f", float(state_writer._state.balance.total_balance), float(state_writer._state.balance.available_balance), float(state_writer._state.balance.unrealized_pnl))
            except Exception as e:
                logger.warning("  [Balance] initial sync skipped: %s", repr(e) or type(e).__name__)
                try:
                    state_writer._state.balance = mark_balance_sync_failed(
                        state_writer._state.balance, str(e)
                    )
                    state_writer.flush()
                except Exception as _e:
                    EXCEPTION_LOG.record("main.run_v5_startup_balance_fail_mark", _e)
        _startup_position_book_known = False
        _startup_position_rows: dict[str, dict[str, Any]] = {}
        try:
            auto_adopt = str(os.environ.get("V5_AUTO_ADOPT_EXCHANGE_POSITIONS", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}
            if auto_adopt and (not dry_run) and bool(api_key and api_secret):
                try:
                    tmo = float(os.environ.get("V5_STARTUP_POSITIONS_TIMEOUT_SEC", "30") or 30)
                except Exception:
                    tmo = 30.0
                if tmo <= 0:
                    tmo = 30.0
                from engine.live.position_caps import (
                    live_universe_symbols,
                    normalize_exchange_position_row,
                    positions_from_account_info,
                )
                _adopt_syms = live_universe_symbols(symbols)
                if not _adopt_syms:
                    raise RuntimeError("startup_positions_empty_universe")
                _uni = set(_adopt_syms)
                poss: list[dict[str, Any]] | None = None
                try:
                    info = await asyncio.wait_for(client.get_account_info(), timeout=max(tmo, 20.0))
                    rows = positions_from_account_info(info)
                    if isinstance(rows, list):
                        poss = []
                        for raw in rows:
                            if not isinstance(raw, dict):
                                continue
                            n = normalize_exchange_position_row(raw)
                            sym = str(n.get("symbol") or "").upper().strip()
                            if sym not in _uni:
                                continue
                            if abs(float(n.get("positionAmt") or 0.0)) <= 1e-12:
                                continue
                            poss.append(raw)
                        logger.info("[StartupAdopt] account positions n_open=%d", len(poss))
                except Exception as _e_acct:
                    logger.warning("[StartupAdopt] account snapshot skipped: %s", type(_e_acct).__name__)
                if poss is None:
                    poss = await asyncio.wait_for(client.get_positions(symbols=_adopt_syms), timeout=tmo)
                if isinstance(poss, list):
                    _startup_position_book_known = True
                    for raw in poss:
                        if not isinstance(raw, dict):
                            continue
                        sym0 = str(raw.get("symbol") or "").upper().strip()
                        if sym0:
                            _startup_position_rows[sym0] = raw
                try:
                    from engine.live.position_caps import normalize_exchange_position_row
                    mapped: dict[str, ExchangePosition] = {}
                    for raw in (poss or []):
                        n = normalize_exchange_position_row(raw)
                        amt = float(n.get("positionAmt") or 0.0)
                        sym = str(n.get("symbol") or "")
                        if not sym or abs(amt) <= 1e-12:
                            continue
                        mapped[sym] = ExchangePosition(
                            symbol=sym,
                            side=("BUY" if amt > 0 else "SELL"),
                            quantity=abs(amt),
                            entry_price=float(n.get("entryPrice") or 0.0),
                            unrealized_pnl=float(n.get("unRealizedProfit") or 0.0),
                            leverage=int(float(n.get("leverage") or 0.0)),
                            margin_type=str(n.get("marginType") or ""),
                            isolated_margin=float(n.get("isolatedMargin") or 0.0),
                            mark_price=float(n.get("markPrice") or 0.0),
                            liquidation_price=float(n.get("liquidationPrice") or 0.0),
                            update_time=float(n.get("updateTime") or 0.0),
                        )
                    state_writer._state.exchange_positions = mapped
                except Exception as _e:
                    EXCEPTION_LOG.record("main.run_v5_startup_exchange_positions", _e)
                extra: list[str] = []
                for p in (poss or []):
                    try:
                        amt = float(p.get("positionAmt", 0) or 0.0)
                    except Exception:
                        amt = 0.0
                    if abs(amt) <= 1e-12:
                        continue
                    sym = str(p.get("symbol") or "").upper().strip()
                    if sym:
                        extra.append(sym)
                if extra:
                    base = [str(s).upper().strip() for s in (symbols or []) if str(s).strip()]
                    merged: list[str] = []
                    seen: set[str] = set()
                    for s in base + extra:
                        if not s:
                            continue
                        if s in seen:
                            continue
                        seen.add(s)
                        merged.append(s)
                    add_syms = [s for s in merged if s not in set(base)]
                    if add_syms:
                        logger.warning("Auto-adopted exchange open positions into symbols: %s", ", ".join(add_syms))
                    symbols = merged
        except Exception as e:
            logger.warning("Auto-adopt exchange positions failed: %s", repr(e) or type(e).__name__)

        try:
            if LIVE_ENABLE_GRM:
                syms0 = [str(s).upper().strip() for s in (symbols or []) if str(s).strip()]
                syms0 = [s for s in syms0 if s != "BTCUSDT"]
                slots = 0
                try:
                    slots = int(float(os.environ.get("V5_GRM_TOTAL_SLOTS", "0") or 0))
                except Exception:
                    slots = 0
                if slots <= 0:
                    slots = int(MAX_CONCURRENT_POSITIONS) if int(MAX_CONCURRENT_POSITIONS or 0) > 0 else int(len(syms0) or 24)
                    os.environ["V5_GRM_TOTAL_SLOTS"] = str(int(slots))
                try:
                    get_global_risk_manager().set_total_slots(int(slots))
                except Exception as _e:
                    EXCEPTION_LOG.record("main.run_v5_startup_grm_slots", _e)
        except Exception as _e2:
            EXCEPTION_LOG.record("main.run_v5_startup_positions_outer", _e2)

        state_dir = Path(getattr(state_writer, "_dir", ROOT / "state_live"))

        # ── Runtime consistency check ──
        try:
            consistency_issues = _verify_runtime_consistency(state_dir, symbols)
            if consistency_issues:
                logger.warning("[RuntimeConsistency] %d issue(s) detected:", len(consistency_issues))
                for ci in consistency_issues:
                    logger.warning("  ⚠  %s", ci)
                fatal = str(os.environ.get("V5_RUNTIME_CONSISTENCY_FATAL", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
                if fatal:
                    raise RuntimeError(f"Runtime consistency check failed: {consistency_issues}")
            else:
                logger.info("[RuntimeConsistency] ✅ strategy_paths.json / open_allow_symbols.json / run_env.json consistent")
        except Exception as _e:
            if isinstance(_e, RuntimeError):
                raise
            EXCEPTION_LOG.record("main.run_v5_runtime_consistency", _e)
        # ── End consistency check ──

        run_env: dict[str, Any] = {}
        pack_id = str(getattr(strategy_pack, "pack_id", "") or "") if strategy_pack is not None else ""
        git_sha = str(getattr(strategy_pack, "git_sha", "") or "") if strategy_pack is not None else ""
        if (not pack_id) and (not git_sha):
            try:
                sp_raw = json.loads((state_dir / "strategy_pack.json").read_text(encoding="utf-8"))
                pack_id = str(sp_raw.get("pack_id") or "")
                git_sha = str(sp_raw.get("git_sha") or "")
            except Exception as _e:
                EXCEPTION_LOG.record("main.run_v5_git_sha", _e)
        try:
            run_env = {
                "generated_at": time.time(),
                "timestamp": time.time(),
                "dry_run": bool(dry_run),
                "exchange": "binance",
                "testnet": bool(testnet),
                "margin_mode": "isolated",
                "fee_rate": 0.0,
                "slippage": 0.0,
                "catalog_id": pack_id,
                "param_hash": "",
                "last_opt": 0.0,
                "runtime_version": git_sha,
                "leverage": int(leverage),
                "max_notional_usd": float(max_notional_usd or 0.0),
                "risk_usd": float(risk_usd or 0.0),
                "symbols": [str(s).upper().strip() for s in symbols],
            }
            keys = [
                "DISABLE_NEW_OPENS",
                "DISABLE_NEW_OPENS_SYMBOLS",
                "OPEN_ALLOW_TIERS",
                "BTC_MASTER_ONLY",
                "V5_ALLOW_BTC_TRADING",
                "V5_ALLOW_STATE_STRATEGY_PATHS",
                "V5_STRATEGY_VERSION",
                "LIVE_TRADING",
                "MAX_NOTIONAL_USD_PER_TRADE",
                "MAX_MARGIN_USD_PER_TRADE",
                "BINANCE_TRUST_ENV",
                "V5_DAILY_QUOTA_ENABLE",
                "V5_DAILY_QUOTA_MIN_OPENS",
                "V5_DAILY_QUOTA_STAGE1_UTC_HOUR",
                "V5_DAILY_QUOTA_STAGE2_UTC_HOUR",
                "V5_DAILY_QUOTA_STAGE1_OMEGA_LOW_MULT",
                "V5_DAILY_QUOTA_STAGE2_OMEGA_LOW_MULT",
                "V5_DAILY_QUOTA_STAGE1_EDGE_MULT",
                "V5_DAILY_QUOTA_STAGE2_EDGE_MULT",
                "V5_DAILY_QUOTA_STAGE1_VOL_MULT",
                "V5_DAILY_QUOTA_STAGE2_VOL_MULT",
                "V5_EDGE_THR_MULT",
                "V5_LIVE_FEED_RECORD_DIR",
                "V5_LIVE_INPUT_RECORDING",
                "MAX_PROTECTIVE_ORDERS_PER_SYMBOL",
                "V5_GRM_TOTAL_SLOTS",
                "V5_POSITIONS_SYNC_MODE",
                "V5_POSITIONS_BULK_REFRESH_SEC",
                "V5_POSITIONS_PER_SYMBOL_MAX",
                "V5_POSITIONS_SYNC_CONCURRENCY",
                "V5_SYMBOL_BIAS_GATE_ENABLE",
                "V5_SYMBOL_BIAS_RELAX_OMEGA",
                "V5_HERMES_STOPLOSS_ENABLE",
                "V5_HERMES_STOPLOSS_USE_LLM",
                "V5_HERMES_STOPLOSS_MODEL",
                "V5_HERMES_STOPLOSS_TIMEOUT_SEC",
                "V5_HERMES_HARD_EXIT_PCT",
                "V5_HERMES_TAKEPROFIT_ENABLE",
                "V5_HERMES_TAKEPROFIT_USE_LLM",
                "V5_HERMES_TAKEPROFIT_MODEL",
                "V5_HERMES_TAKEPROFIT_TIMEOUT_SEC",
                "V5_HERMES_TP_MIN_BEST_ROI_PCT",
                "V5_HERMES_TP_DD_STEP_PCT",
                "V5_HERMES_TP_FORCE_EXIT_DD_PCT",
                "V5_ENTRY_TRACE_ENABLE",
                "V5_EXIT_REASON_ENABLE",
                "V5_EXIT_CHAIN_TRACE_ENABLE",
                "V5_BTC_GUARD_MODE",
                "V5_BTC_GUARD_BLOCK_DURATION_SEC",
            ]
            for k in keys:
                v = os.environ.get(k)
                if v is not None:
                    run_env[k] = str(v)
            merge_extra_run_env_keys(run_env)
            enrich_run_env_boot_metadata(run_env, state_dir=state_dir)
            _write_run_env_snapshot(state_dir, run_env)
        except Exception as e:
            logger.warning("[State] Failed to write run_env.json: %s", e)

        skip_exchange_setup = str(os.environ.get("V5_SKIP_EXCHANGE_SETUP", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}

        # Initialize each agent (pre-exchange-setup) to ensure dashboard state updates fast even if exchange calls are slow.
        strategy_paths = _load_strategy_paths(state_dir)
        temp_agents = {}
        for sym in symbols:
            base_coin = sym.replace("USDT", "")
            trader = build_v5_trader(base_coin, symbol=sym, strategy_paths=strategy_paths)
            agent = V5TradingAgent(
                symbol=sym,
                trader=trader,
                binance_client=client,
                dry_run=dry_run,
                leverage=leverage,
                max_notional_usd=max_notional_usd,
                risk_usd=risk_usd,
                state_writer=state_writer,
                orphan_only=(str(sym).upper().strip() in orphan_only_symbols),
            )
            temp_agents[sym] = agent
            logger.info("[%s] V5 agent created", sym)
        agents = temp_agents

        try:
            fee_rate = 0.0
            slippage = 0.0
            last_opt = 0.0
            cfg_hashes: dict[str, str] = {}
            for sym, agent in agents.items():
                sha = str(getattr(agent.trader, "_config_sha1", "") or "")
                cfg_hashes[str(sym).upper().strip()] = sha
                p = str(getattr(agent.trader, "_config_path", "") or "").strip()
                if p:
                    try:
                        st = Path(p).stat()
                        last_opt = max(float(last_opt), float(st.st_mtime))
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.run_v5_last_opt_mtime", _e)
                    if fee_rate <= 0.0 and slippage <= 0.0:
                        try:
                            cfg_raw = json.loads(Path(p).read_text(encoding="utf-8"))
                            cost = cfg_raw.get("cost_model") or {}
                            fee_rate = float(cost.get("fee_per_side") or 0.0)
                            slippage = float(cost.get("slippage_per_side") or 0.0)
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.run_v5_slippage", _e)

            param_payload = {
                "catalog_id": pack_id,
                "runtime_version": git_sha,
                "symbols": sorted([str(s).upper().strip() for s in symbols]),
                "strategy_paths": {str(k).upper().strip(): str(v) for k, v in (strategy_paths or {}).items()},
                "configs": {k: v for k, v in sorted(cfg_hashes.items())},
            }
            param_hash = hashlib.sha1(json.dumps(param_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]

            state_writer._state.exchange = "binance"
            state_writer._state.fee_rate = float(fee_rate or 0.0)
            state_writer._state.slippage = float(slippage or 0.0)
            state_writer._state.margin_mode = "isolated"
            state_writer._state.catalog_id = pack_id
            state_writer._state.param_hash = str(param_hash)
            state_writer._state.last_opt = float(last_opt or 0.0)
            state_writer._state.runtime_version = git_sha

            try:
                run_env["fee_rate"] = float(fee_rate or 0.0)
                run_env["slippage"] = float(slippage or 0.0)
                run_env["catalog_id"] = pack_id
                run_env["param_hash"] = str(param_hash)
                run_env["last_opt"] = float(last_opt or 0.0)
                run_env["runtime_version"] = git_sha
                enrich_run_env_boot_metadata(run_env, state_dir=state_dir)
                _write_run_env_snapshot(state_dir, run_env)
            except Exception as _e:
                EXCEPTION_LOG.record("main.run_v5_fee_rate", _e)

            try:
                now0 = time.time()
                state_writer._state.agents = {
                    str(sym).upper().strip(): dash_state.AgentSnapshot(
                        symbol=str(sym).upper().strip(),
                        ready=False,
                        bar_count=0,
                        price=0.0,
                        omega=0.0,
                        leverage=int(leverage),
                        timestamp=now0,
                    )
                    for sym in symbols
                }
            except Exception as _e:
                EXCEPTION_LOG.record("main.run_v5_exchange_info", _e)

            state_writer._state.dry_run = dry_run
            state_writer.flush()
            logger.info("[State] Initial flush completed (pre-exchange-setup)")

            startup_ticker_task: asyncio.Task | None = None
            startup_ticker_done = asyncio.Event()
            try:
                startup_ticker_enable = bool(market_data_client or client) and (not dry_run) and str(os.environ.get("V5_STARTUP_TICKER_ENABLE", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}
            except Exception:
                startup_ticker_enable = False
            if startup_ticker_enable:
                try:
                    startup_ticker_sec = float(os.environ.get("V5_STARTUP_TICKER_SEC", "1800") or 1800)
                except Exception:
                    startup_ticker_sec = 1800.0
                try:
                    startup_ticker_interval_s = float(os.environ.get("V5_STARTUP_TICKER_INTERVAL_SEC", "20") or 20)
                except Exception:
                    startup_ticker_interval_s = 20.0
                try:
                    startup_ticker_timeout_s = float(os.environ.get("V5_STARTUP_TICKER_TIMEOUT_SEC", "12") or 12)
                except Exception:
                    startup_ticker_timeout_s = 12.0

                async def _startup_ticker_loop() -> None:
                    ticker_client = market_data_client or client
                    deadline = time.time() + float(max(30.0, startup_ticker_sec))
                    while (time.time() < deadline) and (not startup_ticker_done.is_set()):
                        try:
                            syms = [str(s).upper().strip() for s in (symbols or []) if str(s).strip()]
                            tickers = await asyncio.wait_for(ticker_client.get_24hr_tickers(syms), timeout=float(startup_ticker_timeout_s))
                            now1 = time.time()
                            updated = 0
                            for sym_u, vals in (tickers or {}).items():
                                snap0 = state_writer._state.agents.get(str(sym_u).upper().strip())
                                if snap0 is None:
                                    continue
                                try:
                                    px = float(vals.get("lastPrice", 0.0) or 0.0)
                                    pct = float(vals.get("priceChangePercent", 0.0) or 0.0)
                                except Exception:
                                    continue
                                if px <= 0:
                                    continue
                                snap = replace(
                                    snap0,
                                    price=float(px),
                                    price_change_percent=float(pct),
                                    price_change_pct=float(pct),
                                    timestamp=float(now1),
                                )
                                state_writer.update_agent(snap)
                                updated += 1
                            if updated > 0:
                                state_writer.flush()
                                logger.info("[StartupTicker] updated=%d", int(updated))
                            try:
                                from engine.orthogonal.runtime import cache_ticker_24h
                                cache_ticker_24h(tickers)
                            except Exception as _e:
                                EXCEPTION_LOG.record("main.startup_ticker_p0_cache", _e)
                        except Exception as e:
                            logger.warning("[StartupTicker] Sync failed: %s", repr(e))
                        await asyncio.sleep(float(max(5.0, startup_ticker_interval_s)))

                startup_ticker_task = asyncio.create_task(_startup_ticker_loop())
        except Exception as e:
            logger.warning("[State] Initial flush failed (pre-exchange-setup): %s", e)

        orphan_auto_include = str(os.environ.get("ORPHAN_AUTO_INCLUDE", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}
        orphan_startup_timeout_s = float(os.environ.get("ORPHAN_STARTUP_TIMEOUT_S", "8") or 8)
        if (not dry_run) and orphan_auto_include and client:
            try:
                from engine.live.position_caps import live_universe_symbols
                _orphan_syms = live_universe_symbols(symbols)
                if not _orphan_syms:
                    raise RuntimeError("startup_orphan_empty_universe")
                if _startup_position_book_known:
                    positions = list(_startup_position_rows.values())
                    logger.info(
                        "[ORPHAN] Reusing authoritative startup position book n=%d",
                        len(positions),
                    )
                else:
                    positions = await asyncio.wait_for(
                        client.get_positions(symbols=_orphan_syms),
                        timeout=orphan_startup_timeout_s,
                    )
                open_syms: set[str] = set()
                for p in (positions or []):
                    try:
                        amt = float(p.get("positionAmt", 0) or 0.0)
                    except (TypeError, ValueError):
                        continue
                    if abs(amt) <= 1e-12:
                        continue
                    sym = str(p.get("symbol") or "").upper().strip()
                    if sym and sym.endswith("USDT"):
                        open_syms.add(sym)
                missing = sorted(open_syms.difference({str(s).upper().strip() for s in symbols}))
                if missing:
                    missing_unknown: list[str] = []
                    orphan_only_symbols = set(missing)
                    symbols = list(symbols) + list(missing)
                    for sym in missing:
                        created = False
                        try:
                            base_coin = sym.replace("USDT", "")
                            trader = build_v5_trader(base_coin, symbol=sym, strategy_paths=strategy_paths)
                            agents[sym] = V5TradingAgent(
                                symbol=sym,
                                trader=trader,
                                binance_client=client,
                                dry_run=dry_run,
                                leverage=leverage,
                                max_notional_usd=max_notional_usd,
                                risk_usd=risk_usd,
                                state_writer=state_writer,
                                orphan_only=True,
                            )
                            logger.info("[%s] V5 orphan-only agent created", sym)
                            created = True
                        except Exception as e:
                            logger.error("[%s] Failed to create orphan-only agent: %s", sym, e)
                            missing_unknown.append(sym)
                        if created:
                            try:
                                boot_tmo = float(os.environ.get("ORPHAN_BOOTSTRAP_TIMEOUT_S", "8") or 8)
                            except Exception:
                                boot_tmo = 8.0
                            try:
                                await asyncio.wait_for(agents[sym].bootstrap_existing_exchange_position(), timeout=float(max(2.0, boot_tmo)))
                            except Exception as _e:
                                EXCEPTION_LOG.record("main.run_v5_orphan_bootstrap", _e)
                    try:
                        state_writer.flush()
                        logger.info("[State] Orphan auto-include applied and flushed: %s", ", ".join(sorted(missing)))
                    except Exception as e:
                        logger.warning("[State] Orphan auto-include flush failed: %s", e)
                    logger.warning(
                        "[ORPHAN] Detected %d exchange open positions not in --symbols, auto-including for exit management: %s",
                        len(missing),
                        ", ".join(missing),
                    )
                    if missing_unknown:
                        logger.error(
                            "[ORPHAN] Exchange has open positions for unknown symbols (no config), manual intervention required: %s",
                            ", ".join(missing_unknown),
                        )
            except Exception as e:
                logger.warning("[ORPHAN] Failed to scan exchange positions at startup: %s", repr(e) or type(e).__name__)

        try:
            exchange_setup_timeout_s = float(os.environ.get("EXCHANGE_SETUP_TIMEOUT_S", "8") or 8)
        except Exception:
            exchange_setup_timeout_s = 8.0

        # Position mode must always be resolved for live orders (LONG/SHORT vs BOTH).
        # Do this even when V5_SKIP_EXCHANGE_SETUP skips leverage/margin setup.
        if (not dry_run) and client is not None:
            prefer_hedge = str(os.environ.get("V5_PREFER_HEDGE", "1") or "1").strip().lower() in {
                "1", "true", "yes", "y", "on",
            }
            mode_fatal = str(os.environ.get("V5_POSITION_MODE_FATAL", "1") or "1").strip().lower() in {
                "1", "true", "yes", "y", "on",
            }
            try:
                hedge = None
                last_mode_err: Exception | None = None
                mode_tries = 6
                for _mode_try in range(mode_tries):
                    try:
                        hedge = await asyncio.wait_for(
                            client.ensure_position_mode(prefer_hedge=prefer_hedge),
                            timeout=exchange_setup_timeout_s,
                        )
                        last_mode_err = None
                        break
                    except Exception as _e_mode:
                        last_mode_err = _e_mode
                        logger.warning(
                            "Position mode attempt %d/%d failed: %s",
                            _mode_try + 1, mode_tries, _e_mode,
                        )
                        await asyncio.sleep(2.0)
                if last_mode_err is not None:
                    raise last_mode_err
                logger.info(
                    "Position mode resolved: hedge_mode=%s (orders use %s)",
                    hedge,
                    "LONG/SHORT" if hedge else "BOTH",
                )
            except Exception as e:
                msg = f"Failed to resolve futures position mode: {e}"
                if mode_fatal:
                    logger.error(msg)
                    raise RuntimeError(msg) from e
                logger.warning("%s — leaving position mode UNKNOWN; orders will not guess BOTH", msg)

        # Set leverage for all symbols (skip symbols with open positions to preserve GRM leverage)
        if (not dry_run) and (not skip_exchange_setup):
            if not _startup_position_book_known:
                logger.warning(
                    "Exchange setup skipped: startup position book UNKNOWN; "
                    "per-symbol setup would amplify account API failures"
                )
            for sym in symbols if _startup_position_book_known else []:
                try:
                    # Check if symbol has an open position — don't override leverage if so
                    pos_info = _startup_position_rows.get(str(sym or "").upper().strip())
                    pos_amt = float(pos_info.get("positionAmt", 0) or 0) if pos_info else 0
                    if abs(pos_amt) > 0:
                        current_lev = int(pos_info.get("leverage", leverage)) if pos_info else leverage
                        logger.info("[%s] Open position detected (amt=%.4f), keeping current leverage=%dx", sym, pos_amt, current_lev)
                        continue
                    try:
                        await asyncio.wait_for(client.set_margin_type(sym, margin_type="ISOLATED"), timeout=exchange_setup_timeout_s)
                    except Exception as e:
                        logger.warning("[%s] set_margin_type: %s", sym, e)
                        err_txt = str(e)
                        if abs(pos_amt) <= 1e-12 and ("-4067" in err_txt or "open order" in err_txt.lower()):
                            try:
                                await asyncio.wait_for(client.cancel_all_orders(sym), timeout=exchange_setup_timeout_s)
                                logger.warning("[%s] cancelled leftover orders on flat symbol after -4067", sym)
                                await asyncio.wait_for(client.set_margin_type(sym, margin_type="ISOLATED"), timeout=exchange_setup_timeout_s)
                            except Exception as e2:
                                logger.warning("[%s] leftover-order cleanup after -4067 failed: %s", sym, e2)
                    await asyncio.wait_for(client.set_leverage(sym, leverage), timeout=exchange_setup_timeout_s)
                    logger.info("[%s] Leverage set to %dx", sym, leverage)
                except Exception as e:
                    logger.warning("[%s] set_leverage: %s", sym, e)

        # Load historical data for all agents
        startup_kline_pace_s = 0.2
        try:
            startup_kline_timeout_s = float(os.environ.get("STARTUP_KLINE_TIMEOUT_S", "12") or 12)
        except Exception:
            startup_kline_timeout_s = 12.0

        def _load_local_klines(sym: str, *, limit_3m: int = 1500, limit_1h: int = 24 * 30) -> tuple[list[dict], list[dict]]:
            coin = str(sym or "").upper().replace("USDT", "")
            try:
                import polars as pl
            except Exception:
                return [], []
            try:
                data_dir = _ROOT / "data"
                c = coin.lower()
                p4y = data_dir / f"{c}_futures_3m_4y.parquet"
                p2y = data_dir / f"{c}_futures_3m_2y.parquet"
                src = p4y if p4y.exists() else p2y if p2y.exists() else None
                if src is None:
                    return [], []
                df = pl.read_parquet(src).select(["timestamp", "open", "high", "low", "close", "volume"])
                if df.is_empty():
                    return [], []
                df3 = df.tail(int(limit_3m))
                kl3 = [
                    {
                        "timestamp": int(r[0]),
                        "open": float(r[1]),
                        "high": float(r[2]),
                        "low": float(r[3]),
                        "close": float(r[4]),
                        "volume": float(r[5]),
                    }
                    for r in df3.iter_rows()
                ]
                kl1: list[dict] = []
                try:
                    dfh = df.select(
                        pl.col("timestamp").cast(pl.Int64),
                        pl.col("open").cast(pl.Float64),
                        pl.col("high").cast(pl.Float64),
                        pl.col("low").cast(pl.Float64),
                        pl.col("close").cast(pl.Float64),
                        pl.col("volume").cast(pl.Float64),
                    )
                    dfh = dfh.with_columns((pl.col("timestamp") // 3_600_000).alias("h")).sort("timestamp")
                    g = (
                        dfh.group_by("h")
                        .agg(
                            pl.col("timestamp").first().alias("timestamp"),
                            pl.col("open").first().alias("open"),
                            pl.col("high").max().alias("high"),
                            pl.col("low").min().alias("low"),
                            pl.col("close").last().alias("close"),
                            pl.col("volume").sum().alias("volume"),
                        )
                        .sort("timestamp")
                        .tail(int(limit_1h))
                    )
                    kl1 = [
                        {
                            "timestamp": int(r[0]),
                            "open": float(r[1]),
                            "high": float(r[2]),
                            "low": float(r[3]),
                            "close": float(r[4]),
                            "volume": float(r[5]),
                        }
                        for r in g.iter_rows()
                    ]
                except Exception:
                    kl1 = []
                return kl3, kl1
            except Exception:
                return [], []

        # The cross-sectional 1m matrix is independent of slow 3m indicator
        # warmup, so start it before initializing all agents. The latest frame
        # then remains available on the dashboard throughout a restart.
        relative_btc_matrix_task: asyncio.Task | None = None
        try:
            from engine.orthogonal.relative_btc_matrix import run_research_loop

            relative_btc_matrix_task = asyncio.create_task(
                run_research_loop(
                    state_dir=getattr(state_writer, "_dir", state_dir),
                    fetcher=_fetch_public_klines_sync,
                    testnet=bool(testnet),
                ),
                name="v5-relative-btc-matrix-1m",
            )
        except Exception as _e:
            EXCEPTION_LOG.record("main.start_relative_btc_matrix", _e)

        try:
            init_conc = int(float(os.environ.get("V5_STARTUP_INIT_CONCURRENCY", "6") or 6))
        except Exception:
            init_conc = 6
        if init_conc <= 0:
            init_conc = 1
        sem = asyncio.Semaphore(init_conc)
        # Long 4H pages are startup-only and must not compete in a six-way burst
        # with 3m/1h repair traffic on the same public kline pool.
        htf_sem = asyncio.Semaphore(2)

        async def _init_one(sym: str, agent: V5TradingAgent) -> tuple[str, bool, str]:
            async with sem:
                try:
                    use_local = False
                    klines: list[dict] = []
                    trend_klines_1h: list[dict] = []
                    htf_klines_4h: list[dict] = []
                    hist_lim = history_klines_limit(1500)
                    try:
                        prefer_local = str(os.environ.get("V5_STARTUP_PREFER_LOCAL_HISTORY", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}
                    except Exception:
                        prefer_local = True
                    if prefer_local:
                        use_local = True
                        klines, trend_klines_1h = await asyncio.to_thread(_load_local_klines, sym, limit_3m=hist_lim, limit_1h=24 * 30)
                        if not klines:
                            use_local = False
                            klines = await asyncio.wait_for(client.get_klines(sym, interval="3m", limit=hist_lim), timeout=startup_kline_timeout_s)
                            trend_klines_1h = await asyncio.wait_for(client.get_klines(sym, interval="1h", limit=24 * 30), timeout=startup_kline_timeout_s)
                        else:
                            klines, trend_klines_1h, rest_used = await rest_refresh_stale_local_klines(
                                client,
                                sym,
                                klines,
                                trend_klines_1h,
                                limit_3m=hist_lim,
                                limit_1h=24 * 30,
                                timeout_s=startup_kline_timeout_s,
                            )
                            if rest_used:
                                use_local = False
                    else:
                        try:
                            klines = await asyncio.wait_for(client.get_klines(sym, interval="3m", limit=hist_lim), timeout=startup_kline_timeout_s)
                            trend_klines_1h = await asyncio.wait_for(client.get_klines(sym, interval="1h", limit=24 * 30), timeout=startup_kline_timeout_s)
                        except Exception:
                            use_local = True
                            klines, trend_klines_1h = await asyncio.to_thread(_load_local_klines, sym, limit_3m=hist_lim, limit_1h=24 * 30)
                            if not klines:
                                raise
                            klines, trend_klines_1h, rest_used = await rest_refresh_stale_local_klines(
                                client,
                                sym,
                                klines,
                                trend_klines_1h,
                                limit_3m=hist_lim,
                                limit_1h=24 * 30,
                                timeout_s=startup_kline_timeout_s,
                            )
                            if rest_used:
                                use_local = False
                    htf_error: Exception | None = None
                    for attempt in range(2):
                        try:
                            async with htf_sem:
                                htf_klines_4h = await asyncio.wait_for(
                                    client.get_klines(sym, interval="4h", limit=500),
                                    timeout=max(25.0, startup_kline_timeout_s),
                                )
                            if htf_klines_4h:
                                break
                        except Exception as e:
                            htf_error = e
                            htf_klines_4h = []
                        if attempt == 0:
                            await asyncio.sleep(0.5)
                    if not htf_klines_4h:
                        logger.warning(
                            "[%s] Native 4H EMA200 warmup unavailable after retry; HTF stays not-ready: %r",
                            sym,
                            htf_error,
                        )
                    await agent.initialize(
                        klines,
                        trend_klines_1h if trend_klines_1h else None,
                        htf_klines_4h if htf_klines_4h else None,
                    )
                    try:
                        setattr(agent.trader, "_history_from_parquet", bool(use_local))
                        setattr(agent.trader, "_live_closed_bars", 0)
                    except Exception:
                        pass
                    if use_local:
                        logger.warning("[%s] History loaded from local parquet fallback (3m=%d 1h=%d)", sym, len(klines), len(trend_klines_1h))
                    try:
                        try:
                            price_now = float(getattr(agent.trader, "_cur_price", 0.0) or 0.0)
                        except Exception:
                            price_now = 0.0
                        try:
                            omega_now = float(getattr(agent.trader, "_cur_omega", 0.0) or 0.0)
                        except Exception:
                            omega_now = 0.0
                        try:
                            trader_state = dict(agent.trader.get_state() or {})
                        except Exception:
                            trader_state = {}
                        try:
                            pct = float(getattr(getattr(agent, "state", None), "price_change_percent", 0.0) or 0.0)
                        except Exception:
                            pct = 0.0
                        sym_u = str(sym).upper().strip()
                        snap0 = state_writer._state.agents.get(sym_u)
                        if snap0 is None:
                            snap0 = dash_state.AgentSnapshot(symbol=sym_u)
                        snap = replace(
                            snap0,
                            symbol=sym_u,
                            ready=bool(agent.is_ready),
                            bar_count=int(getattr(agent.trader, "bar_count", 0) or 0),
                            price=float(price_now or 0.0),
                            price_change_percent=float(pct or 0.0),
                            price_change_pct=float(pct or 0.0),
                            omega=float(omega_now or 0.0),
                            leverage=int(getattr(agent, "leverage", leverage) or leverage),
                            v5_state=trader_state,
                            timestamp=time.time(),
                        )
                        state_writer.update_agent(snap)
                        state_writer.flush()
                        try:
                            logger.info("[%s] Startup snapshot updated: ready=%s bars=%d price=%.6f omega=%.4f", sym, bool(agent.is_ready), int(getattr(agent.trader, "bar_count", 0) or 0), float(price_now or 0.0), float(omega_now or 0.0))
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.run_v5_init_snapshot_log", _e)
                    except Exception as e:
                        logger.warning("[%s] Startup snapshot update failed: %s", sym, e)
                    try:
                        bootstrap_timeout_s = float(os.environ.get("V5_STARTUP_BOOTSTRAP_POS_TIMEOUT_SEC", "12") or 12)
                    except Exception:
                        bootstrap_timeout_s = 6.0
                    if bootstrap_timeout_s > 0:
                        try:
                            await asyncio.wait_for(agent.bootstrap_existing_exchange_position(), timeout=bootstrap_timeout_s)
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.run_v5_init_bootstrap_pos", _e)
                    if startup_kline_pace_s > 0:
                        await asyncio.sleep(startup_kline_pace_s)
                    return sym, True, ""
                except Exception as e:
                    logger.error("[%s] Failed to load history: %s", sym, e)
                    return sym, False, str(e)

        init_tasks = [_init_one(sym, agent) for sym, agent in agents.items()]
        init_results = await asyncio.gather(*init_tasks, return_exceptions=False)
        ok_cnt = sum(1 for _sym, ok, _err in init_results if ok)
        fail_cnt = sum(1 for _sym, ok, _err in init_results if not ok)
        logger.info("V5 agents history init done: ok=%d fail=%d total=%d conc=%d", ok_cnt, fail_cnt, len(init_results), init_conc)

        logger.info("All %d V5 agents initialized", len(agents))

        # One-shot window repair: a flaky init backfill (REST timeout burst) leaves
        # interior gaps in an agent's 3m series, which keeps its HTF required-window
        # checks failing for the whole lookback (4h-8h) and starves breadth coverage
        # -> portfolio UNKNOWN -> no opens. Repair once at startup instead.
        try:
            _wr = str(os.environ.get("V5_STARTUP_WINDOW_REPAIR", "1") or "1").strip().lower()
            skip_window_repair = _wr in {"0", "false", "no", "off"}
        except Exception:
            skip_window_repair = False
        if skip_window_repair:
            logger.warning("[WINDOW_REPAIR] skipped (V5_STARTUP_WINDOW_REPAIR=0)")
        else:
            try:
                from engine.live.kline_warmup import rebuild_htf_from_klines, rest_refresh_stale_local_klines as _rsr
                repaired = 0
                for _sym, _ag in agents.items():
                    try:
                        kl = list(getattr(_ag, "_init_klines_3m", None) or [])
                        if not kl:
                            continue
                        ok_w, _r4, _r8 = validate_required_windows(kl)
                        now_ms = int(time.time() * 1000)
                        tip = int(getattr(_r4, "latest_completed_ts", 0) or 0)
                        stale_tip = tip <= 0 or (now_ms - tip) > (2 * BAR_3M_MS)
                        if ok_w and not stale_tip:
                            continue
                        kl2, kl2_1h, _did = await _rsr(
                            client,
                            str(_sym),
                            kl,
                            None,
                            limit_3m=history_klines_limit(1600),
                            limit_1h=0,
                            timeout_s=startup_kline_timeout_s,
                            refresh_1h=False,
                        )
                        ok_w2, _ra, _rb = validate_required_windows(kl2)
                        if _did or len(kl2) != len(kl):
                            apply_merged_klines_to_agent(_ag, kl2)
                        if ok_w2:
                            drop_coverage_hole_if_windows_ok(
                                str(_sym), kl2, htf=getattr(getattr(_ag, "trader", None), "_htf", None),
                            )
                            repaired += 1
                            logger.warning("[WINDOW_REPAIR] %s repaired ok=True bars=%d", _sym, len(kl2))
                        else:
                            logger.warning(
                                "[WINDOW_REPAIR] %s still incomplete after refresh ok=%s bars=%d remain_gap=True",
                                _sym, ok_w2, len(kl2),
                            )
                    except Exception as _e_rep:
                        EXCEPTION_LOG.record("main.window_repair_symbol", _e_rep)
                logger.warning("[WINDOW_REPAIR] done repaired=%d/%d", repaired, len(agents))
            except Exception as _e:
                EXCEPTION_LOG.record("main.window_repair", _e)

        try:
            from engine.orthogonal.runtime import get_runtime, seed_coin_trends_from_agents
            from engine.orthogonal.btc_quality import get_btc_quality
            rt = get_runtime()
            rt.load(state_dir)
            seeded = seed_coin_trends_from_agents(agents)
            if seeded:
                logger.warning("[STARTUP_WARMUP] seeded CoinTrend from HTF n=%s", seeded)
            q = get_btc_quality().snapshot()
            last_btc = int(getattr(q, "last_btc_ts", 0) or getattr(q, "last_event_ts", 0) or 0)
            if last_btc <= 0:
                last_btc = int(getattr(get_btc_quality().state, "last_btc_ts", 0) or 0)
            coin_ok, htf_ok, marks = _warmup_inputs_from_agents(agents, last_btc)
            btc_ready = str(getattr(q, "quality", "") or "").upper() == BTC_Q_READY
            rt.save(state_dir)
            stw = evaluate_startup_warmup(
                btc_ready=btc_ready,
                coin_window_ok=coin_ok,
                htf_ready=htf_ok,
                watermarks=marks,
                new_rules_persisted=True,
            )
            rt.startup_warmup_ok = bool(stw.ok)
            rt.coverage_rule_version = COVERAGE_RULE_VERSION
            if not stw.ok:
                rt.portfolio.state.effective_engine = "NONE"
            rt.save(state_dir)
            logger.warning(
                "[STARTUP_WARMUP] ok=%s btc_ready=%s windows=%s/%s htf=%s wm=%s aligned=%s reason=%s",
                stw.ok, stw.btc_ready, stw.coins_windows_complete, stw.coins_required,
                stw.htf_warmup_ok, stw.watermark, stw.watermark_aligned, stw.reason,
            )
        except Exception as _e:
            EXCEPTION_LOG.record("main.startup_warmup_gate", _e)
        try:
            from engine.live.btc_observer import feed_kline
            btc_kl: list = []
            ag_btc = (agents or {}).get("BTCUSDT")
            if ag_btc is not None:
                btc_kl = [dict(k) for k in (getattr(ag_btc, "_init_klines_3m", None) or [])]
            if not btc_kl:
                hist_lim = history_klines_limit(1600)
                try:
                    btc_kl, _unused = await asyncio.to_thread(_load_local_klines, "BTCUSDT", limit_3m=hist_lim, limit_1h=24 * 30)
                except Exception:
                    btc_kl = []
                if btc_kl:
                    btc_kl, _unused, _rest_used = await rest_refresh_stale_local_klines(
                        client,
                        "BTCUSDT",
                        btc_kl,
                        None,
                        limit_3m=hist_lim,
                        limit_1h=0,
                        timeout_s=startup_kline_timeout_s,
                        refresh_1h=False,
                    )
                if not btc_kl:
                    try:
                        btc_kl = await asyncio.wait_for(client.get_klines("BTCUSDT", interval="3m", limit=min(int(hist_lim), 1500)), timeout=startup_kline_timeout_s)
                    except Exception:
                        btc_kl = []
                if btc_kl and client is not None:
                    try:
                        fresh_tail = await asyncio.wait_for(
                            client.get_klines("BTCUSDT", interval="3m", limit=3),
                            timeout=startup_kline_timeout_s,
                        )
                        from engine.live.kline_warmup import merge_klines_by_ts as _merge_klines
                        btc_kl = _merge_klines(btc_kl, fresh_tail or [], limit=int(hist_lim))
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.btc_observer_freshen", _e)
            for kk in btc_kl or []:
                try:
                    feed_kline(dict(kk))
                except Exception:
                    pass
            logger.info("[BTC_OBSERVER] warmed %d BTC 3m bars (observer only)", len(btc_kl or []))
            try:
                from engine.orthogonal.runtime import get_runtime
                from engine.orthogonal.btc_quality import get_btc_quality
                rt = get_runtime()
                try:
                    live_btc = _fetch_public_klines_sync(
                        "BTCUSDT", interval="3m", limit=3, timeout_s=8.0, testnet=False,
                    )
                    from engine.live.btc_observer import feed_kline
                    now_ms = int(time.time() * 1000)
                    nfeed = 0
                    for k in live_btc or []:
                        ct = int((k or {}).get("close_time", 0) or 0)
                        if ct <= 0 or ct > (now_ms - 500):
                            continue
                        kk = dict(k)
                        kk["is_closed"] = True
                        feed_kline(kk)
                        nfeed += 1
                    qobs = get_btc_quality()
                    if int(getattr(qobs.state, "last_btc_ts", 0) or 0) > 0:
                        qobs.state.pending_fresh = False
                        qobs.state.last_good_event_ts = int(qobs.state.last_btc_ts)
                        qobs.state.quality = BTC_Q_READY
                        qobs.state.reason = "ready_live_tail"
                    q2 = qobs.snapshot()
                    logger.warning(
                        "[BTC_OBSERVER] live tail fed=%d last_btc=%s quality=%s",
                        nfeed, getattr(q2, "last_btc_ts", 0), getattr(q2, "quality", ""),
                    )
                except Exception as _e3:
                    EXCEPTION_LOG.record("main.btc_live_tail", _e3)
                    q2 = get_btc_quality().snapshot()
                last_btc = int(getattr(q2, "last_btc_ts", 0) or getattr(q2, "last_event_ts", 0) or 0)
                coin_ok, htf_ok, marks = _warmup_inputs_from_agents(agents, last_btc)
                btc_ready = str(getattr(q2, "quality", "") or "").upper() == BTC_Q_READY
                stw = evaluate_startup_warmup(
                    btc_ready=btc_ready,
                    coin_window_ok=coin_ok,
                    htf_ready=htf_ok,
                    watermarks=marks,
                    new_rules_persisted=True,
                )
                apply_startup_warmup_result(rt, stw)
                rt.save(state_dir)
                logger.warning(
                    "[STARTUP_WARMUP] reeval ok=%s btc_ready=%s windows=%s/%s htf=%s wm=%s aligned=%s reason=%s",
                    stw.ok, stw.btc_ready, stw.coins_windows_complete, stw.coins_required,
                    stw.htf_warmup_ok, stw.watermark, stw.watermark_aligned, stw.reason,
                )
            except Exception as _e2:
                EXCEPTION_LOG.record("main.startup_warmup_reeval", _e2)
        except Exception as _e:
            EXCEPTION_LOG.record("main.btc_observer_warmup", _e)
        try:
            startup_ticker_done.set()
        except Exception as _e:
            EXCEPTION_LOG.record("main.run_v5_startup_ticker_done", _e)
        try:
            if startup_ticker_task is not None:
                startup_ticker_task.cancel()
        except Exception as _e:
            EXCEPTION_LOG.record("main.run_v5_startup_ticker_cancel", _e)

        def _prioritized_backfill_symbols(limit: int) -> list[str]:
            prioritized_symbols: list[str] = []
            persisted_agents = state_writer._state.agents
            active_symbols = list(agents.keys())

            for sym in active_symbols:
                snap = persisted_agents.get(sym)
                if snap and snap.position_open and sym not in prioritized_symbols:
                    prioritized_symbols.append(sym)

            for trade in reversed(state_writer._state.trades):
                sym = trade.symbol
                if sym in agents and sym not in prioritized_symbols:
                    prioritized_symbols.append(sym)
                if len(prioritized_symbols) >= limit:
                    break

            for sym in active_symbols:
                if sym not in prioritized_symbols:
                    prioritized_symbols.append(sym)
                if len(prioritized_symbols) >= limit:
                    break

            return prioritized_symbols[:limit]

        async def _run_exchange_trade_backfill(reason: str) -> None:
            nonlocal last_exchange_backfill_ts
            if dry_run:
                return
            now_ts = time.time()
            if now_ts - last_exchange_backfill_ts < exchange_backfill_cooldown_s:
                logger.info(
                    "Skipping exchange trade backfill (%s); cooldown %.0fs remaining",
                    reason,
                    exchange_backfill_cooldown_s - (now_ts - last_exchange_backfill_ts),
                )
                return
            try:
                if reason == "startup":
                    backfill_symbols = list(agents.keys())  # 启动时回填全部币种
                elif reason == "ws_reconnect":
                    backfill_symbols = _prioritized_backfill_symbols(6)
                else:
                    backfill_symbols = list(agents.keys())
                lookback_sec = float(os.environ.get("TRADE_HISTORY_LOOKBACK_SEC", str(86400 * 7)) or (86400 * 7))
                start_ts = max(float(state_writer._state.system_start_time or 0.0), now_ts - lookback_sec)
                backfilled = await _backfill_trade_history_from_exchange(
                    state_writer,
                    client,
                    backfill_symbols,
                    start_ts,
                )
                last_exchange_backfill_ts = now_ts
                logger.info(
                    "Exchange trade backfill completed (%s): %d completed trades added",
                    reason,
                    backfilled,
                )
                logger.info(
                    "Exchange trade backfill state: trades=%d signals=%d",
                    len(state_writer._state.trades),
                    len(state_writer._state.signals),
                )
                if backfilled > 0:
                    state_writer.flush()
                    logger.info("Flush called after backfill, verifying trades: %d", len(state_writer._state.trades))
            except Exception as e:
                logger.warning("Exchange trade backfill failed (%s): %s", reason, e)

        if not no_backfill:
            await _run_exchange_trade_backfill("startup")
        else:
            logger.info("Skipping startup backfill (--no-backfill)")

        def _truthy_env(name: str, default: str = "0") -> bool:
            return str(os.environ.get(name, default) or default).strip().lower() in {"1", "true", "yes", "y", "on"}

        async def _ws_preflight_ok(*, testnet: bool) -> bool:
            ws_base = TESTNET_WS_URL if testnet else FUTURES_WS_URL
            try:
                u = urlparse(str(ws_base))
                host = str(u.hostname or "").strip()
                port = int(u.port or 443)
            except Exception:
                host = ""
                port = 443
            if not host:
                return False
            try:
                tmo = float(os.environ.get("V5_WS_PREFLIGHT_TIMEOUT_SEC", "3") or 3)
            except Exception:
                tmo = 3.0
            if tmo <= 0:
                tmo = 3.0
            proxy_url = str(os.environ.get("HTTPS_PROXY", "") or os.environ.get("HTTP_PROXY", "") or "").strip()
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout=tmo)
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception as _e:
                    EXCEPTION_LOG.record("main.ws_preflight_cleanup", _e)
                return True
            except Exception:
                if not proxy_url:
                    return False
                try:
                    pu = urlparse(proxy_url)
                    proxy_host = str(pu.hostname or "").strip()
                    proxy_port = int(pu.port or 0) or (443 if (pu.scheme or "").lower() == "https" else 80)
                    if not proxy_host:
                        return False
                    reader, writer = await asyncio.wait_for(asyncio.open_connection(proxy_host, proxy_port), timeout=tmo)
                    auth_hdr = ""
                    if pu.username:
                        import base64

                        user = str(pu.username or "")
                        pwd = str(pu.password or "")
                        token = base64.b64encode((user + ":" + pwd).encode("utf-8")).decode("ascii")
                        auth_hdr = f"Proxy-Authorization: Basic {token}\r\n"
                    req = f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n{auth_hdr}\r\n"
                    writer.write(req.encode("utf-8"))
                    await writer.drain()
                    line = await asyncio.wait_for(reader.readline(), timeout=tmo)
                    try:
                        writer.close()
                        await writer.wait_closed()
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.ws_preflight_cleanup_proxy", _e)
                    s = line.decode("utf-8", "ignore")
                    return (" 200 " in s) or s.startswith("HTTP/1.1 200") or s.startswith("HTTP/1.0 200")
                except Exception:
                    return False

        async def _btc_kline_keepalive() -> None:
            """Feed BTC 3m quality off the 24-coin REST round-robin.

            Sequential REST poll can take minutes; BTC stale gate is 390s.
            Public klines here do not use the signed account pool.
            """
            from engine.live.btc_observer import on_kline as btc_obs_on_kline

            last_ct = 0
            try:
                interval = float(os.environ.get("V5_BTC_KLINE_KEEPALIVE_SEC", "12") or 12)
            except Exception:
                interval = 12.0
            interval = max(0.0, min(float(interval), 30.0))
            if interval <= 0:
                logger.info("[BTC_KEEPALIVE] disabled")
                while True:
                    await asyncio.sleep(3600.0)
            interval = max(8.0, interval)
            logger.info("[BTC_KEEPALIVE] start interval=%.1fs", interval)
            while True:
                try:
                    now_ms = int(time.time() * 1000)
                    kl: list[dict[str, Any]] = []
                    try:
                        kl = await asyncio.wait_for(
                            asyncio.to_thread(
                                _fetch_public_klines_sync,
                                "BTCUSDT",
                                interval="3m",
                                limit=3,
                                timeout_s=8.0,
                                testnet=bool(testnet),
                            ),
                            timeout=10.0,
                        )
                    except Exception:
                        kl = []
                    if not kl and client is not None:
                        try:
                            kl = await asyncio.wait_for(
                                client.get_klines("BTCUSDT", interval="3m", limit=3),
                                timeout=12.0,
                            )
                        except Exception as e:
                            logger.warning("[BTC_KEEPALIVE] client fallback failed: %s", type(e).__name__)
                    closed = _closed_kline_from_tail(kl, now_ms=now_ms)
                    if closed:
                        ct = int(closed.get("close_time", 0) or 0)
                        if ct > last_ct:
                            last_ct = ct
                            bar = dict(closed)
                            bar["is_closed"] = True
                            await btc_obs_on_kline("BTCUSDT", bar)
                            agent = agents.get("BTCUSDT")
                            if agent is not None:
                                try:
                                    await asyncio.wait_for(agent.on_kline("BTCUSDT", bar), timeout=8.0)
                                except Exception as e:
                                    logger.warning("[BTC_KEEPALIVE] agent on_kline skipped: %s", type(e).__name__)
                            logger.info("[BTC_KEEPALIVE] fed close_time=%s", ct)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.warning("[BTC_KEEPALIVE] fetch failed: %s", e)
                await asyncio.sleep(interval)

        async def _coverage_tail_repair_loop() -> None:
            """Repair required 4h/8h windows from one complete recent tail page."""
            from engine.orthogonal.runtime import maybe_record_orthogonal_shadow

            await asyncio.sleep(3.0)
            try:
                repair_n = int(os.environ.get("V5_COVERAGE_REPAIR_CONCURRENCY", "2") or 2)
            except Exception:
                repair_n = 2
            if repair_n <= 0:
                logger.info("[COVERAGE_TAIL] disabled")
                while True:
                    await asyncio.sleep(3600.0)
            sem = asyncio.Semaphore(max(1, min(int(repair_n), 4)))
            while True:
                repaired = 0

                async def _repair_one(sym: str, agent: Any) -> bool:
                    async with sem:
                        current = list(getattr(agent, "_init_klines_3m", None) or [])
                        htf = getattr(getattr(agent, "trader", None), "_htf", None)
                        if windows_complete(current):
                            try:
                                hs = htf.snapshot() if htf is not None else None
                                if hs is not None and bool(hs.window_4h_ok) and bool(hs.window_8h_ok):
                                    return False
                            except Exception:
                                pass
                        tail: list[dict[str, Any]] = []
                        for attempt in range(3):
                            try:
                                tail = await asyncio.wait_for(
                                    asyncio.to_thread(
                                        _fetch_public_klines_sync,
                                        sym,
                                        interval="3m",
                                        limit=220,
                                        timeout_s=12.0,
                                        testnet=bool(testnet),
                                    ),
                                    timeout=14.0,
                                )
                                if len(tail) >= 160:
                                    break
                            except Exception:
                                tail = []
                            await asyncio.sleep(1.0 + attempt)
                        if len(tail) < 160:
                            return False
                        merged = merge_klines_by_ts(
                            current,
                            tail,
                            limit=history_klines_limit(1600),
                        )
                        if not windows_complete(merged):
                            return False
                        apply_merged_klines_to_agent(agent, merged)
                        htf2 = getattr(getattr(agent, "trader", None), "_htf", None)
                        if not drop_coverage_hole_if_windows_ok(sym, merged, htf=htf2):
                            return False
                        latest = _closed_kline_from_tail(tail, now_ms=int(time.time() * 1000))
                        if latest:
                            try:
                                bar = agent._kline_to_bar(latest)
                                maybe_record_orthogonal_shadow(
                                    state_dir=getattr(state_writer, "_dir", state_dir),
                                    trader=agent.trader,
                                    symbol=sym,
                                    price=float(latest.get("close", 0.0) or 0.0),
                                    bar=bar,
                                    bar_ts_ms=int(latest.get("timestamp", 0) or 0),
                                )
                            except Exception as e:
                                logger.warning("[COVERAGE_TAIL] %s vote refresh failed: %s", sym, e)
                        logger.warning("[COVERAGE_TAIL] %s repaired bars=%d", sym, len(tail))
                        return True

                results = await asyncio.gather(
                    *[_repair_one(str(sym), agent) for sym, agent in agents.items()],
                    return_exceptions=True,
                )
                repaired = sum(1 for r in results if r is True)
                if repaired:
                    logger.warning("[COVERAGE_TAIL] repaired=%d/%d", repaired, len(agents))
                await asyncio.sleep(45.0 if repaired else 20.0)

        async def _rest_kline_poller() -> None:
            last_seen_close_time: dict[str, int] = {}
            last_hole_fill_ms: dict[str, int] = {}
            last_log_ts = 0.0
            last_err_detail_ts = 0.0

            async def _maybe_fill_agent_coverage(sym: str, agent: Any, extra: list[dict[str, Any]] | None) -> None:
                if agent is None:
                    return
                now_loc = int(time.time() * 1000)
                prev = int(last_hole_fill_ms.get(sym, 0) or 0)
                if prev and (now_loc - prev) < 45_000:
                    return
                kl_mem = merge_klines_by_ts(getattr(agent, "_init_klines_3m", None), extra)
                need = not windows_complete(kl_mem)
                htf = getattr(getattr(agent, "trader", None), "_htf", None)
                if (not need) and htf is not None:
                    try:
                        snap = htf.snapshot()
                        if not (bool(getattr(snap, "window_4h_ok", False)) and bool(getattr(snap, "window_8h_ok", False))):
                            need = True
                        if int(getattr(snap, "max_gap_bars_4h", 0) or 0) > 1:
                            need = True
                        if int(getattr(snap, "gap_count_4h", 0) or 0) > 0 or int(getattr(snap, "gap_count_8h", 0) or 0) > 0:
                            need = True
                    except Exception:
                        need = True
                if not need:
                    if extra:
                        try:
                            agent._init_klines_3m = kl_mem
                        except Exception:
                            pass
                    return
                last_hole_fill_ms[sym] = now_loc
                pub = _PublicRangeKlineClient(testnet=bool(testnet), timeout_s=float(poll_timeout_s))
                filled, attempted, remain = await rest_fill_all_gaps(
                    pub,
                    str(sym),
                    kl_mem,
                    through_event_ts=now_loc,
                    timeout_s=float(poll_timeout_s),
                    limit=history_klines_limit(1600),
                )
                if attempted or filled:
                    apply_merged_klines_to_agent(agent, filled)
                    htf2 = getattr(getattr(agent, "trader", None), "_htf", None)
                    dropped = drop_coverage_hole_if_windows_ok(str(sym), filled, htf=htf2)
                    logger.warning(
                        "[REST HOLE FILL] %s attempted=%s remain=%d hole_cleared=%s bars=%d",
                        sym, attempted, len(remain), dropped, len(filled),
                    )
            try:
                poll_s = float(os.environ.get("V5_REST_KLINE_POLL_SEC", "20") or 20)
            except Exception:
                poll_s = 20.0
            poll_s = max(5.0, float(poll_s))
            try:
                poll_timeout_s = float(os.environ.get("V5_REST_KLINE_TIMEOUT_SEC", "8") or 8)
            except Exception:
                poll_timeout_s = 8.0
            poll_timeout_s = max(2.0, float(poll_timeout_s))
            try:
                poll_concurrency = int(os.environ.get("V5_REST_KLINE_CONCURRENCY", "6") or 6)
            except Exception:
                poll_concurrency = 6
            poll_concurrency = max(1, int(poll_concurrency))
            try:
                onk_timeout_s = float(os.environ.get("V5_REST_ON_KLINE_TIMEOUT_SEC", "25") or 25)
            except Exception:
                onk_timeout_s = 25.0
            onk_timeout_s = max(8.0, float(onk_timeout_s))
            while True:
                delivered = 0
                failed = 0
                try:
                    now_ms = int(time.time() * 1000)
                    poll_items = list(agents.items())
                    if "BTCUSDT" not in agents:
                        poll_items = [("BTCUSDT", None)] + poll_items
                    else:
                        poll_items = [("BTCUSDT", agents["BTCUSDT"])] + [
                            (s, a) for s, a in poll_items if str(s).upper() != "BTCUSDT"
                        ]
                    for sym, agent in poll_items:
                        try:
                            _poll_t0 = time.perf_counter()
                            kl = await asyncio.wait_for(
                                asyncio.to_thread(
                                    _fetch_public_klines_sync,
                                    sym,
                                    interval="3m",
                                    limit=2,
                                    timeout_s=float(poll_timeout_s),
                                    testnet=bool(testnet),
                                ),
                                timeout=max(2.0, float(poll_timeout_s) + 1.0),
                            )
                            _fetch_ms = round((time.perf_counter() - _poll_t0) * 1000.0, 2)
                            if not isinstance(kl, list) or not kl:
                                continue
                            closed = _closed_kline_from_tail(kl, now_ms=now_ms)
                            if not closed:
                                continue
                            ct = int(closed.get("close_time", 0) or 0)
                            if ct <= int(last_seen_close_time.get(sym, 0) or 0):
                                if agent is not None:
                                    await _maybe_fill_agent_coverage(sym, agent, [dict(closed)])
                                continue
                            last_seen_close_time[sym] = ct
                            bar = dict(closed)
                            bar["is_closed"] = True
                            _onk_t0 = time.perf_counter()
                            # Sequential poller: a hung market open must not freeze the other 22 coins.
                            if agent is None:
                                from engine.live.btc_observer import on_kline as btc_obs_on_kline
                                await asyncio.wait_for(btc_obs_on_kline(sym, bar), timeout=onk_timeout_s)
                            else:
                                await asyncio.wait_for(agent.on_kline(sym, bar), timeout=onk_timeout_s)
                            _onk_ms = round((time.perf_counter() - _onk_t0) * 1000.0, 2)
                            delivered += 1
                            try:
                                if agent is not None:
                                    agent._ws_last_msg_ts = float(time.time())
                                    agent._ws_last_closed_close_time_ms = int(ct)
                                    agent._last_closed_kline_start_ms = int(bar.get("timestamp", bar.get("t", 0)) or 0)
                                    await _maybe_fill_agent_coverage(sym, agent, [bar])
                            except Exception as _e:
                                EXCEPTION_LOG.record("main.rest_kline_poller_agent_ms", _e)
                        except asyncio.CancelledError:
                            raise
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.rest_kline_poller_failed", _e)
                            failed += 1
                            now_ts = time.time()
                            if (now_ts - last_err_detail_ts) >= 60.0:
                                last_err_detail_ts = now_ts
                                try:
                                    logger.warning(
                                        "[REST Kline Poll] sample_error symbol=%s err=%s",
                                        str(sym),
                                        f"{type(_e).__name__}:{repr(_e)}",
                                    )
                                except Exception:
                                    pass
                            continue
                except asyncio.CancelledError:
                    raise
                except Exception as _e:
                    EXCEPTION_LOG.record("main.rest_kline_poller_outer", _e)
                now_ts = time.time()
                if (delivered > 0) or (failed > 0 and (now_ts - last_log_ts) >= 60.0):
                    last_log_ts = now_ts
                    logger.warning("[REST Kline Poll] delivered=%d failed=%d poll=%.1fs timeout=%.1fs", int(delivered), int(failed), float(poll_s), float(poll_timeout_s))
                await asyncio.sleep(poll_s)

        # Set up WebSocket stream
        ws_symbols = [str(s).upper().strip() for s in (symbols or []) if str(s).strip()]
        if "BTCUSDT" not in ws_symbols:
            ws_symbols.append("BTCUSDT")
        ws_manager = MultiStreamManager(
            symbols=ws_symbols,
            interval="3m",
            testnet=testnet,
        )

        # Register callbacks
        for sym, agent in agents.items():
            ws_manager.register_callback(sym, agent.on_kline)
        if "BTCUSDT" not in agents:
            try:
                from engine.live.btc_observer import on_kline as btc_obs_on_kline
                ws_manager.register_callback("BTCUSDT", btc_obs_on_kline)
                logger.info("[BTC_OBSERVER] subscribed BTCUSDT kline stream (observer only)")
            except Exception as _e:
                EXCEPTION_LOG.record("main.btc_observer_ws", _e)

        async def _on_ws_reconnect() -> None:
            logger.warning("WebSocket reconnect detected, synchronizing positions from exchange...")
            try:
                await client.maybe_resync_time(min_interval_s=0.0)
            except Exception as e:
                logger.warning("[TimeSync] reconnect resync failed: %s", e)
            try:
                sync_conc = int(float(os.environ.get("WS_RECONNECT_SYNC_CONCURRENCY", "3") or 3))
            except Exception:
                sync_conc = 3
            sync_conc = max(1, sync_conc)
            sem = asyncio.Semaphore(sync_conc)
            sync_targets: list[tuple[str, Any]] = []
            for sym, agent in agents.items():
                try:
                    st = agent.get_status()
                    if bool(st.get("position_open")):
                        sync_targets.append((sym, agent))
                except Exception:
                    continue
            if not sync_targets:
                logger.info("WebSocket reconnect: no open local positions, skipping per-symbol sync")
                await _run_exchange_trade_backfill("ws_reconnect")
                return
            logger.info("WebSocket reconnect: syncing %d symbol(s) with open positions", len(sync_targets))

            async def _sync_one(sym: str, agent: Any) -> None:
                async with sem:
                    try:
                        await agent.sync_position_from_exchange()
                    except Exception as e:
                        logger.error("[%s] reconnect sync failed: %s", sym, e)

            await asyncio.gather(*[_sync_one(sym, agent) for sym, agent in sync_targets], return_exceptions=True)
            await _run_exchange_trade_backfill("ws_reconnect")

        ws_manager.register_reconnect_callback(_on_ws_reconnect)

        # Start heartbeat task FIRST (runs in background while we do stability check)
        try:
            state_writer._live_agents = agents  # type: ignore[attr-defined]
        except Exception as _e:
            EXCEPTION_LOG.record("main.attach_live_agents", _e)
        heartbeat_interval_s = float(os.environ.get("HEARTBEAT_INTERVAL_S", str(HEARTBEAT_INTERVAL_S)) or HEARTBEAT_INTERVAL_S)
        heartbeat_task = asyncio.create_task(
            v5_heartbeat_loop(
                agents,
                heartbeat_interval_s,
                state_writer,
                dry_run,
                client,
                bool(api_key and api_secret),
            )
        )
        btc_keepalive_task = asyncio.create_task(_btc_kline_keepalive(), name="v5-btc-keepalive")
        coverage_repair_task = asyncio.create_task(
            _coverage_tail_repair_loop(),
            name="v5-coverage-tail-repair",
        )
        major_trend_task: asyncio.Task | None = None
        try:
            from engine.live.major_trend_loop import major_trend_loop
            major_trend_task = asyncio.create_task(
                major_trend_loop(
                    agents,
                    client,
                    state_dir=getattr(state_writer, "_dir", None),
                    symbols=list(agents.keys()),
                ),
                name="v5-major-trend",
            )
        except Exception as _e:
            EXCEPTION_LOG.record("main.start_major_trend", _e)
            major_trend_task = None
        order_worker_task: asyncio.Task | None = None
        try:
            from engine.live.order_worker import start_order_worker_task
            order_worker_task = start_order_worker_task(
                agents=agents,
                state_writer=state_writer,
                client=client,
                state_dir=getattr(state_writer, "_dir", None),
            )
        except Exception as _e:
            EXCEPTION_LOG.record("main.start_order_worker", _e)
            order_worker_task = None
        snapshot_task: asyncio.Task | None = None
        try:
            snap_interval_s = float(os.environ.get("V5_SNAPSHOT_PUBLISH_INTERVAL_S", str(heartbeat_interval_s)) or heartbeat_interval_s)
        except Exception:
            snap_interval_s = float(heartbeat_interval_s)
        snap_interval_s = max(2.0, float(snap_interval_s))

        async def _snapshot_publisher_loop() -> None:
            last_balance_sync_ts = 0.0
            last_balance_log_ts = 0.0
            while True:
                try:
                    await asyncio.sleep(snap_interval_s)
                except asyncio.CancelledError:
                    break
                try:
                    active_symbols = set(agents.keys())
                    now1 = float(time.time())
                    bc = balance_client or client
                    if bc and bool(api_key and api_secret):
                        try:
                            bal_interval_s = float(os.environ.get("V5_BALANCE_PUBLISH_INTERVAL_S", "20") or 20)
                        except Exception:
                            bal_interval_s = 20.0
                        bal_interval_s = max(10.0, float(bal_interval_s))
                        if now1 - last_balance_sync_ts >= bal_interval_s:
                            last_balance_sync_ts = now1
                            try:
                                tmo = float(os.environ.get("ACCOUNT_TIMEOUT_S", "20") or 20)
                            except Exception:
                                tmo = 20.0
                            tmo = max(8.0, float(tmo))
                            info = None
                            try:
                                info = await asyncio.wait_for(bc.get_account_info(), timeout=tmo)
                            except Exception as e:
                                info = None
                                try:
                                    retry_tmo = max(tmo, float(os.environ.get("ACCOUNT_RETRY_TIMEOUT_S", "25") or 25))
                                except Exception:
                                    retry_tmo = max(tmo, 25.0)
                                try:
                                    await asyncio.sleep(0.35)
                                    info = await asyncio.wait_for(bc.get_account_info(), timeout=retry_tmo)
                                except Exception as e2:
                                    e = e2
                                    info = None
                                if info is None:
                                    err_s = str(e).strip() or "account_info_timeout"
                                    if now1 - last_balance_log_ts >= 60.0:
                                        last_balance_log_ts = now1
                                        logger.warning("[Balance] publish failed: %s", err_s)
                                    try:
                                        state_writer._state.balance = mark_balance_sync_failed(
                                            state_writer._state.balance,
                                            "account_info_timeout_using_cache" if err_s else "account_info_unavailable",
                                        )
                                    except Exception as _e:
                                        EXCEPTION_LOG.record("main.snapshot_balance_fail_mark", _e)
                            if isinstance(info, dict) and info:
                                try:
                                    wallet_balance = float(info.get("totalWalletBalance", 0) or 0.0)
                                except Exception:
                                    wallet_balance = 0.0
                                try:
                                    if float(getattr(state_writer._state.balance, "initial_balance", 0.0) or 0.0) <= 0.0 and wallet_balance > 0.0:
                                        state_writer._state.balance.initial_balance = float(wallet_balance)
                                except Exception as _e:
                                    EXCEPTION_LOG.record("main.snapshot_balance_update", _e)
                                try:
                                    state_writer._state.balance = AccountBalance(
                                        total_balance=float(wallet_balance),
                                        available_balance=float(info.get("availableBalance", 0) or 0.0),
                                        margin_used=float(info.get("totalInitialMargin", 0) or 0.0),
                                        unrealized_pnl=float(info.get("totalUnrealizedProfit", 0) or 0.0),
                                        margin_ratio=float(info.get("totalMaintMargin", 0) or 0.0)
                                        / float(info.get("totalMarginBalance", 1) or 1),
                                        initial_balance=float(getattr(state_writer._state.balance, "initial_balance", 0.0) or 0.0),
                                        timestamp=float(now1),
                                        sync_ok=True,
                                        sync_error="",
                                    )
                                except Exception as _e:
                                    EXCEPTION_LOG.record("main.snapshot_balance_publish", _e)
                            elif info is None:
                                pass
                            else:
                                if now1 - last_balance_log_ts >= 60.0:
                                    last_balance_log_ts = now1
                                    logger.warning("[Balance] publish skipped (account_info unavailable)")
                                    try:
                                        state_writer._state.balance = mark_balance_sync_failed(
                                            state_writer._state.balance, "account_info_unavailable"
                                        )
                                    except Exception as _e:
                                        EXCEPTION_LOG.record("main.snapshot_balance_unavailable_mark", _e)
                    for sym, agent in list(agents.items()):
                        try:
                            status = agent.get_status()
                            trader_state = None
                            try:
                                trader_state = agent.trader.get_state() if getattr(agent, "trader", None) is not None else None
                            except Exception:
                                trader_state = None
                            if isinstance(trader_state, dict) and trader_state:
                                v5_state = trader_state
                            else:
                                v5_state = status.get("v5_state", {}) or {}
                            indicators = (v5_state.get("indicators", {}) or {}) if isinstance(v5_state, dict) else {}
                            omega_display = float((indicators.get("omega", 0.0) if indicators else 0.0) or 0.0)
                            try:
                                kappa_display = float((indicators.get("kappa_mom5", 0.0) if indicators else 0.0) or 0.0)
                            except Exception:
                                kappa_display = 0.0
                            try:
                                atr_14 = float((indicators.get("atr", 0.0) if indicators else 0.0) or 0.0)
                            except Exception:
                                atr_14 = 0.0
                            try:
                                volume = float((indicators.get("bar_volume", 0.0) if indicators else 0.0) or 0.0)
                            except Exception:
                                volume = 0.0
                            try:
                                entity = float((indicators.get("turnover_ratio_20", indicators.get("v_ratio", 0.0)) if indicators else 0.0) or 0.0)
                            except Exception:
                                entity = 0.0
                            try:
                                bar_count = int(getattr(agent.trader, "bar_count", 0) or status.get("bar_count", 0) or 0)
                            except Exception:
                                bar_count = int(status.get("bar_count", 0) or 0)
                            try:
                                last_price = float(getattr(agent.trader, "_cur_price", 0.0) or status.get("last_price", 0.0) or 0.0)
                            except Exception:
                                last_price = float(status.get("last_price", 0.0) or 0.0)
                            last_signal = "NONE"
                            last_reject_reason = ""
                            try:
                                for _sig in reversed(state_writer._state.signals):
                                    if _sig.symbol != sym:
                                        continue
                                    last_signal = str(getattr(_sig, "action", "") or "").strip().upper() or "V5"
                                    if str(getattr(_sig, "action", "") or "").lower() in {"rejected", "cooldown", "pending", "filtered"}:
                                        last_reject_reason = str(getattr(_sig, "reject_reason", "") or "")
                                    break
                            except Exception:
                                last_signal = "NONE"
                                last_reject_reason = ""
                            sym_u = str(sym).upper().strip()
                            snap0 = state_writer._state.agents.get(sym_u)
                            if snap0 is None:
                                snap0 = dash_state.AgentSnapshot(symbol=sym_u)
                            px = float(last_price or 0.0) if float(last_price or 0.0) > 0 else float(getattr(snap0, "price", 0.0) or 0.0)
                            snap = replace(
                                snap0,
                                symbol=sym_u,
                                ready=bool(status.get("ready", False)),
                                bar_count=int(bar_count),
                                price=float(px),
                                omega=float(omega_display),
                                kappa=float(kappa_display),
                                entity=float(entity),
                                atr_14=float(atr_14),
                                volume=float(volume),
                                last_signal=str(last_signal),
                                last_reject_reason=str(last_reject_reason),
                                v5_state=v5_state if isinstance(v5_state, dict) else {},
                                timestamp=float(now1),
                            )
                            state_writer.update_agent(snap)
                        except Exception as _e:
                            EXCEPTION_LOG.record("main.snapshot_agent_update", _e)
                            continue
                    state_writer._state.agents = {sym: snap for sym, snap in state_writer._state.agents.items() if sym in active_symbols}
                    state_writer._state.dry_run = dry_run
                    state_writer.flush()
                except Exception:
                    try:
                        state_writer.flush()
                    except Exception as _e:
                        EXCEPTION_LOG.record("main.snapshot_flush", _e)

        snapshot_task = asyncio.create_task(_snapshot_publisher_loop())
         
        # Initial state flush before starting stability check
        logger.info("[StateStability] Pre-flush check...")
        state_writer.flush()
        logger.info("[StateStability] Pre-flush complete")
         
        stability_enabled = str(os.environ.get("STATE_STABILITY_ENABLED", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}
        state_dir = Path(getattr(state_writer, "_dir", DASHBOARD_STATE_DIR))
        state_json_exists = (state_dir / "state.json").exists()
        stability_fatal = str(os.environ.get("STATE_STABILITY_FATAL", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
        logger.info("[StateStability] using state_dir: %s", state_dir)
        logger.info("[StateStability] state.json exists: %s", state_json_exists)
        if not state_json_exists:
            stability_enabled = False
            logger.info("[StateStability] Skipping - no existing state.json")
        stability_sec = int(float(os.environ.get("STATE_STABILITY_SEC", "60") or 60))
        stability_interval_sec = int(float(os.environ.get("STATE_STABILITY_INTERVAL_SEC", "10") or 10))
        stability_warmup_sec = float(os.environ.get("STATE_STABILITY_WARMUP_SEC", "5") or 5)

        if stability_enabled and stability_sec > 0:
            await asyncio.sleep(stability_warmup_sec)
            logger.info("=" * 60)
            logger.info(
                "[StateStability] 开始状态落盘自检 (%ds, interval=%ds)...",
                stability_sec,
                stability_interval_sec,
            )
            stability_result = await asyncio.to_thread(
                verify_state_stability,
                state_dir=state_dir,
                duration_sec=stability_sec,
                check_interval_sec=stability_interval_sec,
            )
            if not stability_result["stable"]:
                logger.error("[StateStability] ❌ 自检失败! 状态落盘不稳定，实盘不安全")
                logger.error("[StateStability] writer_dir=%s，请检查 state.json 写入是否有问题", state_dir)
                if stability_fatal:
                    logger.error("[StateStability] fatal mode enabled, shutting down trading system")
                    if heartbeat_task:
                        heartbeat_task.cancel()
                        try:
                            await heartbeat_task
                        except asyncio.CancelledError:
                            pass
                    return
                logger.warning("[StateStability] non-fatal mode: continuing to run despite stability failure")
            logger.info("[StateStability] ✅ 自检通过! 状态落盘稳定，可以继续")
        else:
            logger.info("[StateStability] 已跳过状态落盘自检 (STATE_STABILITY_ENABLED=%s, STATE_STABILITY_SEC=%s)", os.environ.get("STATE_STABILITY_ENABLED", "1"), os.environ.get("STATE_STABILITY_SEC", "60"))

        feed_mode = str(os.environ.get("V5_LIVE_FEED_MODE", "auto") or "auto").strip().lower()
        ws_disabled = _truthy_env("V5_DISABLE_WS", "0")
        use_ws = (not ws_disabled) and (feed_mode in {"auto", "ws", "websocket"})
        if feed_mode in {"rest", "poll", "rest_poll"}:
            use_ws = False
        if use_ws and feed_mode == "auto":
            ok = await _ws_preflight_ok(testnet=testnet)
            if not ok:
                logger.warning("WebSocket preflight failed (%s). Falling back to REST kline polling.", FUTURES_WS_URL if not testnet else TESTNET_WS_URL)
                use_ws = False

        # Start live feed
        try:
            if use_ws:
                logger.info("Starting WebSocket stream for %d symbols...", len(agents))
                await ws_manager.start()
            else:
                logger.warning("Starting REST kline polling for %d symbols...", len(agents))
                await _rest_kline_poller()
        except asyncio.CancelledError:
            logger.info("V5 Trading system shutting down...")
        finally:
            # Cancel heartbeat task
            if heartbeat_task:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass
            if btc_keepalive_task:
                btc_keepalive_task.cancel()
                try:
                    await btc_keepalive_task
                except asyncio.CancelledError:
                    pass
            if coverage_repair_task:
                coverage_repair_task.cancel()
                try:
                    await coverage_repair_task
                except asyncio.CancelledError:
                    pass
            if relative_btc_matrix_task:
                relative_btc_matrix_task.cancel()
                try:
                    await relative_btc_matrix_task
                except asyncio.CancelledError:
                    pass
            if snapshot_task:
                snapshot_task.cancel()
                try:
                    await snapshot_task
                except asyncio.CancelledError:
                    pass
            if order_worker_task:
                order_worker_task.cancel()
                try:
                    await order_worker_task
                except asyncio.CancelledError:
                    pass
            if major_trend_task:
                major_trend_task.cancel()
                try:
                    await major_trend_task
                except asyncio.CancelledError:
                    pass
            # Stop WebSocket
            if ws_manager:
                try:
                    await ws_manager.stop()
                except asyncio.CancelledError:
                    pass
            if balance_client:
                try:
                    await balance_client.__aexit__(None, None, None)
                except Exception as _e:
                    EXCEPTION_LOG.record("main.balance_client_cleanup", _e)
            if market_data_client:
                try:
                    await market_data_client.__aexit__(None, None, None)
                except Exception as _e:
                    EXCEPTION_LOG.record("main.market_data_client_cleanup", _e)
            logger.info("V5 Trading system stopped.")

