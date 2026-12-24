"""A season whose syncs ran, as their steps keep them: Episode One off the speech in two stretches, Three moved in
parts, one off as a whole and one too far to measure, Five off its meaning pairs, Six of a low score, the others fine.
The screenshot script of the Sync view makes the same season."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from showrunner.app.jobs.results import ResultStore
from showrunner.app.library.library import Library
from showrunner.core.cue import Cue, write_cues
from showrunner.core.media import MediaItem
from showrunner.stages.subtitles import StepKind
from showrunner.stages.subtitles.starts import FRAME
from showrunner.stages.subtitles.sync import SEARCH, Stretches, SyncFound, _write, stretches, windows
from showrunner.tools.sync import IN_SYNC_BELOW, UNSURE_BELOW
from showrunner.ui.quick.preview import subtitle_work
from showrunner.ui.quick.window import WindowController

LENGTH = 2520.0
SAID = [
    Cue(round(at, 3), round(at + 1.4 + 0.5 * (n % 4), 3), f"Line {n + 1}")
    for n in range(400)
    if (at := 5.0 + 6.0 * n + 0.7 * ((n * 7) % 5)) < LENGTH - 10
]
# By episode: the stretches its lines lie off by, with the shift that lays them right.
SPEECH_OFF: dict[int, Stretches] = {
    1: ((720.0, 840.0, 1.2), (1560.0, 1680.0, 1.5)),
    3: ((549.0, 631.0, -2.1), (1047.0, 1109.0, SEARCH)),
    5: ((909.0, 1180.0, 2.3),),
}
PARTS = ((0.0, 549.0, -0.9), (549.0, 631.0, 1.8), (631.0, 1047.0, 4.8), (1047.0, 1109.0, 5.6), (1109.0, LENGTH, 4.8))


def real_files(library: Library, folder: Path) -> Library:
    """The library with its first season's files on disk, as small files of no use but to be stamped."""

    def on_disk(item: MediaItem) -> MediaItem:
        video = folder / item.file.path
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"matroska")
        beside = tuple(replace(s, path=folder / s.path) for s in item.subtitles)
        for subtitle in beside:
            write_cues(subtitle.path, SAID)
        return replace(item, file=replace(item.file, path=video), subtitles=beside)

    return Library(tuple(on_disk(item) if n < 10 else item for n, item in enumerate(library.items)))


def make_syncs(controller: WindowController, store: ResultStore) -> list[Path]:
    """Keep a sync for each file of the open place; the files."""
    speech = bytearray(round(LENGTH / FRAME))
    for cue in SAID:
        speech[round(cue.start / FRAME) : round(cue.end / FRAME)] = b"\x01" * (
            round(cue.end / FRAME) - round(cue.start / FRAME)
        )
    paths = []
    for episode, file in enumerate(controller.workspace.current_files(), start=1):
        work = subtitle_work(file)
        assert work is not None
        (finished,) = work.finished
        cues = []
        for cue in SAID:
            by = next((-s for start, end, s in SPEECH_OFF.get(episode, ()) if start <= cue.start < end), 0.0)
            cues.append(Cue(round(cue.start + by, 3), round(cue.end + by, 3), cue.text))
        output = store.output(work, finished, next(n for n, s in enumerate(finished.steps) if s.kind is StepKind.SYNC))
        output.parent.mkdir(parents=True, exist_ok=True)
        write_cues(output, cues)
        reference, map_ = store.worked_against(work), store.checked_on(work)
        for path in (reference, map_):
            if path is not None:
                path.parent.mkdir(parents=True, exist_ok=True)
        if reference is not None:
            write_cues(reference, [replace(cue, text=cue.text.replace("Line", "Reference")) for cue in SAID])
        if map_ is not None:
            map_.write_bytes(bytes(speech))
        parts = PARTS if episode == 3 else ()
        read = stretches(cues, bytes(speech), (), spans=windows(parts) if parts else None)
        thresholds = {IN_SYNC_BELOW: "0.3", UNSURE_BELOW: "0.2"}
        found = SyncFound("ffsubsync", 3.2, 1.0, 0.5, False, LENGTH, thresholds, moved=read, kept=read, parts=parts)
        if episode == 3:
            found = replace(found, largest=4.8)
        if episode == 5:
            found = replace(found, moved=(), kept=(), pairs_off=((909.0, 1180.0, 2.3),))
        if episode == 6:
            found = replace(found, offset=-0.4, score=0.18)
        _write(output, found)
        paths.append(file.item.file.path)
    return paths
