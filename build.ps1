$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root 'runtime\venv\Scripts\python.exe'
& $python -B (Join-Path $root 'launcher.py') --measure
if ($LASTEXITCODE) { throw 'Build disk budget is unavailable.' }
Push-Location (Join-Path $root 'source\web\apps\web')
try {
    $env:API_BASE_URL = 'http://127.0.0.1:8262'
    $env:NEXT_DIST_DIR = '.next-multiagent'
    $env:NEXT_TELEMETRY_DISABLED = '1'
    & (Join-Path $root 'harness\node_modules\node-win-x64\bin\node.exe') ./node_modules/next/dist/bin/next build
    if ($LASTEXITCODE) { throw 'Next.js build failed.' }
} finally { Pop-Location }
& $python -B (Join-Path $root 'launcher.py') --measure
if ($LASTEXITCODE) { throw 'Build exceeded its allocated disk budget.' }

