$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$envLines = Get-Content (Join-Path $root '.env')
foreach ($name in @('API_KEY', 'COOKIE_ENCRYPTION_KEY')) {
  $line = $envLines | Where-Object { $_ -match "^$name=" } | Select-Object -First 1
  if ($line) { Set-Item "Env:$name" $line.Substring($name.Length + 1) }
}
. (Join-Path $root 'local-database.ps1')
$env:ALLOW_PRIVATE_NETWORK = 'true'
$env:WORKER_AUTOSTART = 'true'
Set-Location $root
& (Join-Path $root '.venv\Scripts\python.exe') -m uvicorn main:app --host 127.0.0.1 --port 8000 --http h11
