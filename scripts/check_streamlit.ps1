Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like '*streamlit*' } |
    Select-Object ProcessId, CreationDate, CommandLine |
    Format-List
