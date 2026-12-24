"""What one step of subtitle work is given to run: the engines that carry the steps out take a `StepWork`."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from showrunner.core.language import Language
from showrunner.core.track import Track
from showrunner.stages.subtitles.plan import Step


@dataclass(frozen=True, slots=True)
class StepWork:
    step: Step
    video: Path
    # The subtitle the step works on: the paired file or the previous step's result. None for a step that reads the
    # video: the reference, an embedded track, or a translation, which starts from the reference.
    source: Path | None
    # The reference as read, for the steps that work against it; None for the audio. For the reference's starts step,
    # the speech map it moves them against, which it makes first where it is not there.
    reference: Path | None
    language: (
        Language | None
    )  # of the finished subtitle: the rules to clean it with, the legacy code page it is read in
    track: Track | None  # for a step that reads one out of the video
    output: Path  # where the step writes its result, in the format of its extension
    # The language of the reference, for a translation: the language it is translated from and cleaned for.
    reference_language: Language | None = None
    # For a sync and a shift: the speech map of the reference's starts step, which the result is checked against; None
    # where that step does not run, so no map was read. For a re-split: the voice map alone, which its line ends
    # follow; None without one.
    speech: Path | None = None
    # For a sync: the captions burned into the picture in the reference's holes, as read; None where none were read.
    captions: Path | None = None
    # For a sync and a re-split: the words heard in the video (`words.Heard`), which a re-split starts lines on and a
    # sync lays the lines of a hole without captions on; None where they were not heard.
    words: Path | None = None
    # For a shift, whose `source` is the sync's result: the subtitle as the sync was given it.
    unsynced: Path | None = None
    # For a sync: the video's frame rate, which tells which change to 25 frames a second a subtitle needs.
    frame_rate: float | None = None
    # Takes the fraction of the step done, from 0 to 1, for a step that takes long enough to show it.
    progress: Callable[[float], None] | None = field(default=None, compare=False)


# Runs one step, writing `output`; raises on failure. Called on a background thread.
type Runner = Callable[[StepWork, threading.Event | None], None]
