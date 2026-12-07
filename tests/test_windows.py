"""PowerShell execution and scheduled-execution plumbing."""

import os
import subprocess
from pathlib import Path

import pytest

from core.schedule import TASK_NAME, _next_boundary, problems

ROOT = Path(__file__).resolve().parent.parent
windows = pytest.mark.skipif(os.name != "nt", reason="Windows only")

GOOD = {
    "exists": True, "state": "Ready", "arguments": f'-NoProfile -File "{ROOT}\\scheduled_run.ps1"',
    "workdir": str(ROOT), "start_boundary": "2026-10-23T15:00:00+05:30", "trigger_type": "MSFT_TaskDailyTrigger",
    "days_interval": 1, "start_when_available": True, "others": [], "timezone": "India Standard Time",
}


def test_schedule_checks_pass_for_a_correct_task():
    assert problems(dict(GOOD), ROOT) == []


@pytest.mark.parametrize("change,expect", [
    ({"exists": False}, "not installed"),
    ({"start_boundary": "2026-10-23T09:00:00+05:30"}, "expected 15:00"),
    ({"start_when_available": False}, "missed start"),
    ({"days_interval": 7}, "not daily"),
    ({"workdir": "C:\\elsewhere"}, "working directory"),
    ({"others": ["\\old-jobhunt"]}, "duplicates"),
    ({"state": "Disabled"}, "disabled"),
])
def test_schedule_checks_catch_problems(change, expect):
    info = dict(GOOD)
    info.update(change)
    assert any(expect in p for p in problems(info, ROOT))


def test_trigger_boundary_is_3pm_ist():
    b = _next_boundary()
    assert b.endswith("T15:00:00+05:30")


@windows
def test_scheduled_runner_script_parses():
    script = ROOT / "scheduled_run.ps1"
    cmd = (
        "$e=$null; [System.Management.Automation.Language.Parser]::ParseFile("
        f"'{script}', [ref]$null, [ref]$e) | Out-Null; $e.Count"
    )
    out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", cmd], capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "0", out.stdout + out.stderr


@windows
def test_batch_wrapper_runs_cli():
    out = subprocess.run(["cmd.exe", "/c", str(ROOT / "jobhunt.bat"), "sources"], capture_output=True, text=True,
                         timeout=120, cwd=ROOT)
    assert out.returncode == 0, out.stderr
    assert "jooble" in out.stdout and "workday" in out.stdout


@windows
def test_powershell_wrapper_runs_cli():
    out = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ROOT / "jobhunt.ps1"), "sources"],
        capture_output=True, text=True, timeout=120, cwd=ROOT,
    )
    assert out.returncode == 0, out.stderr
    assert "greenhouse" in out.stdout


def test_task_name_mentions_time():
    assert "3pm" in TASK_NAME.lower() and "ist" in TASK_NAME.lower()
