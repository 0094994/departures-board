# Stops Departures Board and removes the "Start with Windows" entry.
# Project files and Python are left in place.
$key = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
if (Get-ItemProperty -Path $key -Name "DeparturesBoard" -ErrorAction SilentlyContinue) {
    Remove-ItemProperty -Path $key -Name "DeparturesBoard"
    Write-Host "Removed start-with-Windows entry."
}
Get-CimInstance Win32_Process |
    Where-Object { $_.Name -like "python*" -and $_.CommandLine -like "*departures_board*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host "Stopped process $($_.ProcessId)" }
Write-Host "Done."
