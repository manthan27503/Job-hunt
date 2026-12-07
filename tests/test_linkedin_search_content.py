"""Run the dependency-free Node regressions for the LinkedIn content script."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest


def test_linkedin_content_script_regressions():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the Chrome content-script regressions")
    test_files = sorted(Path(__file__).parent.glob("linkedin_search_*.test.js"))
    result = subprocess.run(
        [node, "--test", *(str(path) for path in test_files)],
        cwd=Path(__file__).parent.parent,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
