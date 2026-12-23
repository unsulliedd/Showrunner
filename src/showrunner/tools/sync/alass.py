"""The alass adapter: lines the subtitle up with the reference block by block, so a part cut out of the video or an ad
break leaves the rest in place, each block with its own shift.

alass reads a reference subtitle by itself and a video's audio through ffmpeg and ffprobe, whose paths it takes from
its environment. It gives no score: what it reports is the shift of each block and the frame rate ratio it applied.
"""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar, Self

from showrunner.tools.process import TEMP_PREFIX, ProgramNotFoundError, RunResult, run
from showrunner.tools.sync.base import (
    IN_SYNC_BELOW,
    Setting,
    SettingKind,
    SyncError,
    SyncOutcome,
    SyncRequest,
    subtitle_length,
    utf8_copy,
)

NAME = "alass"
NO_SPLIT = "off"
_SETTINGS = (
    Setting("splits", SettingKind.CHOICE, "", (NO_SPLIT,)),  # empty: blocks may move apart
    Setting("split_penalty", SettingKind.NUMBER, "7"),  # what every split costs; higher gives fewer
)
# One line for every group of lines moved by the same amount, the amount as [-]H:MM:SS.mmm.
_SHIFT = re.compile(r"shifted block of \d+ subtitles with length \S+ by (-?)(\d+):(\d+):(\d+)\.(\d+)")
# "1" when the frame rates agree, otherwise the ratio applied, such as "25/23.976".
_RATIO = re.compile(r"ratio is ([\d.]+)(?:/([\d.]+))?")


class AlassAdapter:
    name: ClassVar[str] = NAME
    settings: ClassVar[tuple[Setting, ...]] = _SETTINGS
    # Not measured on real files. alass reports no score, so it has no score threshold.
    defaults: ClassVar[dict[str, str]] = {IN_SYNC_BELOW: "0.3"}

    @classmethod
    def found(cls, ffmpeg: Path | None, programs: Mapping[str, Path]) -> Self | None:
        program = programs.get(NAME)
        return cls(program, ffmpeg) if program is not None else None

    def __init__(self, program: Path, ffmpeg: Path | None = None) -> None:
        self._program = program
        self._ffmpeg = ffmpeg
        self.audio = ffmpeg is not None

    def sync(self, request: SyncRequest) -> SyncOutcome:
        """Raises `SyncError` where alass fails or the audio is asked for without ffmpeg; Cancel ends it with
        `ProcessCancelledError`."""
        if request.reference is None and self._ffmpeg is None:
            raise SyncError("syncing to the audio needs ffmpeg")
        length = subtitle_length(request.subtitle, request.language)
        env = dict(os.environ)
        if self._ffmpeg is not None:
            env["ALASS_FFMPEG_PATH"] = str(self._ffmpeg)
            env["ALASS_FFPROBE_PATH"] = str(self._ffmpeg.with_name("ffprobe" + self._ffmpeg.suffix))
        with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX) as folder:
            source = utf8_copy(request.subtitle, request.language, Path(folder))
            arguments = [
                self._program,
                request.reference or request.video,
                source,
                request.output,
                "--encoding-inc",
                "utf-8",
                *_options(request.settings),
                *(["--disable-fps-guessing"] if request.stretched else []),
            ]
            try:
                result = run(arguments, cancel=request.cancel, env=env)
            except ProgramNotFoundError as error:
                raise SyncError(str(error)) from error
        if result.returncode != 0:
            raise SyncError(_reason(result) or f"{NAME} ended with exit code {result.returncode}")
        shifts = [_seconds(found) for found in _SHIFT.finditer(result.stdout)]
        if not shifts:
            raise SyncError(f"{NAME} reported no shift")
        ratio = _RATIO.search(result.stdout)
        scale = 1.0 if ratio is None else float(ratio[1]) / float(ratio[2] or 1)
        # Of a file moved in blocks, the block moved furthest, so the in-sync check sees the largest move.
        return SyncOutcome(offset=max(shifts, key=abs), scale=scale, length=length)


def _reason(result: RunResult) -> str:
    """What alass says went wrong: it prints its error and each cause on standard output."""
    said = [line.strip() for line in result.stdout.splitlines() if line.startswith(("error:", "caused by:"))]
    return "; ".join(said) or result.stderr.strip()


def _options(settings: Mapping[str, str]) -> list[str]:
    if settings.get("splits") == NO_SPLIT:
        return ["--no-split"]
    return ["--split-penalty", settings["split_penalty"]] if settings.get("split_penalty") else []


def _seconds(found: re.Match[str]) -> float:
    sign, hours, minutes, seconds, millis = found.groups()
    total = int(hours) * 3600 + int(minutes) * 60 + int(seconds) + int(millis) / 1000
    return -total if sign else total
