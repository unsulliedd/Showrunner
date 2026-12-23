"""Reading the bottom of a video's picture as grey frames with ffmpeg: what burned-in captions are looked for in."""

from __future__ import annotations

import tempfile
import threading
from pathlib import Path

from showrunner.tools.process import TEMP_PREFIX, ProgramNotFoundError, run


class FramesError(Exception):
    """ffmpeg could not read the frames."""


def read_frames(
    ffmpeg: Path,
    video: Path,
    start: float,
    end: float,
    *,
    rate: float,
    bottom: float,
    width: int,
    height: int,
    cancel: threading.Event | None = None,
) -> bytes:
    """The frames of `video` from `start` to `end` seconds, `rate` a second: the bottom `bottom` share of the picture,
    scaled to `width` by `height`, one grey byte a pixel, frame after frame. Raises `FramesError` where ffmpeg fails;
    Cancel ends it with `ProcessCancelledError`.

    shortcut: the bottom part is scaled to a fixed size, so a picture not 16:9 is stretched sideways; read the size
    from the scan if captions of such videos read badly.
    shortcut: a stretch is held in memory whole (at 1920 by 378 and 4 a second, about 2.9 MB a second of video); read it
    in pieces if a hole of many minutes turns up."""
    picture = f"fps={rate},crop=iw:ih*{bottom}:0:ih*{1 - bottom},scale={width}:{height},format=gray"
    with tempfile.TemporaryDirectory(prefix=TEMP_PREFIX) as folder:
        output = Path(folder) / "frames.raw"
        arguments = [
            ffmpeg,
            "-nostdin",
            "-v",
            "error",
            "-ss",
            f"{start:.3f}",
            "-i",
            video,
            "-t",
            f"{max(end - start, 0.0):.3f}",
            "-an",
            "-sn",
            "-dn",
            "-vf",
            picture,
            "-f",
            "rawvideo",
            "-y",
            output,
        ]
        try:
            result = run(arguments, cancel=cancel)
        except ProgramNotFoundError as error:
            raise FramesError(str(error)) from error
        if result.returncode != 0:
            raise FramesError(result.stderr.strip() or f"ffmpeg ended with exit code {result.returncode}")
        try:
            return output.read_bytes()
        except OSError as error:
            raise FramesError(str(error)) from error
