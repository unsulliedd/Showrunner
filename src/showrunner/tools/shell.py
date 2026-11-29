"""Showing a file in File Explorer, with the file selected."""

from __future__ import annotations

import sys
from pathlib import Path

from showrunner.tools.process import run

_SECONDS = 10.0  # Explorer hands the window to its running process and ends at once


def show_in_folder(path: Path) -> bool:
    """Open the file's folder in File Explorer with the file selected; False where there is no File Explorer, so the
    caller opens the folder another way."""
    if sys.platform != "win32":
        return False
    # Explorer ends with exit code 1 even when it opened the window, so the code says nothing and is not read.
    run(["explorer", f"/select,{path}"], timeout=_SECONDS)
    return True
