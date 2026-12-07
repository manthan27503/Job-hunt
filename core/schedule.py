"""Windows Task Scheduler integration for the daily 3:00 PM IST run.

One task, named TASK_NAME, runs scheduled_run.ps1 from the project folder.
install() uses Register-ScheduledTask -Force, so running it twice replaces
the task instead of creating a duplicate. status() also looks for any other
task that runs this project's cli.py, which would be a duplicate under a
different name.

The trigger's start boundary carries an explicit +05:30 offset, so the task
fires at 15:00 IST even if the PC's time zone is changed later. "Start when
available" makes a missed run (PC asleep or off at 3 PM) start as soon as
possible afterwards.

Limitation, stated plainly: the task runs as you, "only when you are logged
on". Running while logged off would need your Windows password stored in the
task, which this tool deliberately does not ask for.
"""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from core.clock import IST

TASK_NAME = "jobhunt-daily-3pm-IST"
RUN_HOUR_IST = 15


def _ps(script: str, timeout: int = 60) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
        capture_output=True, text=True, timeout=timeout,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _next_boundary() -> str:
    now = datetime.now(IST)
    first = now.replace(hour=RUN_HOUR_IST, minute=0, second=0, microsecond=0)
    if first <= now:
        first += timedelta(days=1)
    return first.strftime("%Y-%m-%dT%H:%M:%S+05:30")


def install(root: Path) -> tuple[bool, str]:
    runner = root / "scheduled_run.ps1"
    if not runner.exists():
        return False, f"missing {runner}"
    arg = f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{runner}"'
    script = f"""
$ErrorActionPreference = 'Stop'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument '{arg}' -WorkingDirectory '{root}'
$trigger = New-ScheduledTaskTrigger -Daily -At '15:00'
$trigger.StartBoundary = '{_next_boundary()}'
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 2) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RestartCount 2 -RestartInterval (New-TimeSpan -Minutes 15)
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\\$env:USERNAME" -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $action -Trigger $trigger -Settings $settings `
    -Principal $principal -Description 'jobhunt: daily job search at 3:00 PM IST. Writes reports and drafts only; never sends anything.' -Force | Out-Null
'ok'
"""
    code, out, err = _ps(script)
    if code != 0 or "ok" not in out:
        return False, err or out or f"powershell exit {code}"
    return True, f"task '{TASK_NAME}' registered"


def remove() -> tuple[bool, str]:
    code, out, err = _ps(
        f"Unregister-ScheduledTask -TaskName '{TASK_NAME}' -Confirm:$false -ErrorAction Stop; 'ok'"
    )
    return code == 0, out or err


def status(root: Path) -> dict:
    """Read the task back from Task Scheduler. Never guesses: every field
    comes from Get-ScheduledTask / Get-ScheduledTaskInfo."""
    script = f"""
$ErrorActionPreference = 'SilentlyContinue'
$t = Get-ScheduledTask -TaskName '{TASK_NAME}'
$out = @{{ exists = [bool]$t }}
if ($t) {{
  $i = $t | Get-ScheduledTaskInfo
  $out.state = [string]$t.State
  $out.execute = $t.Actions[0].Execute
  $out.arguments = $t.Actions[0].Arguments
  $out.workdir = $t.Actions[0].WorkingDirectory
  $out.start_boundary = $t.Triggers[0].StartBoundary
  $out.days_interval = $t.Triggers[0].DaysInterval
  $out.trigger_type = $t.Triggers[0].CimClass.CimClassName
  $out.start_when_available = $t.Settings.StartWhenAvailable
  $out.multiple_instances = [string]$t.Settings.MultipleInstances
  $out.logon_type = [string]$t.Principal.LogonType
  $out.user = $t.Principal.UserId
  $out.next_run = if ($i.NextRunTime) {{ $i.NextRunTime.ToString('s') }} else {{ '' }}
  $out.last_run = if ($i.LastRunTime -and $i.LastRunTime.Year -gt 2000) {{ $i.LastRunTime.ToString('s') }} else {{ '' }}
  $out.last_result = $i.LastTaskResult
}}
$root = '{str(root).lower()}'
$out.others = @(Get-ScheduledTask | Where-Object {{
  $_.TaskName -ne '{TASK_NAME}' -and (
    (($_.Actions | ForEach-Object {{ "$($_.Execute) $($_.Arguments) $($_.WorkingDirectory)" }}) -join ' ').ToLower().Contains($root)
  )
}} | ForEach-Object {{ $_.TaskPath + $_.TaskName }})
$out.timezone = (Get-TimeZone).Id
$out | ConvertTo-Json -Compress
"""
    code, out, err = _ps(script, timeout=90)
    try:
        info = json.loads(out) if out else {"exists": False}
    except json.JSONDecodeError:
        info = {"exists": False, "error": err or out}
    info["problems"] = problems(info, root)
    return info


def problems(info: dict, root: Path) -> list[str]:
    """Everything that would make the 3 PM IST run not happen as intended."""
    out: list[str] = []
    if not info.get("exists"):
        return ["task is not installed; run `jobhunt schedule install`"]
    if "scheduled_run.ps1" not in (info.get("arguments") or ""):
        out.append("task does not run scheduled_run.ps1")
    if (info.get("workdir") or "").rstrip("\\").lower() != str(root).rstrip("\\").lower():
        out.append(f"working directory is {info.get('workdir')}, expected {root}")
    sb = info.get("start_boundary") or ""
    if "T15:00:00" not in sb:
        out.append(f"trigger time is {sb}, expected 15:00")
    if sb and not sb.endswith("+05:30") and info.get("timezone") != "India Standard Time":
        out.append("trigger has no IST offset and the PC is not on India Standard Time")
    if "Daily" not in (info.get("trigger_type") or "") or int(info.get("days_interval") or 0) != 1:
        out.append("trigger is not daily")
    if not info.get("start_when_available"):
        out.append("'run as soon as possible after a missed start' is off")
    if (info.get("state") or "").lower() == "disabled":
        out.append("task is disabled")
    if info.get("others"):
        out.append(f"other tasks also run this project (possible duplicates): {', '.join(info['others'])}")
    return out
