$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$settings = @{}
foreach ($line in (Get-Content -LiteralPath (Join-Path $root '.env'))) {
    if ($line -match '^\s*([^#=]+)=(.*)$') { $settings[$Matches[1].Trim()] = $Matches[2] }
}
$mode = if ($settings.DATABASE_MODE) { $settings.DATABASE_MODE.Trim().ToLowerInvariant() } else { 'local' }
if ($mode -eq 'local') {
    # Same pinned CLI and service set as the desktop launcher (app/desktop/tray.py).
    $cli = Join-Path $root 'tools\node_modules\@supabase\cli-windows-x64\bin\supabase.exe'
    if (-not (Test-Path -LiteralPath $cli)) {
        Push-Location (Join-Path $root 'tools'); & npm install --no-audit --no-fund | Out-Null; Pop-Location
    }
    if (-not (Test-Path -LiteralPath $cli)) { throw 'The pinned Supabase CLI is missing. Run npm install in the tools folder.' }
    & $cli start -x 'storage-api,imgproxy,mailpit,postgres-meta,studio,edge-runtime,logflare,vector,supavisor' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not start the local Supabase stack.' }
    $status = (& $cli status -o json 2>$null) -join "`n"
    if ($LASTEXITCODE -ne 0) { throw 'Could not read local Supabase settings.' }
    $parsed = $status | ConvertFrom-Json
    $values = @{ API_URL = $parsed.API_URL; SERVICE_ROLE_KEY = $parsed.SERVICE_ROLE_KEY }
    if (-not $values.API_URL -or -not $values.SERVICE_ROLE_KEY) { throw 'Local Supabase API URL or service key is unavailable.' }
    $env:SUPABASE_URL = $values.API_URL
    $env:SUPABASE_KEY = $values.SERVICE_ROLE_KEY
} elseif ($mode -eq 'supabase') {
    $remotePath = Join-Path $root '.env.supabase'
    if (-not (Test-Path -LiteralPath $remotePath)) { throw 'Missing .env.supabase reconnect settings.' }
    foreach ($line in (Get-Content -LiteralPath $remotePath)) {
        if ($line -match '^\s*(SUPABASE_URL|SUPABASE_KEY)=(.*)$') { Set-Item -Path "Env:$($Matches[1])" -Value $Matches[2] }
    }
    if (-not $env:SUPABASE_URL -or -not $env:SUPABASE_KEY) { throw 'Remote Supabase URL/key is incomplete.' }
} else {
    throw "DATABASE_MODE must be 'local' or 'supabase'."
}
