$ErrorActionPreference = "Stop"

Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like '*main_v5.py*--live*' } |
    Select-Object ProcessId, CreationDate, CommandLine |
    Format-List

