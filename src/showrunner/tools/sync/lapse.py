"""The lapse adapter: finds whether the subtitle is shifted, drifting (a frame rate change) or cut, and moves it,
part by part where it was cut.

lapse reads the video's audio with the FFmpeg built into it, so it needs no other program. It ends with a verdict: a
result it does not stand behind is written beside the output path instead of on it, and the adapter moves it there and
reports it as unsure.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import ClassVar, Self

from showrunner.tools.process import TEMP_PREFIX, ProgramNotFoundError, run
from showrunner.tools.sync.base import (
    IN_SYNC_BELOW,
    UNSURE_BELOW,
    Setting,
    SettingKind,
    SyncError,
    SyncOutcome,
    SyncRequest,
    subtitle_length,
    utf8_copy,
)

NAME = "lapse"
_SOLID = "solid"
_ONE_OFFSET = "nosplit"
# The modes of one offset for the whole file.
ONE_SHIFT = frozenset({_ONE_OFFSET, "ols"})
# The exit code of a verdict short of solid, whose result is still written.
_NOT_SOLID = 3
_SETTINGS = (
    # Empty lets lapse work out what the file needs; the others are one offset, one offset and a stretch, and parts.
    Setting("mode", SettingKind.CHOICE, "", ("nosplit", "ols", "split")),
    Setting("confidence", SettingKind.NUMBER, "8"),  # how far the answer must stand out of the noise to be solid
)


class LapseAdapter:
    name: ClassVar[str] = NAME
    settings: ClassVar[tuple[Setting, ...]] = _SETTINGS
    # Not measured on real files. lapse's own verdict decides unsure; its score is the share of the subtitle that
    # landed on speech, which no threshold here has been set against.
    defaults: ClassVar[dict[str, str]] = {IN_SYNC_BELOW: "0.3", UNSURE_BELOW: "0"}
    audio = True

    @classmethod
    def found(cls, ffmpeg: Path | None, programs: Mapping[str, Path]) -> Self | None:
        program = programs.get(NAME)
        return cls(program) if program is not None else None

    def __init__(self, program: Path) -> None:
        self._program = program

    def sync(self, request: SyncRequest) -> SyncOutcome:
        """Raises `SyncError` where lapse fails or writes no result; Cancel ends it with `ProcessCancelledError`."""
        length = subtitle_length(request.subtitle, request.language)
        with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX) as folder:
            source = utf8_copy(request.subtitle, request.language, Path(folder))
            arguments = [
                self._program,
                request.reference or request.video,
                source,
                *_options(request),
                "--output",
                request.output,
                "--no-backup",
                "--json",
            ]
            try:
                result = run(arguments, cancel=request.cancel)
            except ProgramNotFoundError as error:
                raise SyncError(str(error)) from error
        answer = next((json.loads(line) for line in reversed(result.stdout.splitlines()) if line.startswith("{")), {})
        if result.returncode not in (0, _NOT_SOLID) or not answer.get("written"):
            why = answer.get("why") or result.stderr.strip()
            raise SyncError(why or f"{NAME} ended with exit code {result.returncode}")
        written = Path(answer["output"])
        if written != request.output:
            os.replace(written, request.output)
        offsets = answer.get("offsets") or [answer["offset_ms"]]
        return SyncOutcome(
            # Of a file moved in parts, the part moved furthest, so the in-sync check sees the largest move.
            offset=max(offsets, key=abs) / 1000,
            scale=float(answer.get("ratio", 1.0)),
            score=float(answer.get("confidence", 1.0)),
            unsure=answer.get("verdict") != _SOLID,
            length=length,
        )


def _options(request: SyncRequest) -> list[str]:
    settings = request.settings
    # Stretched already: one offset, unless a mode was chosen.
    mode = settings.get("mode") or (_ONE_OFFSET if request.stretched else "")
    options = [mode] if mode else []
    if settings.get("confidence"):
        options += ["--confidence", settings["confidence"]]
    if request.reference is None:
        # lapse takes the video's own subtitle track as the reference when it has one; that track need not be in
        # time with the speech, so the audio is always listened to.
        options.append("--no-embedded")
    return options
