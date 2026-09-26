"""Live runtime env pinning — keep start_live14 / parity settings over .env.

`cli.py` loads `.env` with override=True, which can undo values set by
`scripts/start_live14.ps1`. When `V5_LIVE_CONFIG_PIN=1`, snapshot pinned keys
before dotenv and restore them after.
"""

from __future__ import annotations

import os
from typing import Iterable

# Keys that start_live14.ps1 sets for parity + risk; restored after dotenv.
LIVE_PINNED_KEYS: tuple[str, ...] = (
    "V5_LIVE_CONFIG_PIN",
    "V5_STRATEGY_PARITY_MODE",
    "OPEN_ALLOW_TIERS",
    "V5_DAILY_LOSS_BREAKER_ENABLE",
    "V5_DAILY_LOSS_LIMIT_PCT",
    "V5_KILL_SWITCH_ENABLE",
    "V5_KILL_SWITCH_MAX_DRAWDOWN_PCT",
    "V5_KILL_SWITCH_MAX_PARITY_GAP_PCT",
    "V5_KAPPA_MIN_PERIODS",
    "V5_OPEN_MAX_OMEGA",
    "V5_OPEN_MIN_OMEGA",
    "V5_LIVE_CONFIRM_BARS_MAX",
    "V5_LIVE_CONFIRM_BARS_S",
    "V5_HERMES_STOPLOSS_ENABLE",
    "V5_HERMES_TAKEPROFIT_ENABLE",
    "V5_HERMES_ENTRY_AUDIT_ENABLE",
    "V5_HERMES_TP_AUDIT_DD_PCT",
    "V5_HERMES_TP_DD_STEP_PCT",
    "V5_HERMES_TP_FORCE_EXIT_DD_PCT",
    "V5_CAPITAL_LEV_EXTREME",
    "V5_CAPITAL_LEV_MAX",
    "V5_RISK_FAIL_CLOSED",
    "V5_MAX_CONCURRENT_POSITIONS",
    "V5_MAX_SAME_DIRECTION",
    "TREND_MAX_MARGIN_FRAC",
    "V5_REGIME_CONSERVATIVE_ENFORCE",
    "V5_REGIME_ROUTER_SHADOW",
    "V5_REGIME_ROUTER_ENFORCE",
    "V5_REGIME_ROUTER_TREND_OPENS",
    "V5_FAST_TREND_SEARCH_SHADOW",
    "V5_FAST_TREND_ENTRY_ENABLE",
    "V5_TREND_SHADOW",
    "V5_CAP_CULL_PAUSE_CONSERVATIVE",
    "V5_TREND_MIN_OMEGA",
    "V5_GRM_WALLET_SCALE_ENABLE",
    "V5_GRM_WALLET_SCALE_REF",
    "V5_GRM_WALLET_SCALE_MIN",
    "V5_BACKTEST_FUNDING_ENABLE",
    "V5_BACKTEST_FUNDING_RATE_8H",
    "V5_BACKTEST_FUNDING_INTERVAL_BARS",
    "HISTORY_KLINES_LIMIT",
    "V5_HTF_WARMUP_BARS",
    "V5_ORTHOGONAL_SHADOW",
    "V5_ORTHOGONAL_ENFORCE",
    "V5_ORTHOGONAL_P1",
    "V5_ORTHOGONAL_P2",
    "V5_PORTFOLIO_REGIME_SHADOW",
    "V5_PORTFOLIO_REGIME_ENFORCE",
    "V5_POSITION_CONTINUITY_SHADOW",
    "V5_POSITION_CONTINUITY_ENFORCE",
    "V5_HARD_EVENT_SHADOW",
    "V5_PORTFOLIO_MODE_SHADOW",
    "V5_PORTFOLIO_MODE_ENFORCE",
    "V5_MAJOR_TREND_ENABLE",
    "V5_MAJOR_TREND_POLL_S",
    "V5_MAJOR_TREND_IMPULSE",
    "V5_MAJOR_TREND_WINDOW_S",
    "BINANCE_TIME_RESYNC_INTERVAL_S",
    "BINANCE_TIME_SYNC_SAMPLES",
    "V5_ALLOW_BTC_TRADING",
    "V5_SKIP_EXCHANGE_SETUP",
    "EXCHANGE_SETUP_TIMEOUT_S",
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
    "V5_BTC_REV_H1_BREAK",
    "V5_BTC_REV_H1_STRONG",
    "V5_BTC_REV_SHARP_3M",
    "V5_BTC_REV_SHARP_3M_STRONG",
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
    "V5_MR_DRIFT_BLOCK_ENABLE",
    "V5_MR_DRIFT_MIN_VALID",
    "V5_MR_DRIFT_SHARE",
    "V5_TREND_LATE_BARS",
    "V5_P0_DIRECTIONAL_GUARD",
    "V5_P0_GUARD_ON_SHARE",
    "V5_P0_GUARD_OFF_SHARE",
    "V5_P0_GUARD_ON_WINDOWS",
    "V5_P0_GUARD_OFF_WINDOWS",
    "V5_P0_GUARD_MIN_VALID",
    "V5_P0_GUARD_MEDIAN_MIN",
    "V5_P0_BTC_RET_MIN",
    "V5_P0_BTC_ALIGN_SHARE",
    "V5_P0_BTC_ALIGN_UNIVERSE",
    "V5_P0_RETRACE_MIN",
    "V5_P0_GRIND_SHARE",
    "V5_COUNTER_CULL_ENABLE",
    "V5_WEAK_BIAS_COUNTER_MAX",
    "V5_OSCILLATING_TREND_BLOCK_COUNTER",
    "V5_POSITION_CONTINUITY_SHADOW",
    "V5_POSITION_CONTINUITY_ENFORCE",
    "V5_PORTFOLIO_MODE_SHADOW",
    "V5_PORTFOLIO_CLOCK_SYMBOL",
    "V5_PORTFOLIO_LOCK_CHECKPOINTS",
    "V5_PORTFOLIO_RELEASE_CHECKPOINTS",
    "V5_TREND_ATTACK_LEV_ENABLE",
    "V5_P0_TREND_LEV_CAP",
    "V5_OPEN_MIN_LEVERAGE",
    "V5_P0_RANGE_DISAGREE_OMEGA",
    "V5_P0_RANGE_DISAGREE_COUNTER_OMEGA",
    "V5_P0_TREND_REQUIRE_INVALIDATION",
    "V5_P0_ALIGNED_MR",
    "V5_P0_ALIGNED_MR_MAX",
    "V5_P0_ALIGNED_MR_SIZE_MULT",
    "V5_P0_OFF_EDGE_MULT",
    "V5_P0_OFF_EDGE_CAP",
    "V5_P0_MR_PREMISE",
    "V5_P0_MR_PREMISE_LEDGER",
    "V5_P0_OFF_EDGE_ENABLE",
    "V5_MAJOR_TREND_MAX_LAG_S",
    "WS_POLL_FALLBACK",
    "V5_OPEN_LEVERAGE_TIMEOUT_S",
    "V5_OPEN_LEVERAGE_RETRIES",
    "V5_OPEN_LEVERAGE_RETRY_S",
    "V5_OPEN_BALANCE_TIMEOUT_S",
    "V5_OPEN_BALANCE_RETRIES",
    "V5_OPEN_BALANCE_CACHE_MAX_AGE_S",
    "V5_OPEN_BALANCE_PREFER_CACHE_AGE_S",
    "BINANCE_HTTP_TIMEOUT_CONNECT",
    "V5_COVERAGE_REPAIR_CONCURRENCY",
    "V5_REST_KLINE_POLL_SEC",
    "V5_REST_KLINE_TIMEOUT_SEC",
    "V5_BTC_KLINE_KEEPALIVE_SEC",
    "V5_JUDGMENT_ROUTER",
    "V5_JUDGMENT_ROUTER_ROUTE",
    "V5_JUDGMENT_ROUTER_EXIT",
)


def config_pin_enabled() -> bool:
    return str(os.environ.get("V5_LIVE_CONFIG_PIN", "0") or "0").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def snapshot_pinned_env(keys: Iterable[str] | None = None) -> dict[str, str]:
    out: dict[str, str] = {}
    for k in keys or LIVE_PINNED_KEYS:
        if k in os.environ:
            out[k] = str(os.environ[k])
    return out


def restore_pinned_env(pinned: dict[str, str]) -> None:
    for k, v in pinned.items():
        os.environ[k] = v


def apply_parity_defaults_if_missing() -> None:
    """When parity mode is on, fill unset risk/parity keys (does not override pin)."""
    if not str(os.environ.get("V5_STRATEGY_PARITY_MODE", "0") or "0").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }:
        return
    defaults = {
        "OPEN_ALLOW_TIERS": "SAB",
        "V5_DAILY_LOSS_BREAKER_ENABLE": "1",
        "V5_KAPPA_MIN_PERIODS": "480",
        "V5_OPEN_MAX_OMEGA": "25",
        "V5_LIVE_CONFIRM_BARS_MAX": "8",
        "V5_KILL_SWITCH_ENABLE": "1",
        "V5_RISK_FAIL_CLOSED": "1",
        "V5_CAPITAL_LEV_MAX": "30",
        "V5_GRM_WALLET_SCALE_ENABLE": "1",
        "V5_GRM_WALLET_SCALE_REF": "7000",
        "V5_GRM_WALLET_SCALE_MIN": "0.12",
        "V5_BACKTEST_FUNDING_ENABLE": "1",
        "V5_BACKTEST_FUNDING_RATE_8H": "0.0001",
        "HISTORY_KLINES_LIMIT": "1500",
        "V5_HTF_WARMUP_BARS": "1500",
    }
    for k, v in defaults.items():
        if not str(os.environ.get(k, "") or "").strip():
            os.environ[k] = v


ROUTER_INVARIANT_KEYS: tuple[str, ...] = (
    "V5_REGIME_ROUTER_SHADOW",
    "V5_REGIME_ROUTER_ENFORCE",
    "V5_REGIME_ROUTER_TREND_OPENS",
    "V5_FAST_TREND_SEARCH_SHADOW",
    "V5_FAST_TREND_ENTRY_ENABLE",
    "V5_TREND_SHADOW",
    "V5_TREND_MIN_OMEGA",
    "V5_REGIME_CONSERVATIVE_ENFORCE",
    "V5_ORTHOGONAL_SHADOW",
    "V5_ORTHOGONAL_ENFORCE",
    "V5_ORTHOGONAL_P1",
    "V5_ORTHOGONAL_P2",
    "V5_PORTFOLIO_REGIME_SHADOW",
    "V5_PORTFOLIO_REGIME_ENFORCE",
    "V5_MAJOR_TREND_ENABLE",
)


def snapshot_router_invariants() -> dict[str, str]:
    """Always snapshot start-script router keys (even if V5_LIVE_CONFIG_PIN=0)."""
    return snapshot_pinned_env(ROUTER_INVARIANT_KEYS)


def restore_router_invariants(pre_dotenv: dict[str, str]) -> None:
    """Re-apply router keys that existed before dotenv so they cannot silently disappear."""
    restore_pinned_env(pre_dotenv)
