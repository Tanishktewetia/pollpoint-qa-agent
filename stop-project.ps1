# Stops PollPoint QA Agent completely: same as "Quit PollPoint QA Agent" in the tray menu.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
& (Join-Path $root '.venv\Scripts\python.exe') -m app.desktop.tray --quit
if ($LASTEXITCODE -ne 0) { Write-Host 'PollPoint QA Agent is not running.' } else { Write-Host 'PollPoint QA Agent is shutting down.' }
