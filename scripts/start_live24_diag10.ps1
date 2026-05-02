$ErrorActionPreference = 'Stop'

$env:V5_STATE_DIR = "c:\Users\xqw13\6celue_v5\state_live"
$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUNBUFFERED = "1"

# 诊断模式：让执行更贴近离线回测（减少方向/量能门控造成的差异）
$env:V5_DISABLE_BTC_GATES = "1"

# 让 BTC 也参与交易（否则 BTCUSDT 只作为 master 数据源）
$env:BTC_MASTER_ONLY = "0"

# 每笔名义金额上限：关闭（按策略/风控动态开仓）
$env:MAX_NOTIONAL_USD_PER_TRADE = "0"

# 只允许 S/A 信号开仓（B 信号不新开仓）
$env:OPEN_ALLOW_TIERS = "SA"

# 单币种保护单上限（防止条件委托堆积到 200 上限）
$env:MAX_PROTECTIVE_ORDERS_PER_SYMBOL = "40"

# 固化离线/实盘口径（与之前 stable baseline 一致）
$env:VPE_DECISION_ENABLE = "1"
$env:VPE_DYNAMIC_THRESH_ENABLE = "1"
$env:VPE_DYNAMIC_TREND_PCTL = "90"
$env:VPE_VACUUM_ENABLE = "0"
$env:VPE_RECHECK_ENABLE = "0"

$env:V5_DAILY_UNIVERSE_TOP_N = "0"
$env:V5_DAILY_UNIVERSE_ANOMALY_SEC = "0"

$stamp = Get-Date -Format "yyyyMMdd_HHmmss"
$env:V5_LIVE_FEED_RECORD_DIR = "outputs/live_feed_snapshots/live24_diag10_$stamp"

python -u -B main_v5.py --live --leverage 60 --max-notional-usd 0 --symbols `
  BTCUSDT BCHUSDT `
  HYPEUSDT ENAUSDT NEARUSDT TAOUSDT `
  LINKUSDT AAVEUSDT DOGEUSDT ADAUSDT `
  XMRUSDT SUIUSDT FETUSDT ORDIUSDT `
  SOLUSDT ETHUSDT XRPUSDT LTCUSDT `
  AVAXUSDT WLDUSDT BNBUSDT OPUSDT TIAUSDT RENDERUSDT
