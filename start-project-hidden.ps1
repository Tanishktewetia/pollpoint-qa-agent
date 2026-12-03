# Starts PollPoint QA Agent: the tray launcher brings up the database, API, worker,
# interface and the app window. Running it again while the app is up simply
# shows the window; the launcher itself guarantees a single instance.
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonw)) {
    throw 'Project Python environment is missing. Create .venv and install requirements.txt first.'
}
Start-Process -FilePath $pythonw -ArgumentList @('-m', 'app.desktop.tray') -WorkingDirectory $root | Out-Null
Write-Host 'PollPoint QA Agent is starting. Its window opens in a few seconds and shows startup progress.'
Write-Host 'The tray icon is beside the clock (open the ^ hidden-icons menu if you do not see it).'
