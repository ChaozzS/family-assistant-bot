# Stops Family Assistant Bot started by start_bot.bat (hidden or not): kills the restart loop and the bot process tree.
$loops = Get-CimInstance Win32_Process -Filter "Name='cmd.exe'" |
    Where-Object { $_.CommandLine -like '*start_bot.bat*' }
if (-not $loops) {
    Write-Host "Family Assistant Bot is not running."
    exit 0
}
foreach ($p in $loops) {
    taskkill /PID $p.ProcessId /T /F | Out-Null
}
Write-Host "Family Assistant Bot stopped."
