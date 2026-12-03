$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$envLines = Get-Content (Join-Path $root '.env')
foreach ($name in @('GOOGLE_API_KEY','API_KEY','COOKIE_ENCRYPTION_KEY','RUN_TIMEOUT_SECONDS','WORKER_LEASE_SECONDS')) {
  $line = $envLines | Where-Object { $_ -match "^$name=" } | Select-Object -First 1
  if ($line) { Set-Item "Env:$name" $line.Substring($name.Length + 1) }
}
. (Join-Path $root 'local-database.ps1')
$env:ALLOW_PRIVATE_NETWORK = 'true'
Set-Location $root
& (Join-Path $root '.venv\Scripts\python.exe') -m app.workers.supervisor
