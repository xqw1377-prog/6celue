"""run_env.json 扩展字段：集中记录影响实盘/风控的关键环境变量，便于回放对齐。"""

from __future__ import annotations

import os
import sys
from typing import Any

# 与 main_v5 启动写入的 keys 合并（去重由调用方保证）
RUN_ENV_EXTRA_KEYS: tuple[str, ...] = (
    "STRATEGY_PARITY_MODE",
    "V5_PURE_EXECUTOR",
    "V5_EXECUTE_STRATEGY_ONLY",
    "V5_DISABLE_TRADECHAIN_RISK",
    "V5_ACTIVE_SYMBOLS",
    "V5_DISABLED_SYMBOLS",
    "V5_STATE_DIR",
    "V5_POST_ORDER_RECONCILE_ON_ERROR",
    "V5_POST_ORDER_RECONCILE_CLOSE",
    "V5_POST_ORDER_RECONCILE_DELAY_S",
    "V5_RECONCILE_OPEN_ON_ANY_ERROR",
    "V5_RECONCILE_CLOSE_ON_ANY_ERROR",
    "V5_POST_ORDER_RECONCILE_REDUCE",
    "V5_RECONCILE_REDUCE_ON_ANY_ERROR",
    "V5_POST_ORDER_RECONCILE_STOP",
    "V5_RECONCILE_STOP_ON_ANY_ERROR",
    "V5_POST_ORDER_RECONCILE_TP",
    "V5_RECONCILE_TP_ON_ANY_ERROR",
    "PROTECTIVE_RESTORE_COOLDOWN_S",
    "BINANCE_MAX_CONCURRENCY",
    "BINANCE_MIN_REQUEST_INTERVAL_MS",
    "BINANCE_RETRY_MAX",
    "BINANCE_DIAG_LOG_PATH",
    "V5_SHADOW_DC_ENABLE",
    "V5_REGIME_ROUTER_SHADOW",
    "V5_REGIME_ROUTER_ENFORCE",
    "V5_REGIME_ROUTER_TREND_OPENS",
    "V5_TREND_MIN_OMEGA",
    "V5_PARITY_CLOSE_EXCHANGE_POSITIONS",
    "V5_CAPITAL_LAYER_SHADOW",
    "V5_CAPITAL_LAYER_ENFORCE",
    "V5_CAPITAL_RESERVE_PCT",
    "V5_CAPITAL_ACTIVE_PCT",
    "V5_CAPITAL_MAX_MARGIN_PCT",
    "V5_CAPITAL_SLOT_MARGIN_MIN",
    "V5_CAPITAL_SLOT_MARGIN_MAX",
    "V5_CAPITAL_MAX_POSITIONS",
    "V5_CAPITAL_LEV_DEFENSE",
    "V5_CAPITAL_LEV_NORMAL",
    "V5_CAPITAL_LEV_ATTACK",
    "V5_CAPITAL_LEV_EXTREME",
    "V5_MAX_CONCURRENT_POSITIONS",
    "V5_MAX_SAME_DIRECTION",
    "V5_REGIME_CONSERVATIVE_ENFORCE",
    "V5_HERMES_ENTRY_AUDIT_USE_LLM",
    "V5_HERMES_MIDNIGHT_USE_LLM",
    "V5_HERMES_AUDIT_ASYNC_ENABLE",
    "V5_HERMES_ASYNC_WORKERS",
    "V5_HERMES_ASYNC_MAX_INFLIGHT",
    "V5_HERMES_STOPLOSS_FORCE_EXIT_STEP",
    "V5_HERMES_STOPLOSS_ENABLE",
    "V5_HERMES_TAKEPROFIT_ENABLE",
    "V5_DAILY_LOSS_LIMIT_PCT",
    "V5_DAILY_LOSS_BREAKER_ENABLE",
    "V5_OPEN_MIN_OMEGA",
    "V5_TREND_MIN_OMEGA",
    "V5_REGIME_ROUTER_SHADOW",
    "V5_REGIME_ROUTER_ENFORCE",
    "V5_REGIME_ROUTER_TREND_OPENS",
    "V5_REGIME_CONSERVATIVE_ENFORCE",
    "V5_POSITION_CONTINUITY_SHADOW",
    "V5_POSITION_CONTINUITY_ENFORCE",
    "V5_HARD_EVENT_SHADOW",
    "V5_PORTFOLIO_MODE_SHADOW",
    "V5_PORTFOLIO_MODE_ENFORCE",
    "V5_OPEN_MIN_OMEGA_FLAT",
    "V5_OPEN_MIN_OMEGA_TIER_B",
    "V5_RVR_ENTITY_MULT",
    "V5_ROTATION_ALLOW_WEAK",
    "V5_ROTATION_MIN_HOLD_MIN",
    "V5_MAX_CONCURRENT_POSITIONS",
    "V5_MAX_SAME_DIRECTION",
    "V5_FLAT_ALLOW_TIER_S",
    "V5_LIVE_CONFIRM_BARS_MAX",
    "V5_LIVE_CONFIRM_BARS_S",
    "V5_LIVE_RISK_PCT",
    "V5_TREND_RISK_PCT",
    "V5_RISK_TAKER_FEE",
    "V5_RISK_STOP_SLIPPAGE",
    "V5_RISK_ENTRY_SLIPPAGE",
    "V5_RISK_SETTLE_GRACE_S",
    "V5_RISK_RECONCILE_MIN_AGE_S",
    "V5_RISK_UNKNOWN_EVIDENCE_S",
    "V5_RISK_EQUITY_SETTLE_S",
    "V5_EXIT_INTENT_TTL_S",
    "V5_RISK_HEADROOM_BUFFER_USD",
    "V5_RISK_HEADROOM_BUFFER_PCT",
    "V5_TREND_MAX_OPENS_PER_WINDOW",
    "V5_TREND_OPEN_WINDOW_S",
    "V5_TREND_MAX_SAME_SIDE",
    "V5_TREND_EPISODE_WINDOW_S",
    "V5_TREND_EPISODE_LOSS_PCT",
    "V5_SL_COOLDOWN_SAME_SIDE_ONLY",
    "OPEN_ALLOW_TIERS",
    "SIGNAL_TIER_A_OMEGA",
    "SIGNAL_TIER_S_OMEGA",
    "V5_LEVERAGE_TIER_S",
    "V5_LEVERAGE_TIER_A",
    "V5_LEVERAGE_TIER_B",
    "V5_LEVERAGE_MAX",
    "V5_OPEN_MIN_LEVERAGE",
    "V5_P0_TREND_LEV_CAP",
    "V5_P0_RANGE_DISAGREE_OMEGA",
    "V5_P0_RANGE_DISAGREE_COUNTER_OMEGA",
    "V5_ROTATION_ENABLE",
    "V5_FLAT_BLOCK_ALL",
    "V5_REQUIRE_BTC_TREND",
    "V5_BLOCK_COUNTER_TREND",
    "V5_REQUIRE_SYMBOL_ALIGN",
    "V5_OPEN_MAX_OMEGA",
    "V5_SPES_V31_ENABLE",
    "V5_LIVE_MARGIN_LOSS_EXIT_PCT",
    "V5_MARGIN_EXIT_REF_LEVERAGE",
    "V5_GHOST_GUARD_CONFIRM_BARS",
    "V5_GHOST_GUARD_EXEMPT_OMEGA",
    "V5_OMEGA_UNSTABLE_MULT",
    "V5_KAPPA_MIN_PERIODS",
    "V5_GEAR_LOCK_MIN_START_PCT",
    "MIN_BARS_BEFORE_TRADING",
    "HISTORY_KLINES_LIMIT",
    "V5_HTF_WARMUP_BARS",
    "V5_LIVE_CONFIG_PIN",
    "V5_STRATEGY_PARITY_MODE",
    "V5_KILL_SWITCH_ENABLE",
    "V5_BTC_REVERSAL_MIN_HOLD_BARS",
    "V5_BTC_REVERSAL_FORCE_EXIT_MIN_HOLD_BARS",
    "V5_COUNTER_TREND_BE_MIN_R",
    "V5_BTC_SHOCK_REVERSAL_ENABLE",
    "V5_BTC_SHOCK_ABS_FLOOR",
    "V5_BTC_SHOCK_SIGMA_K",
    "V5_BTC_SHOCK_VOL_RATIO",
    "V5_BTC_SHOCK_BREADTH",
    "V5_ENGINE_HANDOVER_ENABLE",
    "V5_HANDOVER_DECISION_STALE_S",
    "V5_HANDOVER_TREND_DECAY_S",
    "V5_HANDOVER_CHOP_CONFIRM_S",
    "V5_BTC_REVERSAL_ENABLE",
    "V5_BTC_REV_DISP_15M",
    "V5_BTC_REV_DISP_30M",
    "V5_BTC_REV_VOL_EXPANSION",
    "V5_BTC_REV_BREADTH",
    "V5_BTC_REV_CONFIRMING_S",
    "V5_BTC_REV_CONFIRMED_S",
    "V5_BOOK_SPINE_ENABLE",
    "V5_BOOK_SPINE_OBS_S",
    "V5_BOOK_SPINE_ENTER_N",
    "V5_BOOK_SPINE_EXIT_N",
    "V5_BOOK_SPINE_BREADTH",
    "V5_BOOK_SPINE_STRONG_BREADTH",
    "V5_BOOK_SPINE_CN_FRESH_H",
    "V5_CN_SESSION_PCT",
    "V5_CN_BREADTH_ENABLE",
    "V5_CN_BREADTH_MIN_SAME",
    "V5_CN_BREADTH_MIN_VALID",
    "V5_CN_BREADTH_DEAD_PCT",
    "V5_CN_BREADTH_REVERSE_OMEGA_MULT",
    "V5_GRM_ATR_LEVERAGE_TARGET_PCT",
    "V5_GRM_ATR_LEVERAGE_MIN_SCALE",
    "VPE_DECISION_ENABLE",
    "VPE_ALLOW_FOLLOW",
    "VPE_FOLLOW_REQUIRES_BTC",
    "VPE_V_REV_MIN",
    "VPE_K_REV_MAX",
    "VPE_E_REV_MAX",
    "VPE_K_TREND_MIN",
    "VPE_E_TREND_MIN",
    "VPE_V_VAC_MAX",
    "VPE_K_VAC_MIN",
    "VPE_E_VAC_MIN",
    "VPE_POST_OMEGA_MODE",
    "VPE_POST_OMEGA_MULT",
    "VPE_POST_OMEGA_LOW_MULT",
    "VPE_POST_OMEGA_HIGH_MULT",
    "VPE_POST_VOL_DISABLE",
    "VPE_POST_VOL_MULT",
    "VPE_POST_VOL_MAX",
    "HERMES_LLM_MODEL",
    "V5_HERMES_LLM_MODEL",
    "HERMES_LLM_FALLBACK",
    "DEEPSEEK_BASE_URL",
    "BAI_BASE_URL",
    "RESTRICTED_BOOT",
    "V5_TREND_SHADOW",
    "V5_FAST_TREND_SEARCH_SHADOW",
    "V5_FAST_TREND_ENTRY_ENABLE",
    "V5_RELATIVE_STRENGTH_OPEN_FILTER",
    "V5_RS_MATRIX_1M_ENABLE",
    "V5_RS_MATRIX_LIVE_SELECTION",
    "V5_RS_SELECTION_BATCH_SEC",
    "V5_RESTRICTED_PATCH_LOAD",
)


DOTENV_DRIFT_KEYS: tuple[str, ...] = (
    "OPEN_ALLOW_TIERS",
    "V5_OPEN_MIN_OMEGA",
    "V5_TREND_MIN_OMEGA",
    "V5_REGIME_ROUTER_SHADOW",
    "V5_REGIME_ROUTER_ENFORCE",
    "V5_REGIME_ROUTER_TREND_OPENS",
    "V5_RELATIVE_STRENGTH_OPEN_FILTER",
    "V5_RS_MATRIX_1M_ENABLE",
    "V5_RS_MATRIX_LIVE_SELECTION",
    "V5_RS_SELECTION_BATCH_SEC",
    "V5_REGIME_CONSERVATIVE_ENFORCE",
    "V5_OPEN_MIN_OMEGA_TIER_B",
    "V5_OPEN_MAX_OMEGA",
    "V5_RVR_ENTITY_MULT",
    "V5_MAX_CONCURRENT_POSITIONS",
    "V5_MAX_SAME_DIRECTION",
    "V5_FLAT_BLOCK_ALL",
    "V5_BLOCK_COUNTER_TREND",
    "V5_REQUIRE_SYMBOL_ALIGN",
    "V5_ROTATION_ENABLE",
    "V5_FLAT_ALLOW_TIER_S",
    "V5_LIVE_CONFIRM_BARS_MAX",
    "V5_LIVE_CONFIRM_BARS_S",
    "HISTORY_KLINES_LIMIT",
    "V5_HTF_WARMUP_BARS",
    "V5_KAPPA_MIN_PERIODS",
    "V5_GEAR_LOCK_MIN_START_PCT",
    "V5_LIVE_RISK_PCT",
)


def history_klines_limit(default: int = 800) -> int:
    """Warmup bar count for live init (Binance klines max 1500 per request)."""
    try:
        n = int(float(os.environ.get("HISTORY_KLINES_LIMIT", str(default)) or default))
    except (TypeError, ValueError):
        n = int(default)
    try:
        htf = int(float(os.environ.get("V5_HTF_WARMUP_BARS", "0") or 0))
    except (TypeError, ValueError):
        htf = 0
    if htf > 0:
        n = max(n, htf)
    # 72h HTF needs ~1440 3m bars; cap at exchange/API limit.
    return max(480, min(n, 1500))


def parse_dotenv(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        raw = open(path, "r", encoding="utf-8").read()
    except OSError:
        return out
    for line in raw.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        key = k.strip()
        if not key:
            continue
        val = v.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
            val = val[1:-1]
        out[key] = val
    return out


def dotenv_drift(
    run_env: dict[str, Any],
    dotenv: dict[str, str],
    keys: tuple[str, ...] | None = None,
    *,
    respect_config_pin: bool = True,
) -> list[dict[str, str]]:
    """Compare live snapshot vs disk .env. Empty run_env value vs set dotenv is drift."""
    skip: set[str] = set()
    pinned_keys: set[str] = set()
    pin_on = False
    if respect_config_pin:
        from engine.live.runtime_pin import LIVE_PINNED_KEYS

        pinned_keys = set(LIVE_PINNED_KEYS)
        pin_on = str(
            run_env.get("V5_LIVE_CONFIG_PIN", "") or os.environ.get("V5_LIVE_CONFIG_PIN", "") or ""
        ).strip().lower() in {
            "1", "true", "yes", "y", "on",
        }
        if pin_on:
            skip = pinned_keys

    mismatches: list[dict[str, str]] = []
    for k in keys or DOTENV_DRIFT_KEYS:
        if k in skip:
            continue
        disk = str(dotenv.get(k, "")).strip()
        if not disk:
            continue
        live = str(run_env.get(k, "")).strip()
        if live != disk:
            mismatches.append({"key": k, "run_env": live, "dotenv": disk})

    if respect_config_pin and mismatches and not pin_on:
        if all(str(m.get("key") or "") in pinned_keys for m in mismatches):
            return []

    return mismatches


def enrich_run_env_boot_metadata(run_env: dict[str, Any], *, state_dir: Any = None) -> None:
    """PID, boot time, and restricted-boot contract fingerprint (sanitized)."""
    import os
    import time

    run_env["process_pid"] = int(os.getpid())
    run_env["boot_wall_ts"] = time.time()
    run_env["boot_contract"] = {
        "RESTRICTED_BOOT": str(os.environ.get("RESTRICTED_BOOT", "") or ""),
        "DISABLE_NEW_OPENS": str(os.environ.get("DISABLE_NEW_OPENS", "") or ""),
        "V5_FAST_TREND_SEARCH_SHADOW": str(os.environ.get("V5_FAST_TREND_SEARCH_SHADOW", "") or ""),
        "V5_FAST_TREND_ENTRY_ENABLE": str(os.environ.get("V5_FAST_TREND_ENTRY_ENABLE", "") or ""),
        "V5_REGIME_ROUTER_TREND_OPENS": str(os.environ.get("V5_REGIME_ROUTER_TREND_OPENS", "") or ""),
        "V5_P0_TREND_LEV_CAP_STATUS": "DORMANT_NON_AUTHORITATIVE",
    }
    if state_dir is not None:
        run_env["state_dir"] = str(state_dir)


def merge_extra_run_env_keys(run_env: dict[str, Any], environ: dict[str, str] | None = None) -> None:
    env = environ if environ is not None else os.environ
    for k in RUN_ENV_EXTRA_KEYS:
        v = env.get(k)
        if v is not None and str(k).strip():
            run_env[str(k)] = str(v)
    run_env["runtime_python"] = sys.executable
    run_env["risk_flags"] = {
        "daily_quota_on": str(env.get("V5_DAILY_QUOTA_ENABLE", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
        "hermes_stoploss_llm": str(env.get("V5_HERMES_STOPLOSS_USE_LLM", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
        "hermes_takeprofit_llm": str(env.get("V5_HERMES_TAKEPROFIT_USE_LLM", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
        "disable_new_opens": str(env.get("DISABLE_NEW_OPENS", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
        or str(env.get("V5_RESTRICTED_PATCH_LOAD", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
        "pure_executor": str(env.get("V5_PURE_EXECUTOR", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
        "restricted_boot": str(env.get("RESTRICTED_BOOT", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
        "fast_trend_search_shadow": str(env.get("V5_FAST_TREND_SEARCH_SHADOW", "0") or "0").strip().lower()
        in {"1", "true", "yes", "y", "on"},
        "fast_trend_entry_enable": str(env.get("V5_FAST_TREND_ENTRY_ENABLE", "0") or "0").strip().lower()
        in {"1", "true", "yes", "y", "on"},
        "trend_opens": str(env.get("V5_REGIME_ROUTER_TREND_OPENS", "0") or "0").strip().lower()
        in {"1", "true", "yes", "y", "on"},
        "trend_lev_cap_status": "DORMANT_NON_AUTHORITATIVE",
    }
