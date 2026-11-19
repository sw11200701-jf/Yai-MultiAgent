$ErrorActionPreference = 'Stop'
$marker = Join-Path $PSScriptRoot 'runtime\launcher.json'
if (!(Test-Path -LiteralPath $marker)) { return }
$owned = Get-Content -LiteralPath $marker -Raw | ConvertFrom-Json
if (!(Get-Process -Id $owned.pid -ErrorAction SilentlyContinue)) { throw 'Upgrade launcher marker is stale.' }
New-Item -ItemType File -Path (Join-Path $PSScriptRoot 'runtime\stop.request') -Force | Out-Null
for ($attempt = 0; $attempt -lt 80; $attempt++) {
    if (!(Test-Path -LiteralPath $marker)) { return }
    Start-Sleep -Milliseconds 250
}
throw 'Upgrade launcher did not settle.'

