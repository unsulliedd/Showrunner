"""Reading one audio track as plain samples with ffmpeg: what a speech detector listens to."""

from __future__ import annotations

import threading
from pathlib import Path

from showrunner.tools.process import ProgramNotFoundError, run

SAMPLE_RATE = 16000  # samples a second, mono, 16-bit little-endian
# Every layout of five channels or more (5.0, 5.1, 6.1, 7.1) has a front centre, where films and shows put the dialogue.
CENTRE_FROM = 5


class AudioError(Exception):
    """ffmpeg could not read the audio track."""


def read_audio(
    ffmpeg: Path,
    video: Path,
    audio_index: int,
    channels: int | None,
    output: Path,
    *,
    cancel: threading.Event | None = None,
) -> None:
    """Write the `audio_index`-th audio track of `video` (counted among its audio tracks, from 0) to `output` as raw
    16 kHz mono samples: its centre channel where the layout has one, else every channel mixed down. Raises
    `AudioError` where ffmpeg fails; Cancel ends it with `ProcessCancelledError`.

    shortcut: the centre is assumed from the channel count, so a quad (4.0) layout is mixed down, as it has none;
    read the layout from ffprobe if a 4.0 or 2.1 track with dialogue in its centre turns up."""
    mix = ["-af", "pan=mono|c0=FC"] if (channels or 0) >= CENTRE_FROM else ["-ac", "1"]
    arguments = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-i",
        video,
        "-map",
        f"0:a:{audio_index}",
        "-vn",
        "-sn",
        "-dn",
        *mix,
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "s16le",
        "-y",
        output,
    ]
    try:
        result = run(arguments, cancel=cancel)
    except ProgramNotFoundError as error:
        raise AudioError(str(error)) from error
    if result.returncode != 0:
        raise AudioError(result.stderr.strip() or f"ffmpeg ended with exit code {result.returncode}")
