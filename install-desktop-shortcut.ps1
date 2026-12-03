$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
if (!(Test-Path -LiteralPath $pythonw)) {
    throw 'Project virtual environment is missing. Create .venv and install requirements.txt first.'
}
& $pythonw -m app.desktop.tray --create-icon
if (!(Test-Path -LiteralPath (Join-Path $root 'assets\survey-agent.ico'))) {
    throw 'Could not generate the PollPoint QA Agent shortcut icon.'
}

# WScript launches pythonw as an extra no-console boundary for the tray app.
$vbsPath = Join-Path $root 'start-survey-agent.vbs'
$escapedRoot = $root.Replace('"', '""')
$escapedPythonw = $pythonw.Replace('"', '""')
$vbs = @"
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = "$escapedRoot"
shell.Run """$escapedPythonw"" -m app.desktop.tray", 0, False
"@
Set-Content -LiteralPath $vbsPath -Value $vbs -Encoding ascii

$desktop = [Environment]::GetFolderPath('Desktop')
$shortcutPath = Join-Path $desktop 'PollPoint QA Agent.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($shortcutPath)
$shortcut.TargetPath = Join-Path $env:WINDIR 'System32\wscript.exe'
$shortcut.Arguments = '//B //Nologo "' + $vbsPath + '"'
$shortcut.WorkingDirectory = $root
$shortcut.IconLocation = (Join-Path $root 'assets\survey-agent.ico') + ',0'
$shortcut.Description = 'Start PollPoint QA Agent (database, API, worker and app window).'
$shortcut.Save()
Write-Host "Created desktop shortcut: $shortcutPath"
