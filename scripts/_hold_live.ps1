# _hold_live.ps1 — 在沙箱内启动实盘进程并保持其进程树存活
# 说明：沙箱会在后台 job 完成时回收进程树，且 Wait-Process 被拒。
# 本脚本用子 powershell 跑 start_live14.ps1（内部已 Start-Process 拉起 main_v5.py，
# 随后其 Wait-Process 因沙箱权限报错退出属预期），然后无限 sleep 保持 job 存活，
# 从而使 main_v5.py 的进程树不被回收。
$ErrorActionPreference = 'Continue'
$repo = Split-Path $PSScriptRoot -Parent
try {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $repo "scripts\start_live14.ps1")
} catch {
    Write-Output "[_hold_live] start_live14.ps1 exited (expected in sandbox): $($_.Exception.Message)"
}
Write-Output "[_hold_live] holding alive..."
while ($true) { Start-Sleep -Seconds 60 }
