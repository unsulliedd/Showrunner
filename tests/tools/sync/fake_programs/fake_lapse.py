"""Stands in for lapse: copies the subtitle to the output, or beside it when the verdict asked for is not solid, prints
the JSON line lapse prints, and writes the arguments it was given to a file."""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

arguments = sys.argv[1:]
Path(os.environ["FAKE_ARGS"]).write_text("\n".join(arguments), encoding="utf-8")
if os.environ.get("FAKE_MODE") == "slow":
    time.sleep(30)
verdict = os.environ.get("FAKE_VERDICT", "solid")
output = Path(arguments[arguments.index("--output") + 1])
if verdict != "solid":
    output = output.with_name(f"{output.stem}.lapse-unsure{output.suffix}")
answer = json.loads(os.environ.get("FAKE_ANSWER", "{}"))
written = os.environ.get("FAKE_MODE") != "few"
if written:
    shutil.copyfile(arguments[1], output)
print("Listening to the audio 40%", file=sys.stderr)
line = {"offset_ms": 0, "ratio": 1, "confidence": 0.5, "verdict": verdict, "written": written, "output": str(output)}
if not written:
    line["why"] = "fewer than 10 lines"
print(json.dumps({**line, **answer}))
sys.exit(2 if not written else 0 if verdict == "solid" else 3)
