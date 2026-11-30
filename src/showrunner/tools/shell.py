"""Showing a file or a folder in File Explorer, selected in the folder that holds it."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def show_in_folder(path: Path) -> bool:
    """Open the folder that holds `path` in File Explorer, with `path` selected; False where there is no File Explorer,
    so the caller opens the folder another way."""
    if sys.platform != "win32":
        return False
    # Explorer reads `/select,` and the path as one argument with only the path quoted; a list of arguments would quote
    # the whole of it, and Explorer then ignores the path and opens its default folder. It hands the window to its
    # running process and ends at once, so it is not waited for.
    subprocess.Popen(f'explorer /select,"{path}"')
    return True
