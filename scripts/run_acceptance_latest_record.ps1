$ErrorActionPreference = 'Stop'

$root = "c:\Users\xqw13\6celue_v5"
$base = Join-Path $root "outputs\live_input_recording"

if (-not (Test-Path $base)) {
  throw "missing: $base"
}

$latest = Get-ChildItem -Path $base -Directory | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $latest) {
  throw "no record dirs in: $base"
}

$end = (Get-Date).ToUniversalTime()
$start = $end.AddHours(-6)
$ws = $start.ToString("yyyy-MM-ddTHH:mm:ss+00:00")
$we = $end.ToString("yyyy-MM-ddTHH:mm:ss+00:00")
$stamp = $end.ToString("yyyyMMdd_HHmmss")
$prefix = "accept_live_record_$stamp"

Set-Location $root
python -B scripts/run_consistency_acceptance.py --window-start-utc $ws --window-end-utc $we --snapshot-dir $latest.FullName --out-prefix $prefix
