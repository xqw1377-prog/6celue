# wait_report.ps1 — 阻塞等待指定报告文件落盘
# 用法: powershell -File scripts/lab/wait_report.ps1 <相对repo的文件路径> [超时秒]
param(
    [Parameter(Mandatory = $true)][string]$RelPath,
    [int]$TimeoutS = 1800
)
$repo = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$target = Join-Path $repo $RelPath
$t = 0
while (!(Test-Path $target) -and $t -lt $TimeoutS) {
    Start-Sleep -Seconds 20
    $t += 20
}
if (Test-Path $target) {
    Write-Host ("REPORT READY after " + $t + "s: " + $target)
} else {
    Write-Host ("TIMEOUT after " + $TimeoutS + "s waiting for " + $target)
}
