param(
    [string]$Python
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$pythonArgs = @()
if (!$Python) {
    $pythonLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pythonLauncher) {
        $Python = $pythonLauncher.Source
        $pythonArgs = @('-3.12')
    } else {
        $pythonCommand = Get-Command python.exe -ErrorAction SilentlyContinue
        if (!$pythonCommand) { throw 'Install Python 3.12 x64 or run install.ps1 -Python with its executable path.' }
        $Python = $pythonCommand.Source
    }
}
& $Python @pythonArgs -B -c "import platform,sys; sys.exit(sys.platform != 'win32' or sys.version_info[:2] != (3, 12) or platform.machine().upper() not in ('AMD64', 'X86_64'))"
if ($LASTEXITCODE) { throw 'A Windows x64 Python 3.12 interpreter is required. Use install.ps1 -Python to select one.' }
$npm = Get-Command npm.cmd -ErrorAction SilentlyContinue
if (!$npm) { throw 'Install Node.js x64 with npm and reopen PowerShell.' }
& $Python @pythonArgs -B (Join-Path $root 'launcher.py') --measure
if ($LASTEXITCODE) { throw 'Install disk budget is unavailable.' }
$venv = Join-Path $root 'runtime\venv'
& $Python @pythonArgs -B -m venv $venv
if ($LASTEXITCODE) { throw 'Could not create the isolated Python environment.' }
$env:PIP_DISABLE_PIP_VERSION_CHECK = '1'
& (Join-Path $venv 'Scripts\python.exe') -B -m pip install --no-cache-dir -r (Join-Path $root 'source\api\services\api\requirements.lock.txt')
if ($LASTEXITCODE) { throw 'Python dependency installation failed.' }
foreach ($component in @('harness','source\web\apps\web')) {
    Push-Location (Join-Path $root $component)
    try {
        & $npm.Source ci --ignore-scripts --no-audit --no-fund --cache (Join-Path $root 'runtime\npm-cache')
        if ($LASTEXITCODE) { throw "npm install failed in $component." }
    } finally { Pop-Location }
    & (Join-Path $venv 'Scripts\python.exe') -B (Join-Path $root 'launcher.py') --measure
    if ($LASTEXITCODE) { throw 'Dependency installation exceeded its allocated disk budget.' }
}

