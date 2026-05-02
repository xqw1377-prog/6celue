$ErrorActionPreference = "Stop"

$env:V5_STATE_DIR = "c:\Users\xqw13\6celue_v5\state_live"
$env:V5_ACTIVE_SYMBOLS = "WLDUSDT,DOGEUSDT,XRPUSDT,ETHUSDT,LTCUSDT,RENDERUSDT"
$env:DISABLE_NEW_OPENS = "0"
$env:OPEN_ALLOW_TIERS = "SA"
$env:LIVE_TRADING = "true"

python main_v5.py --live --symbols WLDUSDT DOGEUSDT XRPUSDT ETHUSDT LTCUSDT RENDERUSDT
