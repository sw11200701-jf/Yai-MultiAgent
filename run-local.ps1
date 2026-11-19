$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$runtime = Join-Path $root 'runtime'
$web = Join-Path $root 'source\web\apps\web'
$python = Join-Path $runtime 'venv\Scripts\python.exe'
$node = Join-Path $root 'harness\node_modules\node-win-x64\bin\node.exe'
$dependencies = @($python, $node, (Join-Path $web 'node_modules\next\dist\bin\next'))

if ($dependencies | Where-Object { !(Test-Path -LiteralPath $_ -PathType Leaf) }) {
    & (Join-Path $root 'install.ps1')
}
if (!(Test-Path -LiteralPath (Join-Path $web '.next-multiagent\BUILD_ID') -PathType Leaf)) {
    & (Join-Path $root 'build.ps1')
}

$url = 'http://127.0.0.1:3262/?page=workbench'
$marker = Join-Path $runtime 'launcher.json'
$ready = $false
if (Test-Path -LiteralPath $marker -PathType Leaf) {
    try {
        $current = Get-Content -LiteralPath $marker -Raw | ConvertFrom-Json
        if (Get-Process -Id $current.pid -ErrorAction SilentlyContinue) {
            $ready = (Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:3262/api/v1/auth/status' -TimeoutSec 5).StatusCode -eq 200
        }
    } catch {
        $ready = $false
    }
}
if (!$ready) { & (Join-Path $root 'start.ps1') }
Start-Process $url
