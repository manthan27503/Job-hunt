"""Single-run lock, so a manual run and the 3 PM scheduled run never write
jobs.csv at the same time. A lock older than MAX_AGE_HOURS, or held by a
process that no longer exists, is treated as stale and taken over."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

MAX_AGE_HOURS = 3


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class RunLock:
    def __init__(self, path: Path):
        self.path = path
        self.held = False

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def holder(self) -> str:
        info = self._read()
        return f"pid {info.get('pid')}, started {info.get('started', '?')}"

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            info = self._read()
            age_h = (time.time() - float(info.get("ts", 0))) / 3600
            if _pid_alive(int(info.get("pid", 0) or 0)) and age_h < MAX_AGE_HOURS:
                return False
            try:
                self.path.unlink()
            except OSError:
                return False
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"pid": os.getpid(), "ts": time.time(), "started": time.strftime("%Y-%m-%d %H:%M:%S")}, fh)
        self.held = True
        return True

    def release(self) -> None:
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass
            self.held = False
