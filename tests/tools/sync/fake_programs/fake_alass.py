"""Stands in for alass-cli: copies the subtitle to the output, prints what the test asks for through environment
variables, and writes the arguments and the ffmpeg paths it was given to a file."""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

arguments = sys.argv[1:]
seen = [*arguments, os.environ.get("ALASS_FFMPEG_PATH", ""), os.environ.get("ALASS_FFPROBE_PATH", "")]
Path(os.environ["FAKE_ARGS"]).write_text("\n".join(seen), encoding="utf-8")
if os.environ.get("FAKE_MODE") == "slow":
    time.sleep(30)
if os.environ.get("FAKE_MODE") == "refuse":
    print("error: reference file has no audio", file=sys.stderr)
    sys.exit(1)
if os.environ.get("FAKE_MODE") == "parse":
    print("error: parsing subtitle file failed\ncaused by: parse error at line `4`\n\nnot: more detail")
    sys.exit(1)
shutil.copyfile(arguments[1], arguments[2])
print(os.environ.get("FAKE_STDOUT", "shifted block of 2 subtitles with length 0:16:39.000 by 0:00:00.000"))
