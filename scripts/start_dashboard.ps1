$ErrorActionPreference = "Stop"

$env:PYTHONDONTWRITEBYTECODE = "1"
$env:PYTHONUNBUFFERED = "1"

if (-not $env:V5_STATE_DIR -or $env:V5_STATE_DIR.Trim() -eq "") {
  $env:V5_STATE_DIR = "c:\Users\xqw13\6celue_v5\state_live"
}

$repo = Split-Path $PSScriptRoot -Parent
Set-Location $repo
$pyCandidate = Join-Path $repo ".venv\Scripts\python.exe"
$py = "python"
if (Test-Path $pyCandidate) {
  $py = $pyCandidate
}
& $py -m streamlit run dashboard\app.py --server.port 8501 --server.address 127.0.0.1
