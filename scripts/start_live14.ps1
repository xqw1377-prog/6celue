$ErrorActionPreference = 'Stop'

# Best-effort OS clock align. App still compensates remaining offset in-process.
# Never abort live start if w32tm needs elevation or NTP is unreachable.
$prevEap = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
  $w32 = Get-Service -Name W32Time -ErrorAction SilentlyContinue
  if ($w32 -and $w32.Status -ne 'Running') {
    Start-Service W32Time -ErrorAction SilentlyContinue
  }
  $resyncOut = & w32tm /resync /force 2>&1 | Out-String
  Write-Host ("[TimeSync] w32tm: " + $resyncOut.Trim())
} catch {
  Write-Host ("[TimeSync] OS resync skipped: " + $_.Exception.Message)
} finally {
  $ErrorActionPreference = $prevEap
}

$repo = Split-Path $PSScriptRoot -Parent
if (-not $env:V5_STATE_DIR -or $env:V5_STATE_DIR.Trim() -eq "") {
  $env:V5_STATE_DIR = (Join-Path $repo "state_live")
}
$env:V5_STRATEGY_PARITY_MODE = "1"
$env:V5_DASHBOARD_TZ_OFFSET_HOURS = "8"
# Never auto-close the system's own open positions on restart (adopt + manage instead).
$env:V5_PARITY_CLOSE_EXCHANGE_POSITIONS = "0"
$env:V5_DISABLE_TRADECHAIN_RISK = "1"
$env:V5_PURE_EXECUTOR = "1"
$env:V5_ALLOW_STATE_STRATEGY_PATHS = "1"
$env:V5_ALLOW_PROXY = "0"
$env:BINANCE_TRUST_ENV = "0"
$env:HTTP_PROXY = ""
$env:HTTPS_PROXY = ""
$env:ALL_PROXY = ""
$env:http_proxy = ""
$env:https_proxy = ""
$env:all_proxy = ""
$env:NO_PROXY = "127.0.0.1,localhost,.binance.com,.binancefuture.com,fapi.binance.com,testnet.binancefuture.com"
$env:no_proxy = $env:NO_PROXY
$env:BINANCE_MAX_CONCURRENCY = "3"
$env:BINANCE_MIN_REQUEST_INTERVAL_MS = "250"
$env:ACCOUNT_TIMEOUT_S = "20"
$env:ACCOUNT_RETRY_TIMEOUT_S = "25"
$env:ACCOUNT_SYNC_INTERVAL_S = "45"
$env:BINANCE_HTTP_TIMEOUT_TOTAL = "25"
$env:BINANCE_HTTP_TIMEOUT_CONNECT = "15"
$env:BINANCE_HTTP_TIMEOUT_SOCK_READ = "25"
$env:BINANCE_HTTP_FORCE_CLOSE = "1"
$env:BINANCE_PROBE_TIMEOUT_SEC = "20"
$env:BINANCE_PROBE_PER_HOST_SEC = "2.5"
$env:V5_STARTUP_HEARTBEAT_INTERVAL_S = "8"
$env:V5_FACT_CLOCK_SEC = "8"
$env:V5_LIVE_FEED_MODE = "rest"
$env:V5_DISABLE_WS = "1"
$env:V5_REST_KLINE_POLL_SEC = "12"
$env:V5_REST_KLINE_TIMEOUT_SEC = "6"
$env:V5_REST_KLINE_CONCURRENCY = "2"
$env:V5_BTC_KLINE_KEEPALIVE_SEC = "20"
$env:V5_COVERAGE_REPAIR_CONCURRENCY = "0"
$env:V5_STARTUP_WINDOW_REPAIR = "0"
$env:V5_OPEN_LEVERAGE_TIMEOUT_S = "25"
$env:V5_OPEN_LEVERAGE_RETRIES = "3"
$env:V5_OPEN_LEVERAGE_RETRY_S = "0.4"
$env:V5_OPEN_BALANCE_PREFER_CACHE_AGE_S = "45"
# REST is already the live feed. Heartbeat aiohttp kline fallback + urllib
# poll + FORCE_CLOSE saturates SSL and aborts set_leverage before orders.
$env:WS_POLL_FALLBACK = "0"
$env:WS_STALE_SEC = "120"
$env:WS_POLL_INTERVAL_SEC = "30"
$env:WS_POLL_MAX_SYMBOLS = "4"
$env:WS_POLL_CONCURRENCY = "1"
$env:WS_POLL_KLINES_TIMEOUT_S = "12"

$env:MAX_NOTIONAL_USD_PER_TRADE = "0"
$env:MAX_PROTECTIVE_ORDERS_PER_SYMBOL = "40"
$env:V5_LEVERAGE_TIER_S = "30"
$env:V5_LEVERAGE_TIER_A = "20"
$env:V5_LEVERAGE_TIER_B = "15"
$env:V5_LEVERAGE_MAX = "50"
$env:V5_OPEN_MIN_LEVERAGE = "10"
$env:V5_P0_RANGE_DISAGREE_OMEGA = "2.5"
$env:V5_P0_RANGE_DISAGREE_COUNTER_OMEGA = "3.5"
$env:V5_GRM_TOTAL_SLOTS = "7"
$env:V5_MAX_CONCURRENT_POSITIONS = "7"
$env:V5_MAX_SAME_DIRECTION = "4"
$env:V5_WEAK_BIAS_COUNTER_MAX = "0"
$env:V5_OSCILLATING_TREND_BLOCK_COUNTER = "1"
$env:V5_SHADOW_DC_ENABLE = "0"
# SPES v6 Adaptive Strategy Router
$env:V5_REGIME_ROUTER_SHADOW = "1"
$env:V5_REGIME_ROUTER_ENFORCE = "1"
# 2026-09-30 operator cutover: TREND/FAST_PROBE may consume an existing,
# independently-produced P0 directional permission. These flags do not grant
# direction and do not bypass OpenPermission, sizing, stops, or execution gates.
$env:V5_FAST_TREND_SEARCH_SHADOW = "1"
$env:V5_FAST_TREND_ENTRY_ENABLE = "0"
$env:V5_TREND_SHADOW = "1"
$env:V5_REGIME_ROUTER_TREND_OPENS = "0"
# Orthogonal state P1/P2: shadow + live consume when ENFORCE=1.
$env:V5_ORTHOGONAL_SHADOW = "1"
$env:V5_ORTHOGONAL_ENFORCE = "1"
$env:V5_ORTHOGONAL_P1 = "1"
$env:V5_ORTHOGONAL_P2 = "1"
# Research-only until 1m matrix selection is validated out of sample.
$env:V5_RELATIVE_STRENGTH_OPEN_FILTER = "0"
$env:V5_RS_MATRIX_1M_ENABLE = "1"
$env:V5_RS_MATRIX_LIVE_SELECTION = "1"
$env:V5_RS_SELECTION_BATCH_SEC = "6"
$env:V5_PORTFOLIO_REGIME_SHADOW = "1"
$env:V5_PORTFOLIO_REGIME_ENFORCE = "1"
# Regime overlay: block new opens when short-window vol/omega dispersion spikes
$env:V5_REGIME_CONSERVATIVE_ENFORCE = "1"
$env:V5_TREND_MIN_OMEGA = "1.5"
$env:V5_MAX_ALGO_STOPS = "10"
$env:V5_PROTECTION_DEADLINE_S = "20"
$env:V5_MR_CLUSTER_STOP_UNITS = "3"
$env:V5_MR_WINDOW_S = "720"
$env:V5_MR_WINDOW_NEW_UNITS = "1"
$env:V5_MR_ADD_BLOCK_UNITS = "1"
$env:V5_CONFIRM_SIGNAL_MAX_AGE_S = "300"
$env:V5_CONFIRM_RETRY_TTL_S = "900"
$env:V5_MAJOR_TREND_ENABLE = "1"
$env:V5_MAJOR_TREND_POLL_S = "15"
$env:V5_MAJOR_TREND_IMPULSE = "0.02"
$env:V5_MAJOR_TREND_WINDOW_S = "180"
$env:V5_MAJOR_TREND_MAX_LAG_S = "20"
$env:BINANCE_TIME_RESYNC_INTERVAL_S = "45"
$env:BINANCE_TIME_SYNC_SAMPLES = "3"
$env:V5_CAP_CULL_PAUSE_CONSERVATIVE = "1"
# SPES v6 Capital Layer: Opportunity Score → dynamic leverage + margin topology
$env:V5_CAPITAL_LAYER_SHADOW = "1"
$env:V5_CAPITAL_LAYER_ENFORCE = "1"
$env:V5_CAPITAL_ACTIVE_PCT = "0.5"
$env:V5_CAPITAL_RESERVE_PCT = "0.5"
$env:V5_CAPITAL_MAX_MARGIN_PCT = "0"
$env:TREND_MAX_MARGIN_FRAC = "1.0"
# TREND slot = full wallet / same-direction 4. MR still uses 7. No frozen 200–400U.
$env:V5_CAPITAL_SLOT_MARGIN_MIN = "0"
$env:V5_CAPITAL_SLOT_MARGIN_MAX = "0"
$env:V5_CAPITAL_MAX_POSITIONS = "7"
$env:V5_CAPITAL_LEV_DEFENSE = "12"
$env:V5_CAPITAL_LEV_NORMAL = "18"
$env:V5_CAPITAL_LEV_ATTACK = "18"
$env:V5_CAPITAL_LEV_EXTREME = "18"
$env:V5_DIAGNOSTICS_LOG_DISABLE = "1"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUNBUFFERED = "1"

# Constitution mode: the trade chain must not override strategy-side entry rules.
$strategyOverrideEnvNames = @(
  "DISABLE_NEW_OPENS",
  "OPEN_ALLOW_TIERS",
  "BTC_MASTER_ONLY",
  "V5_ALLOW_BTC_TRADING",
  "V5_MAX_CONCURRENT_POSITIONS",
  "V5_DAILY_LOSS_LIMIT_PCT",
  "V5_DAILY_LOSS_BREAKER_ENABLE",
  "V5_EDGE_THR_MULT",
  "V5_KAPPA_MOM_EPS",
  "V5_BREADTH_GATE_ENABLE",
  "V5_MOMENTUM_GATE_ENABLE",
  "V5_OMEGA_LOW_MULT",
  "V5_OMEGA_HIGH_MULT",
  "V5_OMEGA_MULT",
  "V5_LIVE_VOL_MAX_FLOOR",
  "V5_LIVE_VOL_MAX_CAP",
  "V5_SYMBOL_BIAS_GATE_ENABLE",
  "V5_OMEGA_LOW_MULT_BTC",
  "V5_OMEGA_HIGH_MULT_BTC",
  "V5_OMEGA_MULT_AAVE",
  "V5_OMEGA_MULT_DOGE",
  "VPE_DECISION_ENABLE",
  "VPE_DYNAMIC_THRESH_ENABLE",
  "VPE_DYNAMIC_TREND_PCTL",
  "VPE_VACUUM_ENABLE",
  "VPE_RECHECK_ENABLE",
  "V5_SHADOW_DC_ENABLE",
  "V5_ACTIVE_SYMBOLS"
)
foreach ($name in $strategyOverrideEnvNames) {
  Remove-Item -Path ("Env:\" + $name) -ErrorAction SilentlyContinue
}

function Test-TruthEnv([string]$name) {
  $v = [string][System.Environment]::GetEnvironmentVariable($name)
  return $v -and @("1","true","yes","y","on") -contains $v.Trim().ToLowerInvariant()
}

# RESTRICTED_BOOT=1: atomic contract (must not rely on V5_RESTRICTED_PATCH_LOAD alone).
if (Test-TruthEnv "RESTRICTED_BOOT") {
  $env:RESTRICTED_BOOT = "1"
  $env:DISABLE_NEW_OPENS = "1"
  $env:V5_FAST_TREND_SEARCH_SHADOW = "1"
  $env:V5_FAST_TREND_ENTRY_ENABLE = "0"
  $env:V5_REGIME_ROUTER_TREND_OPENS = "0"
  $env:V5_TREND_SHADOW = "1"
  Write-Output "[start_live14] RESTRICTED_BOOT=1 contract applied (DNO=1, SEARCH_SHADOW=1, ENTRY_ENABLE=0)"
} elseif (Test-TruthEnv "V5_RESTRICTED_PATCH_LOAD") {
  # Legacy path: still sets DNO but does not imply full restricted contract.
  $env:DISABLE_NEW_OPENS = "1"
  $env:V5_RESTRICTED_PATCH_LOAD = "1"
  Write-Output "[start_live14] WARN: V5_RESTRICTED_PATCH_LOAD without RESTRICTED_BOOT — prefer RESTRICTED_BOOT=1"
}

# Capital Layer topology (re-apply after constitution strip of strategy overrides).
# BTC stays in the 24-coin monitor universe, but new opens are observer-only.
$env:V5_ALLOW_BTC_TRADING = "0"
$env:V5_MAX_CONCURRENT_POSITIONS = "7"
$env:V5_MAX_SAME_DIRECTION = "4"
$env:V5_WEAK_BIAS_COUNTER_MAX = "0"
$env:V5_OSCILLATING_TREND_BLOCK_COUNTER = "1"
$env:V5_GRM_TOTAL_SLOTS = "7"
$env:V5_CAPITAL_LAYER_SHADOW = "1"
$env:V5_CAPITAL_LAYER_ENFORCE = "1"
$env:V5_CAPITAL_ACTIVE_PCT = "0.5"
$env:V5_CAPITAL_RESERVE_PCT = "0.5"
$env:V5_CAPITAL_MAX_MARGIN_PCT = "0"
$env:TREND_MAX_MARGIN_FRAC = "1.0"
# TREND slot = full wallet / same-direction 4. MR still uses 7. No frozen 200–400U.
$env:V5_CAPITAL_SLOT_MARGIN_MIN = "0"
$env:V5_CAPITAL_SLOT_MARGIN_MAX = "0"
$env:V5_CAPITAL_MAX_POSITIONS = "7"
$env:V5_CAPITAL_LEV_DEFENSE = "12"
$env:V5_CAPITAL_LEV_NORMAL = "18"
$env:V5_CAPITAL_LEV_ATTACK = "18"
$env:V5_CAPITAL_LEV_EXTREME = "18"
$env:V5_CAPITAL_LEV_MAX = "30"

# Parity + risk (pinned over .env via engine/live/runtime_pin.py)
$env:OPEN_ALLOW_TIERS = "SAB"
$env:V5_DAILY_LOSS_BREAKER_ENABLE = "1"
$env:V5_DAILY_LOSS_LIMIT_PCT = "10.0"
$env:V5_KILL_SWITCH_ENABLE = "1"
$env:V5_KILL_SWITCH_MAX_DRAWDOWN_PCT = "0.25"
$env:V5_KILL_SWITCH_MAX_PARITY_GAP_PCT = "0.15"
$env:V5_KAPPA_MIN_PERIODS = "480"
$env:V5_OPEN_MAX_OMEGA = "25"
$env:V5_OPEN_MIN_OMEGA = "1.0"
$env:LOG_ROTATE_MAX_MB = "50"
$env:LOG_ROTATE_BACKUPS = "2"
$env:V5_DISK_GC_ENABLE = "1"
$env:V5_LIVE_CONFIRM_BARS_MAX = "8"
$env:V5_RISK_FAIL_CLOSED = "1"
$env:V5_LIVE_RISK_PCT = "0.02"
# Planned-risk ceilings; the portfolio headroom to the kill line can only lower them.
$env:V5_TREND_RISK_PCT = "0.01"
$env:V5_RISK_TAKER_FEE = "0.0005"
$env:V5_RISK_STOP_SLIPPAGE = "0.0005"
$env:V5_RISK_ENTRY_SLIPPAGE = "0.0005"
$env:V5_RISK_SETTLE_GRACE_S = "120"
$env:V5_RISK_RECONCILE_MIN_AGE_S = "10"
$env:V5_RISK_UNKNOWN_EVIDENCE_S = "900"
$env:V5_RISK_EQUITY_SETTLE_S = "3"
$env:V5_EXIT_INTENT_TTL_S = "90"
$env:V5_RISK_HEADROOM_BUFFER_USD = "1.0"
$env:V5_RISK_HEADROOM_BUFFER_PCT = "0.005"
$env:V5_TREND_MAX_OPENS_PER_WINDOW = "1"
$env:V5_TREND_OPEN_WINDOW_S = "1800"
$env:V5_TREND_MAX_SAME_SIDE = "2"
$env:V5_TREND_EPISODE_WINDOW_S = "14400"
$env:V5_TREND_EPISODE_LOSS_PCT = "0.02"
$env:V5_LIVE_CONFIG_PIN = "1"
$env:V5_ENGINE_HANDOVER_ENABLE = "1"
$env:V5_BTC_REVERSAL_ENABLE = "1"
$env:V5_ALLOW_BTC_TRADING = "0"
$env:V5_GRM_WALLET_SCALE_ENABLE = "1"
$env:V5_GRM_WALLET_SCALE_REF = "7000"
$env:V5_GRM_WALLET_SCALE_MIN = "0.12"
$env:V5_BACKTEST_FUNDING_ENABLE = "1"
$env:V5_BACKTEST_FUNDING_RATE_8H = "0.0001"
$env:HISTORY_KLINES_LIMIT = "1500"
$env:V5_HTF_WARMUP_BARS = "1500"
$env:V5_TREND_MIN_LIVE_BARS_AFTER_INIT = "5"

if (-not $env:V5_STRATEGY_VERSION -or $env:V5_STRATEGY_VERSION.Trim() -eq "") {
  $env:V5_STRATEGY_VERSION = ((Get-Date -Format "yyyyMMdd") + "-OBS1")
}
if (-not $env:V5_ENTRY_TRACE_ENABLE -or $env:V5_ENTRY_TRACE_ENABLE.Trim() -eq "") {
  $env:V5_ENTRY_TRACE_ENABLE = "1"
}
if (-not $env:V5_EXIT_CHAIN_TRACE_ENABLE -or $env:V5_EXIT_CHAIN_TRACE_ENABLE.Trim() -eq "") {
  $env:V5_EXIT_CHAIN_TRACE_ENABLE = "1"
}
if (-not $env:V5_EXIT_REASON_ENABLE -or $env:V5_EXIT_REASON_ENABLE.Trim() -eq "") {
  $env:V5_EXIT_REASON_ENABLE = "1"
}

$env:V5_HERMES_STOPLOSS_ENABLE = "1"
$env:V5_HERMES_STOPLOSS_USE_LLM = "0"
$env:V5_HERMES_STOPLOSS_TIMEOUT_SEC = "15"

$env:V5_HERMES_ENTRY_AUDIT_ENABLE = "1"
$env:V5_HERMES_TAKEPROFIT_ENABLE = "1"
$env:V5_HERMES_TAKEPROFIT_USE_LLM = "0"
$env:V5_HERMES_TP_DD_STEP_PCT = "10"
$env:V5_HERMES_TP_AUDIT_DD_PCT = "10"
$env:V5_HERMES_TP_FORCE_EXIT_DD_PCT = "20"
$env:V5_HERMES_TP_MIN_BEST_ROI_PCT = "20"
$env:V5_HERMES_TP_BREAKEVEN_EXIT_DD_PCT = "5"
$env:V5_HERMES_TP_BREAKEVEN_EXIT_NET_ROI_PCT = "5"

# BTC reversal / counter-trend: do not flatten 1-bar scratches or yank SL to entry.
$env:V5_ENGINE_HANDOVER_ENABLE = "1"
$env:V5_BTC_REVERSAL_ENABLE = "1"
$env:V5_BTC_REVERSAL_MIN_HOLD_BARS = "8"
$env:V5_BTC_REVERSAL_FORCE_EXIT_MIN_HOLD_BARS = "20"
$env:V5_COUNTER_TREND_BE_MIN_R = "0.3"
$env:V5_BTC_SHOCK_REVERSAL_ENABLE = "1"
$env:V5_BTC_SHOCK_ABS_FLOOR = "0.0045"
$env:V5_BTC_SHOCK_SIGMA_K = "3.0"
$env:V5_BTC_SHOCK_VOL_RATIO = "2.0"
$env:V5_BTC_SHOCK_BREADTH = "0.70"
$env:V5_BOOK_SPINE_ENABLE = "1"
$env:V5_BOOK_SPINE_OBS_S = "60"
$env:V5_BOOK_SPINE_ENTER_N = "3"
$env:V5_BOOK_SPINE_EXIT_N = "2"
$env:V5_BOOK_SPINE_BREADTH = "0.65"
$env:V5_BOOK_SPINE_STRONG_BREADTH = "0.80"
$env:V5_BOOK_SPINE_CN_FRESH_H = "4"
$env:V5_CN_SESSION_PCT = "1"
$env:V5_CN_BREADTH_ENABLE = "1"
$env:V5_CN_BREADTH_MIN_SAME = "19"
$env:V5_CN_BREADTH_MIN_VALID = "20"
$env:V5_CN_BREADTH_DEAD_PCT = "0.20"
$env:V5_CN_BREADTH_REVERSE_OMEGA_MULT = "1.5"
# P0 directional defense: rolling 4H/8H, not CN midnight. Does not grant TREND.
$env:V5_P0_DIRECTIONAL_GUARD = "1"
$env:V5_P0_GUARD_ON_SHARE = "0.70"
$env:V5_P0_GUARD_OFF_SHARE = "0.55"
$env:V5_P0_GUARD_ON_WINDOWS = "2"
$env:V5_P0_GUARD_OFF_WINDOWS = "2"
$env:V5_P0_GUARD_MIN_VALID = "16"
$env:V5_P0_GUARD_MEDIAN_MIN = "0.004"
$env:V5_P0_BTC_RET_MIN = "0.01"
$env:V5_P0_BTC_ALIGN_SHARE = "0.60"
$env:V5_P0_BTC_ALIGN_UNIVERSE = "24"
$env:V5_P0_RETRACE_MIN = "0.01"
$env:V5_P0_GRIND_SHARE = "0.35"
$env:V5_COUNTER_CULL_ENABLE = "1"
$env:V5_TREND_ATTACK_LEV_ENABLE = "0"
# Exchange leverage ceiling for TREND / FAST_PROBE. Leverage sets margin, not stop dollars.
$env:V5_P0_TREND_LEV_CAP = "18"
$env:V5_P0_TREND_REQUIRE_INVALIDATION = "1"
# P0 DIRECTIONAL + RANGE: with-direction MR pullback, not TREND grant.
$env:V5_P0_ALIGNED_MR = "1"
$env:V5_P0_ALIGNED_MR_MAX = "2"
$env:V5_P0_ALIGNED_MR_SIZE_MULT = "0.5"
# RANGE/OFF: native 4H rails. ×2 widen is pinned off until separately validated.
$env:V5_P0_OFF_EDGE_MULT = "2"
$env:V5_P0_OFF_EDGE_CAP = "0.012"
$env:V5_P0_OFF_EDGE_ENABLE = "0"
$env:V5_P0_MR_PREMISE = "1"
$env:V5_P0_MR_PREMISE_LEDGER = "1"
# J1: 15s read-only snapshot. ROUTE/EXIT stay 0 until J2/J3.
$env:V5_JUDGMENT_ROUTER = "1"
$env:V5_JUDGMENT_ROUTER_ROUTE = "0"
$env:V5_JUDGMENT_ROUTER_EXIT = "0"
$env:V5_MR_DRIFT_BLOCK_ENABLE = "1"
$env:V5_MR_DRIFT_MIN_VALID = "16"
$env:V5_MR_DRIFT_SHARE = "0.70"
# Late continuation after one 4H of unpulled thrust is end-of-move chase.
$env:V5_TREND_LATE_BARS = "0"
$env:V5_CANCEL_ALL_ORDERS_AFTER_CLOSE = "1"
$env:V5_GEAR_MARK_THROTTLE_SEC = "10"
$env:EXCHANGE_BACKFILL_INTERVAL_S = "999999"

$env:V5_POSITIONS_SYNC_MODE = "smart"
$env:POSITIONS_TIMEOUT_S = "45"
# Manual Binance positions are external risk, not a bypass of the system open
# gates. Discover them promptly and adopt them for stop/exit custody.
$env:V5_AUTO_ADOPT_EXCHANGE_POSITIONS = "1"
$env:ORPHAN_AUTO_INCLUDE = "1"
$env:V5_POSITIONS_BULK_REFRESH_SEC = "30"
$env:V5_POSITIONS_PER_SYMBOL_MAX = "6"
$env:V5_POSITIONS_SYNC_CONCURRENCY = "2"
$env:BINANCE_POSITIONS_PER_SYMBOL_CONCURRENCY = "2"
$env:ACCOUNT_TIMEOUT_WHEN_BOOK_UNKNOWN_S = "28"
$env:POSITIONS_TIMEOUT_WHEN_BOOK_UNKNOWN_S = "90"
$env:V5_STARTUP_POSITIONS_TIMEOUT_SEC = "35"
$env:V5_STARTUP_BOOTSTRAP_POS_TIMEOUT_SEC = "20"
$env:V5_OPEN_GUARD_USE_POSITION_CACHE = "1"
$env:V5_OPEN_GUARD_POSITION_CACHE_MAX_AGE_SEC = "900"
$env:V5_OPEN_GUARD_POSITION_RETRIES = "3"
$env:V5_OPEN_GUARD_POSITION_TIMEOUT_S = "25"

$env:V5_LIVE_FEED_RECORD_DIR = ""

# Must resolve position mode (hedge vs one-way) so orders use LONG/SHORT or BOTH.
# Skip per-symbol margin/leverage on restart — already set on exchange; sequential
# setup for 24 symbols + slow API makes the dashboard look offline for 10–20 min.
if (-not $env:V5_SKIP_EXCHANGE_SETUP) {
  $env:V5_SKIP_EXCHANGE_SETUP = "1"
}
if (-not $env:EXCHANGE_SETUP_TIMEOUT_S) {
  $env:EXCHANGE_SETUP_TIMEOUT_S = "60"
}
if (-not $env:ORPHAN_STARTUP_TIMEOUT_S) {
  $env:ORPHAN_STARTUP_TIMEOUT_S = "60"
}
$env:V5_POSITION_MODE_FATAL = if ($env:V5_POSITION_MODE_FATAL) { $env:V5_POSITION_MODE_FATAL } else { "1" }

Set-Location $repo
$pidsDir = Join-Path $env:V5_STATE_DIR "pids"
New-Item -ItemType Directory -Path $pidsDir -Force | Out-Null
$pidPath = Join-Path $pidsDir "live.pid"
$logsDir = Join-Path $env:V5_STATE_DIR "logs"
New-Item -ItemType Directory -Path $logsDir -Force | Out-Null
$ts = Get-Date -Format "yyyyMMdd_HHmmss"
$stdoutPath = Join-Path $logsDir ("live_" + $ts + ".out.log")
$stderrPath = Join-Path $logsDir ("live_" + $ts + ".err.log")
New-Item -ItemType File -Path $stdoutPath -Force | Out-Null
New-Item -ItemType File -Path $stderrPath -Force | Out-Null

$pyCandidate = Join-Path $repo ".venv\\Scripts\\python.exe"
$py = "python"
if (Test-Path $pyCandidate) {
  $py = $pyCandidate
}

# Prefer the released live strategy universe so runtime follows governance output.
# When open_allow_symbols.json exists, intersect with strategy_paths so idle gated
# agents are not started (allowlist is the open-authority).
$symbols = @()
$strategyPathsPath = Join-Path $env:V5_STATE_DIR "strategy_paths.json"
if ($env:V5_ALLOW_STATE_STRATEGY_PATHS -eq "1" -and (Test-Path $strategyPathsPath)) {
  try {
    $strategyPathsPayload = Get-Content $strategyPathsPath -Raw | ConvertFrom-Json
    if ($strategyPathsPayload.paths) {
      $symbols = @(
        $strategyPathsPayload.paths.PSObject.Properties.Name |
          ForEach-Object { [string]$_ } |
          Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
          Sort-Object -Unique
      )
    }
  } catch {
    $symbols = @()
  }
}

$openAllowPath = Join-Path $env:V5_STATE_DIR "open_allow_symbols.json"
if ((Test-Path $openAllowPath) -and $symbols -and $symbols.Count -gt 0) {
  try {
    $openAllowPayload = Get-Content $openAllowPath -Raw | ConvertFrom-Json
    $allow = @()
    if ($openAllowPayload.symbols) {
      $allow = @(
        $openAllowPayload.symbols |
          ForEach-Object { [string]$_ } |
          Where-Object { -not [string]::IsNullOrWhiteSpace($_) } |
          ForEach-Object { $_.ToUpperInvariant() } |
          Sort-Object -Unique
      )
    }
    if ($allow -and $allow.Count -gt 0) {
      $allowSet = [System.Collections.Generic.HashSet[string]]::new([string[]]$allow)
      $intersected = @(
        $symbols |
          ForEach-Object { $_.ToUpperInvariant() } |
          Where-Object { $allowSet.Contains($_) } |
          Sort-Object -Unique
      )
      if ($intersected.Count -gt 0) {
        Write-Host ("[start_live14] Intersect strategy_paths ({0}) x open_allow ({1}) => {2} symbols" -f $symbols.Count, $allow.Count, $intersected.Count)
        $symbols = $intersected
      } else {
        throw ("[start_live14] open_allow ∩ strategy_paths is empty (allow={0}, paths={1})" -f $allow.Count, $symbols.Count)
      }
    }
  } catch {
    if ($_.Exception.Message -match 'open_allow') { throw }
    Write-Host "[start_live14] WARN: open_allow parse failed; keeping strategy_paths symbols"
  }
}

if (-not $symbols -or $symbols.Count -eq 0) {
  $symbolsJson = & $py -c "import json; from engine.coin_registry import default_symbols_usdt; print(json.dumps(default_symbols_usdt(only_with_config=True)))"
  if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($symbolsJson)) {
    throw 'Failed to resolve live symbols from state strategy_paths.json or engine.coin_registry.default_symbols_usdt()'
  }
  $symbols = @((ConvertFrom-Json $symbolsJson) | ForEach-Object { [string]$_ })
}

if (-not $symbols -or $symbols.Count -eq 0) {
  throw 'Resolved live symbol list is empty'
}

# LIVE_TRADING=false → dry-run / 模拟；true → 实盘（显式传 --live）
$liveTrading = $false
$liveEnv = [string]($env:LIVE_TRADING)
if (-not $liveEnv -or $liveEnv.Trim() -eq "") {
  # fallback: read from repo .env if process env not set
  $dotenv = Join-Path $repo ".env"
  if (Test-Path $dotenv) {
    $hit = Select-String -Path $dotenv -Pattern '^\s*LIVE_TRADING\s*=\s*(.+)\s*$' | Select-Object -First 1
    if ($hit) { $liveEnv = [string]$hit.Matches[0].Groups[1].Value }
  }
}
$liveTrading = (@("1", "true", "yes", "y", "on") -contains ([string]$liveEnv).Trim().ToLowerInvariant())

# Testnet 模式: V5_TESTNET=1 时用 testnet.binancefuture.com（币安合约模拟盘 key）
# 自动启用 --live，在 testnet 真实撮合虚拟资金（不是本地 dry-run）
$dotenv = Join-Path $repo ".env"
function Read-DotEnvValue([string]$name) {
  if (-not (Test-Path $dotenv)) { return "" }
  $hit = Select-String -Path $dotenv -Pattern ("^\s*" + [regex]::Escape($name) + "\s*=\s*(.+)\s*$") | Select-Object -First 1
  if ($hit) { return ([string]$hit.Matches[0].Groups[1].Value).Trim() }
  return ""
}
$testnetEnv = [string]($env:V5_TESTNET)
if (-not $testnetEnv -or $testnetEnv.Trim() -eq "") {
  $testnetEnv = [string]($env:BINANCE_TESTNET)
}
if (-not $testnetEnv -or $testnetEnv.Trim() -eq "") {
  $testnetEnv = Read-DotEnvValue "V5_TESTNET"
  if (-not $testnetEnv) { $testnetEnv = Read-DotEnvValue "BINANCE_TESTNET" }
}
$useTestnet = (@("1", "true", "yes", "y", "on") -contains ([string]$testnetEnv).Trim().ToLowerInvariant())
if ($useTestnet) {
  $liveTrading = $true
  $env:V5_TESTNET = "1"
}

# Demo 模式: V5_DEMO=1 时用 demo-fapi.binance.com (真实主网行情 + 虚拟资金)
# demo 优先于 testnet (两者互斥)
$demoEnv = [string]($env:V5_DEMO)
if (-not $demoEnv -or $demoEnv.Trim() -eq "") {
  $demoEnv = Read-DotEnvValue "V5_DEMO"
}
$useDemo = (@("1", "true", "yes", "y", "on") -contains ([string]$demoEnv).Trim().ToLowerInvariant())
if ($useDemo) {
  $liveTrading = $true
  $useTestnet = $false  # demo 和 testnet 互斥
  $env:V5_DEMO = "1"
}

# Freeze router invariants so later dotenv override cannot drop them.
$env:V5_REGIME_ROUTER_SHADOW = "1"
$env:V5_REGIME_ROUTER_ENFORCE = "1"
$env:V5_FAST_TREND_SEARCH_SHADOW = "1"
if (Test-TruthEnv "RESTRICTED_BOOT") {
  $env:V5_FAST_TREND_ENTRY_ENABLE = "0"
  $env:V5_TREND_SHADOW = "1"
  $env:V5_REGIME_ROUTER_TREND_OPENS = "0"
} else {
  # 2026-10-20 operator pause: TREND/FAST_PROBE new opens HOLD (shadow only);
  # live 08-25..10-20 FAST_PROBE 36 trades 22% win -109.9U, NORMAL_TREND 3 trades -27.9U.
  # Re-enable only with out-of-sample evidence. Existing positions stay managed.
  $env:V5_FAST_TREND_ENTRY_ENABLE = "0"
  $env:V5_TREND_SHADOW = "1"
  $env:V5_REGIME_ROUTER_TREND_OPENS = "0"
}
$env:V5_REGIME_CONSERVATIVE_ENFORCE = "1"
$env:V5_TREND_MIN_OMEGA = "1.5"
$env:V5_TREND_LATE_BARS = "0"
$env:V5_TREND_ATTACK_LEV_ENABLE = "0"
$env:V5_P0_DIRECTIONAL_GUARD = "1"
$env:V5_P0_GUARD_ON_SHARE = "0.70"
$env:V5_P0_GUARD_OFF_SHARE = "0.55"
$env:V5_P0_GUARD_ON_WINDOWS = "2"
$env:V5_P0_GUARD_OFF_WINDOWS = "2"
$env:V5_P0_GUARD_MIN_VALID = "16"
$env:V5_P0_GUARD_MEDIAN_MIN = "0.004"
$env:V5_P0_BTC_RET_MIN = "0.01"
$env:V5_P0_BTC_ALIGN_SHARE = "0.60"
$env:V5_P0_BTC_ALIGN_UNIVERSE = "24"
$env:V5_P0_RETRACE_MIN = "0.01"
$env:V5_P0_GRIND_SHARE = "0.35"
$env:V5_COUNTER_CULL_ENABLE = "1"
# Exchange leverage ceiling for TREND / FAST_PROBE. Leverage sets margin, not stop dollars.
$env:V5_P0_TREND_LEV_CAP = "18"
$env:V5_P0_TREND_REQUIRE_INVALIDATION = "1"
# P0 DIRECTIONAL + RANGE: with-direction MR pullback, not TREND grant.
$env:V5_P0_ALIGNED_MR = "1"
$env:V5_P0_ALIGNED_MR_MAX = "2"
$env:V5_P0_ALIGNED_MR_SIZE_MULT = "0.5"
# RANGE/OFF: native 4H rails. ×2 widen is pinned off until separately validated.
$env:V5_P0_OFF_EDGE_MULT = "2"
$env:V5_P0_OFF_EDGE_CAP = "0.012"
$env:V5_P0_OFF_EDGE_ENABLE = "0"
$env:V5_P0_MR_PREMISE = "1"
$env:V5_P0_MR_PREMISE_LEDGER = "1"
# J1: 15s read-only snapshot. ROUTE/EXIT stay 0 until J2/J3.
$env:V5_JUDGMENT_ROUTER = "1"
$env:V5_JUDGMENT_ROUTER_ROUTE = "0"
$env:V5_JUDGMENT_ROUTER_EXIT = "0"
$env:V5_MR_DRIFT_BLOCK_ENABLE = "1"
$env:V5_MR_DRIFT_MIN_VALID = "16"
$env:V5_MR_DRIFT_SHARE = "0.70"
$env:V5_LIVE_CONFIG_PIN = "1"
$env:V5_ENGINE_HANDOVER_ENABLE = "1"
$env:V5_BTC_REVERSAL_ENABLE = "1"
$env:V5_ALLOW_BTC_TRADING = "0"
$env:V5_GRM_WALLET_SCALE_ENABLE = "1"
$env:V5_GRM_WALLET_SCALE_REF = "7000"
$env:V5_GRM_WALLET_SCALE_MIN = "0.12"
$env:V5_BACKTEST_FUNDING_ENABLE = "1"
$env:V5_BACKTEST_FUNDING_RATE_8H = "0.0001"
$env:HISTORY_KLINES_LIMIT = "1500"
$env:V5_HTF_WARMUP_BARS = "1500"
$env:V5_TREND_MIN_LIVE_BARS_AFTER_INIT = "5"
$env:V5_ORTHOGONAL_SHADOW = "1"
$env:V5_ORTHOGONAL_ENFORCE = "1"
$env:V5_ORTHOGONAL_P1 = "1"
$env:V5_ORTHOGONAL_P2 = "1"
$env:V5_RELATIVE_STRENGTH_OPEN_FILTER = "0"
$env:V5_RS_MATRIX_1M_ENABLE = "1"
$env:V5_RS_MATRIX_LIVE_SELECTION = "1"
$env:V5_RS_SELECTION_BATCH_SEC = "6"
$env:V5_PORTFOLIO_REGIME_SHADOW = "1"
$env:V5_PORTFOLIO_REGIME_ENFORCE = "1"
$env:V5_MAX_ALGO_STOPS = "10"
$env:V5_PROTECTION_DEADLINE_S = "20"
$env:V5_MR_CLUSTER_STOP_UNITS = "3"
$env:V5_MR_WINDOW_S = "720"
$env:V5_MR_WINDOW_NEW_UNITS = "1"
$env:V5_MR_ADD_BLOCK_UNITS = "1"
$env:V5_MAJOR_TREND_ENABLE = "1"
$env:V5_MAJOR_TREND_POLL_S = "15"
$env:V5_MAJOR_TREND_IMPULSE = "0.02"
$env:V5_MAJOR_TREND_WINDOW_S = "180"
$env:V5_MAJOR_TREND_MAX_LAG_S = "20"
$env:BINANCE_TIME_RESYNC_INTERVAL_S = "45"
$env:BINANCE_TIME_SYNC_SAMPLES = "3"
$env:V5_OPEN_LEVERAGE_TIMEOUT_S = "25"
$env:V5_OPEN_LEVERAGE_RETRIES = "3"
$env:V5_OPEN_LEVERAGE_RETRY_S = "0.4"
$env:V5_OPEN_BALANCE_PREFER_CACHE_AGE_S = "45"
$env:WS_POLL_FALLBACK = "0"
$env:V5_COVERAGE_REPAIR_CONCURRENCY = "0"
$env:V5_STARTUP_WINDOW_REPAIR = "0"
$env:BINANCE_HTTP_TIMEOUT_CONNECT = "15"

$argList = [System.Collections.Generic.List[string]]::new()
$argList.Add("main_v5.py") | Out-Null
if ($liveTrading) { $argList.Add("--live") | Out-Null }
if ($useTestnet) { $argList.Add("--testnet") | Out-Null }
if ($useDemo) { $argList.Add("--demo") | Out-Null }
$argList.Add("--no-backfill") | Out-Null
$argList.Add("--max-notional-usd") | Out-Null
$argList.Add("0") | Out-Null
$argList.Add("--symbols") | Out-Null
foreach ($s in $symbols) { $argList.Add([string]$s) | Out-Null }
$pyArgs = $argList.ToArray()

if ($useDemo) {
  Write-Host "[start_live14] Mode=DEMO LIVE (virtual funds @ demo-fapi.binance.com)"
} elseif ($useTestnet) {
  Write-Host "[start_live14] Mode=TESTNET LIVE (virtual funds @ testnet.binancefuture.com)"
} elseif ($liveTrading) {
  Write-Host "[start_live14] Mode=LIVE TRADING (LIVE_TRADING=$liveEnv) — PRODUCTION"
} else {
  Write-Host "[start_live14] Mode=DRY RUN / local paper (LIVE_TRADING=$liveEnv)"
}

# live.pid is a hint only. OS lock in orchestrator is the authority.
if (Test-Path $pidPath) {
  $oldPidTxt = (Get-Content -Path $pidPath -ErrorAction SilentlyContinue | Select-Object -First 1)
  $oldPid = 0
  if ($oldPidTxt) { [void][int]::TryParse(([string]$oldPidTxt).Trim(), [ref]$oldPid) }
  if ($oldPid -gt 0) {
    $oldProc = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $oldPid) -ErrorAction SilentlyContinue
    if (-not $oldProc) {
      Write-Host ("[start_live14] stale live.pid={0} (process gone); Python INSTANCE_LOCK is authority" -f $oldPid)
    } else {
      $oldCmd = [string]$oldProc.CommandLine
      if ($oldCmd -match 'main_v5\.py') {
        Write-Host ("[start_live14] HINT: live.pid={0} still running main_v5.py — second instance will fail INSTANCE_LOCK_HELD" -f $oldPid)
      } else {
        Write-Host ("[start_live14] live.pid={0} exists but cmdline is not main_v5.py; will not kill" -f $oldPid)
      }
    }
  }
}

# Sanitized pre-boot contract snapshot (Python run_env.json is authoritative after start).
try {
  $preboot = @{
    generated_at_utc = (Get-Date).ToUniversalTime().ToString("o")
    process_will_use_python = $py
    stdout_log = $stdoutPath
    restricted_boot = (Test-TruthEnv "RESTRICTED_BOOT")
    contract = @{
      DISABLE_NEW_OPENS = [string]$env:DISABLE_NEW_OPENS
      V5_FAST_TREND_SEARCH_SHADOW = [string]$env:V5_FAST_TREND_SEARCH_SHADOW
      V5_FAST_TREND_ENTRY_ENABLE = [string]$env:V5_FAST_TREND_ENTRY_ENABLE
      V5_REGIME_ROUTER_TREND_OPENS = [string]$env:V5_REGIME_ROUTER_TREND_OPENS
      V5_RELATIVE_STRENGTH_OPEN_FILTER = [string]$env:V5_RELATIVE_STRENGTH_OPEN_FILTER
      V5_RS_MATRIX_1M_ENABLE = [string]$env:V5_RS_MATRIX_1M_ENABLE
      V5_RS_MATRIX_LIVE_SELECTION = [string]$env:V5_RS_MATRIX_LIVE_SELECTION
      V5_LIVE_RISK_PCT = [string]$env:V5_LIVE_RISK_PCT
      V5_P0_TREND_LEV_CAP_STATUS = "DORMANT_NON_AUTHORITATIVE"
    }
    strategy_version = [string]$env:V5_STRATEGY_VERSION
    live_trading = [string]$liveTrading
  }
  $prebootPath = Join-Path $env:V5_STATE_DIR "run_env_snapshot_preboot.json"
  $preboot | ConvertTo-Json -Depth 4 | Set-Content -Path $prebootPath -Encoding utf8
  Write-Host ("[start_live14] wrote {0}" -f $prebootPath)
} catch {
  Write-Host ("[start_live14] WARN: preboot snapshot failed: " + $_.Exception.Message)
}

# Boot invariant: restore event_state as-is. UNKNOWN != NORMAL. TREND flags
# must be paired so search/worker/last-mile cannot disagree.
$esPath = Join-Path $env:V5_STATE_DIR "event_state.json"
if (-not (Test-Path $esPath)) {
  Write-Host "[start_live14] FAIL: event_state.json missing (UNKNOWN != NORMAL); refuse to start"
  exit 2
}
try {
  $es = Get-Content -Raw -Path $esPath | ConvertFrom-Json
  $esMode = [string]$es.mode
  Write-Host ("[start_live14] event_state preserved mode={0} reason={1} requested_by={2}" -f $esMode, [string]$es.reason, [string]$es.requested_by)
  $validModes = @("NORMAL","REDUCE_ONLY","PANIC_EXIT","PANIC","RESTART","FORCE_LONG","FORCE_SHORT","MARK_PARITY_WINDOW")
  if (-not $esMode -or @("UNKNOWN","MISSING","UNREADABLE") -contains $esMode.ToUpper() -or ($validModes -notcontains $esMode.ToUpper())) {
    Write-Host ("[start_live14] FAIL: event_state.mode={0} fail-closed" -f $esMode)
    exit 2
  }
} catch {
  Write-Host ("[start_live14] FAIL: event_state unreadable: " + $_.Exception.Message)
  exit 2
}
$fastTrendOn = Test-TruthEnv "V5_FAST_TREND_ENTRY_ENABLE"
$trendOpensOn = Test-TruthEnv "V5_REGIME_ROUTER_TREND_OPENS"
if ($fastTrendOn -ne $trendOpensOn) {
  Write-Host "[start_live14] FAIL: TREND flag mismatch (ENTRY_ENABLE and TREND_OPENS must match)"
  exit 2
}
Write-Host ("[start_live14] TREND cutover flags coherent: ENTRY_ENABLE={0} TREND_OPENS={1}; directional permission remains mandatory" -f [int]$fastTrendOn, [int]$trendOpensOn)

$proc = Start-Process -FilePath $py -ArgumentList $pyArgs -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
Set-Content -Path $pidPath -Value $proc.Id -Encoding ascii
Wait-Process -Id $proc.Id
if ($null -ne $proc.ExitCode -and $proc.ExitCode -ne 0) {
  Write-Host ("[start_live14] python exited {0}" -f $proc.ExitCode)
  exit $proc.ExitCode
}
