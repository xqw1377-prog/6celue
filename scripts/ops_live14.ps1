$ErrorActionPreference = 'Stop'

$env:V5_STATE_DIR = "c:\Users\xqw13\6celue_v5\state_live"

python -B scripts/live_health_check.py
.\scripts\snapshot_live14_baseline.ps1

