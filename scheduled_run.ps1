# Daily scheduled run. Windows Task Scheduler calls this at 3:00 PM IST.
#
# It runs exactly the same command as a manual run (cli.py run), with the
# project folder as the working directory so .env, data\ and drafts\ resolve
# the same way. Output goes to logs\scheduled-<date>_<time>.log, and the exit
# code plus a one-line summary goes to logs\scheduled-last.txt.
#
# Install, check or remove the task with:
#     .\jobhunt.bat schedule install
#     .\jobhunt.bat schedule status
#     .\jobhunt.bat schedule remove

$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot

$logDir = Join-Path $PSScriptRoot "logs"
if (-not (Test-Path $logDir)) { New-Item -ItemType Directory -Path $logDir | Out-Null }
$stamp = Get-Date -Format "yyyy-MM-dd_HHmm"
$log = Join-Path $logDir "scheduled-$stamp.log"
$last = Join-Path $logDir "scheduled-last.txt"
$py = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    "$(Get-Date -Format s) FAILED: virtual environment not found at $py" | Out-File -FilePath $last -Encoding ascii
    exit 2
}

# UTF-8 everywhere, and no colour codes in the log file.
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
$env:NO_COLOR = "1"
$env:COLUMNS = "140"

# cmd.exe redirection writes the bytes Python produces. PowerShell 5.1
# redirection would re-encode them as UTF-16 and wrap stderr lines as errors.
$cmdline = "`"$py`" cli.py run --scheduled > `"$log`" 2>&1"
& cmd.exe /d /c $cmdline
$code = $LASTEXITCODE

$summary = "$(Get-Date -Format s) exit=$code log=$log"
$summary | Out-File -FilePath $last -Encoding ascii

# Keep the 60 most recent scheduled logs.
Get-ChildItem $logDir -Filter "scheduled-2*.log" | Sort-Object Name -Descending |
    Select-Object -Skip 60 | Remove-Item -Force -ErrorAction SilentlyContinue

exit $code
