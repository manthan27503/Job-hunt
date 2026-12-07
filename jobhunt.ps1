# Wrapper so you can type .\jobhunt.ps1 run instead of remembering the
# virtual environment path. Passes every argument straight through.
#
#     .\jobhunt.ps1 doctor
#     .\jobhunt.ps1 probe
#     .\jobhunt.ps1 run
#     .\jobhunt.ps1 run --dry-run
#     .\jobhunt.ps1 report
#     .\jobhunt.ps1 resume

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $venvPython)) {
    Write-Host "No virtual environment yet. Run this first:" -ForegroundColor Yellow
    Write-Host "  powershell -ExecutionPolicy Bypass -File setup.ps1"
    exit 1
}

& $venvPython (Join-Path $PSScriptRoot "cli.py") @args
exit $LASTEXITCODE
