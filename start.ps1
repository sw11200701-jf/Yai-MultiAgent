param(
    [ValidateSet('fixture','deepseek')][string]$Mode = 'fixture',
    [switch]$Verification
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$python = Join-Path $root 'runtime\venv\Scripts\python.exe'
if ($Mode -eq 'deepseek' -and !$env:ZHANGPU_HARNESS_DEEPSEEK_KEY) {
    throw 'Set ZHANGPU_HARNESS_DEEPSEEK_KEY to a separately authorized deployment credential.'
}
$marker = Join-Path $root 'runtime\launcher.json'
$launchId = [guid]::NewGuid().ToString('N')
$arguments = @('-B','launcher.py','--mode',$Mode,'--launch-id',$launchId)
if ($Verification) { $arguments += '--verification' }
$process = Start-Process -FilePath $python -WorkingDirectory $root -ArgumentList $arguments -WindowStyle Hidden -PassThru
for ($attempt = 0; $attempt -lt 150; $attempt++) {
    if ($process.HasExited) { throw 'Upgrade startup exited. Check runtime/logs.' }
    if (Test-Path -LiteralPath $marker) {
        $started = Get-Content -LiteralPath $marker -Raw | ConvertFrom-Json
        if ($started.launch_id -eq $launchId) {
            Write-Output 'Web http://127.0.0.1:3262/?page=workbench'
            Write-Output 'API http://127.0.0.1:8262/healthz'
            return
        }
    }
    Start-Sleep -Milliseconds 350
}
throw 'Upgrade startup timed out. Check runtime/logs.'

