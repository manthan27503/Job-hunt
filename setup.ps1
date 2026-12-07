# jobhunt setup for Windows PowerShell
#
# Run from inside the jobhunt folder:
#     powershell -ExecutionPolicy Bypass -File setup.ps1
#
# Creates a virtual environment, installs dependencies, and makes your .env.
# It does not install Ollama; that is a separate download and the agent runs
# without it.

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

Write-Host ""
Write-Host "jobhunt setup" -ForegroundColor Cyan
Write-Host "-------------"

# --- find a usable Python -------------------------------------------------
$py = $null
foreach ($candidate in @("py", "python", "python3")) {
    try {
        $version = & $candidate -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -eq 0 -and $version) {
            $parts = $version.Trim().Split(".")
            if ([int]$parts[0] -ge 3 -and [int]$parts[1] -ge 10) {
                $py = $candidate
                Write-Host "Python $version found as '$candidate'" -ForegroundColor Green
                break
            }
        }
    } catch { }
}

if (-not $py) {
    Write-Host "No Python 3.10 or newer found." -ForegroundColor Red
    Write-Host "Install it from https://www.python.org/downloads/ and tick"
    Write-Host "'Add python.exe to PATH' during setup, then run this script again."
    exit 1
}

# --- virtual environment --------------------------------------------------
if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment..."
    & $py -m venv .venv
} else {
    Write-Host "Virtual environment already exists, reusing it."
}

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "Virtual environment looks broken. Delete the .venv folder and rerun." -ForegroundColor Red
    exit 1
}

# --- dependencies ---------------------------------------------------------
Write-Host "Installing dependencies..."
& $venvPython -m pip install --quiet --upgrade pip
& $venvPython -m pip install --quiet httpx typer rich python-dotenv beautifulsoup4 openpyxl fpdf2 pypdf pytest
if ($LASTEXITCODE -ne 0) {
    Write-Host "Dependency install failed. Check your internet connection." -ForegroundColor Red
    exit 1
}
Write-Host "Dependencies installed." -ForegroundColor Green

# --- config ---------------------------------------------------------------
if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from the template." -ForegroundColor Green
} else {
    Write-Host ".env already exists, leaving it alone."
}

# --- is Ollama available? -------------------------------------------------
$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if ($ollama) {
    Write-Host "Ollama found." -ForegroundColor Green
} else {
    Write-Host ""
    Write-Host "Ollama is not installed." -ForegroundColor Yellow
    Write-Host "The agent works without it, using rules only. Scoring is still"
    Write-Host "good; the draft emails come from a template rather than a model."
    Write-Host "To add it later: https://ollama.com/download/windows"
    Write-Host "then run:  ollama pull llama3.1:8b"
    Write-Host ""
    Write-Host "Setting LLM_ENABLED=false for now so runs do not wait on it."
    # Write UTF-8 without a BOM. Set-Content in Windows PowerShell 5.1 uses
    # the ANSI code page and can corrupt .env; this is the safe way.
    $envPath = Join-Path $PSScriptRoot ".env"
    $lines = [System.IO.File]::ReadAllLines($envPath) | ForEach-Object {
        if ($_ -match '^LLM_ENABLED=') { 'LLM_ENABLED=false' } else { $_ }
    }
    [System.IO.File]::WriteAllLines($envPath, [string[]]$lines, (New-Object System.Text.UTF8Encoding($false)))
}

Write-Host ""
Write-Host "Done. Next:" -ForegroundColor Cyan
Write-Host "  .\jobhunt.ps1 doctor     check the config"
Write-Host "  .\jobhunt.ps1 probe      test every source, writes nothing"
Write-Host "  .\jobhunt.ps1 run        the real thing"
Write-Host "  .\jobhunt.ps1 schedule install   daily run at 3:00 PM IST"
Write-Host ""
