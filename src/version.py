"""Which git commit the running code is from (shown in the Streamlit sidebar)."""

from __future__ import annotations

import subprocess
from functools import cache
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent


@cache
def deployed_commit() -> str:
    """Short hash and date of the checked-out commit, e.g. "0476aab (2026-12-03)".

    Empty string if git or the .git directory isn't available.
    """
    try:
        out = subprocess.run(
            ["git", "log", "-1", "--format=%h (%cs)"],
            cwd=_ROOT,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip()
