$ErrorActionPreference = 'Stop'

$env:V5_STATE_DIR = "c:\Users\xqw13\6celue_v5\state_live"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUNBUFFERED = "1"

# Strategy-only execution: system does not apply extra live gates (GRM/BTC/TopN/etc.)
$env:V5_STRATEGY_ONLY_EXECUTION = "1"
$env:V5_DISABLE_GRM = "1"
$env:V5_DISABLE_BTC_GATES = "1"
$env:V5_DAILY_UNIVERSE_TOP_N = "0"
$env:V5_DAILY_UNIVERSE_ANOMALY_SEC = "0"

# Signal tier gating (move into strategy/backtest): choose S-only or SA
$env:OPEN_ALLOW_TIERS = "SA"
$env:SIGNAL_TIER_S_OMEGA = "2.0"
$env:SIGNAL_TIER_A_OMEGA = "1.0"

# Risk budget knobs kept minimal and explicit
$env:MAX_NOTIONAL_USD_PER_TRADE = "0"
$env:MAX_PROTECTIVE_ORDERS_PER_SYMBOL = "40"

$env:V5_HERMES_STOPLOSS_ENABLE = "1"
$env:V5_HERMES_STOPLOSS_USE_LLM = "1"
$env:V5_HERMES_STOPLOSS_TIMEOUT_SEC = "15"

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$env:V5_LIVE_FEED_RECORD_DIR = "outputs/live_feed_snapshots/strategy_only_live14_$stamp"

python -u -B main_v5.py --live --leverage 60 --max-notional-usd 0 --symbols BTCUSDT HYPEUSDT ENAUSDT LINKUSDT AAVEUSDT DOGEUSDT ADAUSDT XMRUSDT SUIUSDT FETUSDT ORDIUSDT SOLUSDT ETHUSDT XRPUSDT LTCUSDT
