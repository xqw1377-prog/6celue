# wait_scan_report.ps1 — 阻塞等待扫描报告落盘
$t = 0
$target = Join-Path $PSScriptRoot "..\..\outputs\freq_wr_return_scan_all.json"
while (!(Test-Path $target) -and $t -lt 1500) {
    Start-Sleep -Seconds 20
    $t += 20
}
if (Test-Path $target) {
    Write-Host ("REPORT READY after " + $t + "s")
} else {
    Write-Host "TIMEOUT waiting for report"
}
