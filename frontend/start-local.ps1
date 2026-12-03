$apiKeyLine = Get-Content (Join-Path $PSScriptRoot '..\.env') | Where-Object { $_ -match '^API_KEY=' } | Select-Object -First 1
if (-not $apiKeyLine) { throw 'API_KEY is missing from the project .env file.' }
$env:API_URL = 'http://127.0.0.1:8000'
$env:API_KEY = $apiKeyLine.Substring(8)
$env:DASHBOARD_USERNAME = ''
$env:DASHBOARD_PASSWORD = ''
$env:ALLOW_LOCAL_NO_AUTH = 'true'
npx next dev --hostname 127.0.0.1
