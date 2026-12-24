"""The results of slow subtitle work, kept in the data folder so a resumed job reuses what an earlier run made.

Each finished subtitle has a folder named after what it is made of (the video, where it comes from, its language),
and each of its steps a result named after the steps up to it, so a later step's settings changing keeps the earlier
results. Beside each result lies the stamp of every file it was made from: the video, the subtitle it worked on, the
reference. A result is reused only while those stamps hold, so a file changed on disk, or a step before it run again,
runs it again. Folders untouched for the keep time of the settings are removed.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import time
from collections.abc import Collection, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from uuid import uuid4

from showrunner.app.jobs.hashing import FileStamp, stamp
from showrunner.app.jobs.written import WrittenRecord, record_at
from showrunner.app.settings.app_settings import load_settings
from showrunner.app.storage.files import Cleared, delete, entries, is_link, write_json_atomic
from showrunner.app.storage.paths import written_path
from showrunner.core.cue import read_cues, write_cues
from showrunner.stages.subtitles import (
    FinishedSubtitle,
    Step,
    StepKind,
    SubtitlePlan,
    checks_speech,
    reads_captions,
    reads_speech,
    reads_words,
)
from showrunner.stages.subtitles.anchors import Anchors, read_anchors
from showrunner.stages.subtitles.beside import numbered_of, reads_as_cues, reads_as_original
from showrunner.stages.subtitles.captions import REVISION as CAPTIONS_REVISION
from showrunner.stages.subtitles.edits import Edit, Layered, lay
from showrunner.stages.subtitles.heard import read_report as read_heard_report
from showrunner.stages.subtitles.plan import AUDIO, CHANNELS
from showrunner.stages.subtitles.quality import QualityReport, check
from showrunner.stages.subtitles.quality import read_report as read_quality
from showrunner.stages.subtitles.resplit import REVISION as RESPLIT_REVISION
from showrunner.stages.subtitles.resplit_ai import ResplitReport
from showrunner.stages.subtitles.resplit_ai import read_report as read_resplit
from showrunner.stages.subtitles.starts import MOVE_REVISION, VOICE_REVISION, StartsReport
from showrunner.stages.subtitles.starts import REVISION as SPEECH_REVISION
from showrunner.stages.subtitles.starts import read_report as read_starts
from showrunner.stages.subtitles.sync import REVISION as SYNC_REVISION
from showrunner.stages.subtitles.sync import SyncReport, accept, anchors_path, engine_step, read_report
from showrunner.stages.subtitles.timing import REVISION as TIMING_REVISION
from showrunner.stages.subtitles.timing import Fix, read_fixes
from showrunner.stages.subtitles.translate import TranslateReport
from showrunner.stages.subtitles.translate import read_report as read_translation
from showrunner.stages.subtitles.words import REVISION as WORDS_REVISION
from showrunner.tools.dependencies.specs import SILERO_MODEL, SPEECH_MODEL

_log = logging.getLogger(__name__)

_RECORD = ".json"
# Inside the results folder: where a dropped folder goes before it is deleted. Emptied with the rest by Storage, and by
# `prune` once it is old.
_DROPPED = ".dropped"
_RETRY_SECONDS = 0.2

# Each folder's results, with the stamps of what each was made from.
type Records = dict[Path, list[tuple[Path, set[FileStamp]]]]


@dataclass(frozen=True, slots=True)
class ResultStore:
    root: Path
    # What the app wrote beside the videos. It changes as jobs run, so it is no part of what a plan was made with.
    written: WrittenRecord = field(default_factory=lambda: record_at(written_path()), repr=False, compare=False)

    def output(self, plan: SubtitlePlan, finished: FinishedSubtitle, index: int) -> Path:
        """Where step `index` of the finished subtitle keeps its result."""
        made_of = _made_of(plan.video, finished)
        # A sync's thresholds only judge its result, so they are left out: a changed one judges the kept result again.
        steps = tuple(engine_step(step) for step in finished.steps[: index + 1])
        # The reference matters to the steps that work against it, so another reference, or one cleaned with other
        # rules, makes another result.
        key: tuple[object, ...] = (repr(steps), _reference_key(plan), *_cleaning(plan))
        # As do its starts; a plan that keeps them as they are keeps the results made before starts could move.
        if plan.reference is not None and plan.reference.starts is not None:
            key += (repr(plan.reference.starts),)
        key += _revisions(plan, steps)
        return self.root / _digest(made_of) / f"{_digest(key)}.{finished.format}"

    def final(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> Path:
        """The steps' last result, before the user's edits are laid over it."""
        return self.output(plan, finished, len(finished.steps) - 1)

    def laid(self, plan: SubtitlePlan, finished: FinishedSubtitle, edits: Sequence[Edit]) -> Layered | None:
        """The steps' last result with the edits laid over it; None before it is made."""
        result = self.final(plan, finished)
        try:
            return lay(read_cues(result, finished.language), edits) if result.is_file() else None
        except (OSError, ValueError):
            return None

    def edited(self, plan: SubtitlePlan, finished: FinishedSubtitle, edits: Sequence[Edit]) -> Path:
        """Where the subtitle as it goes out is written: the steps' last result itself without edits, else a file of
        its own beside it, named by the edits, so the kept result is never rewritten."""
        final = self.final(plan, finished)
        return final.with_name(f"{final.stem}.{_digest(tuple(edits))}{final.suffix}") if edits else final

    def write_edited(self, plan: SubtitlePlan, finished: FinishedSubtitle, edits: Sequence[Edit]) -> Path | None:
        """Write the subtitle as laid where `edited` names it; None while the steps' result is missing."""
        target = self.edited(plan, finished, edits)
        if not edits:
            return target if target.is_file() else None
        layered = self.laid(plan, finished, edits)
        if layered is None:
            return None
        write_cues(target, layered.cues, like=self.final(plan, finished), language=finished.language)
        return target

    def reads_as(self, plan: SubtitlePlan, finished: FinishedSubtitle, path: Path) -> bool:
        """Whether the finished subtitle's kept result, with its edits laid over it, reads as the file at `path`; once
        it was pruned, whether the file is still as the app wrote it from that result. False before it ran. A file that
        reads as its kept result and has no entry in the record gets one, for when the result is gone; a numbered one
        gets none, as it may be a copy the user made."""
        made = self._made(plan, finished, finished.edits)
        if not self.final(plan, finished).is_file():
            entry = self.written.own(path)
            return entry is not None and entry.made == made and not entry.again
        # Taken before the file is read, so a change made meanwhile no longer matches it.
        enters = self.written.get(path) is None and numbered_of(path, plan.video) is None
        before = _stamp_of(path) if enters else None
        if finished.edits:
            layered = self.laid(plan, finished, finished.edits)
            same = layered is not None and reads_as_cues(path, layered.cues, finished.language)
        else:
            same = reads_as_original(self.final(plan, finished), path, finished.language)
        if same and before is not None:
            self.written.add(path, before, made)
        # A result that is its own original gives nothing to write, so the app's earlier file stays as it is.
        return same or (self._own(plan, finished, path) and self._is_original(plan, finished))

    def own_earlier(self, plan: SubtitlePlan, finished: FinishedSubtitle, path: Path) -> bool:
        """Whether the file at `path` is the app's own, so the subtitle as now laid may take its place: still as the
        app wrote it from this subtitle, by any steps, or reading as one of the kept results of these steps, with
        earlier edits or none. A numbered file is known by its entry alone: one without may be a copy the user made."""
        if self._own(plan, finished, path):
            return True
        if numbered_of(path, plan.video) is not None:
            return False
        final = self.final(plan, finished)
        earlier = [final, *final.parent.glob(f"{final.stem}.*{final.suffix}")] if final.parent.is_dir() else []
        return any(p.is_file() and reads_as_original(p, path, finished.language) for p in earlier)

    def marked_again(self, plan: SubtitlePlan, finished: FinishedSubtitle, path: Path) -> bool:
        """Whether the file at `path` is still as the app wrote it from this subtitle, and marked to be written
        again."""
        entry = self.written.get(path)
        # The mark first: a file with none is never read here.
        return entry is not None and entry.again and self._own(plan, finished, path)

    def enter(self, plan: SubtitlePlan, finished: FinishedSubtitle, edits: Sequence[Edit], path: Path) -> None:
        """Record that the file at `path` holds the finished subtitle with `edits` laid over it, as just written."""
        if (found := _stamp_of(path)) is not None:
            self.written.add(path, found, self._made(plan, finished, edits))

    def enter_found(self, plan: SubtitlePlan, finished: FinishedSubtitle, path: Path) -> None:
        """Record that the file at `path` was found to hold the finished subtitle already, though not written now. One
        the app wrote from another subtitle keeps its entry, so this subtitle never takes its place, and a numbered one
        is left as it is, with an entry or none: it may be a copy the user made."""
        if numbered_of(path, plan.video) is not None:
            return
        if self.written.own(path) is None or self._own(plan, finished, path):
            self.enter(plan, finished, finished.edits, path)

    def redoes(self, plan: SubtitlePlan, finished: FinishedSubtitle, path: Path) -> bool:
        """Whether the file at `path` can be made and written again: still as the app wrote it from this subtitle, or,
        with no entry in the record, reading as one of its kept results. Never a paired file worked on in place, nor a
        numbered file with no entry: both are the user's."""
        if finished.paired is not None and finished.paired.path == path:
            return False
        if self.written.get(path) is not None:
            return self._own(plan, finished, path)
        return self._kept_as(plan, finished, path) is not None

    def mark_again(self, plan: SubtitlePlan, finished: FinishedSubtitle, path: Path) -> bool:
        """Mark the file at `path` to be made and written again, entering it first where it was written before the
        record existed; False, and no mark, where it is not the app's any more."""
        if self.written.get(path) is None:
            before = _stamp_of(path)  # taken before the file is read, so a change made meanwhile no longer matches it
            made = self._kept_as(plan, finished, path)
            if before is None or made is None:
                return False
            self.written.add(path, before, made.relative_to(self.root).as_posix())
        if not self.redoes(plan, finished, path):
            return False
        self.written.mark_again([path])
        return True

    def _kept_as(self, plan: SubtitlePlan, finished: FinishedSubtitle, path: Path) -> Path | None:
        """The kept result of this subtitle, by any steps, that the file at `path` reads as; None too for a numbered
        file, and for one that reads as the paired file itself, which the app never writes beside it."""
        if not path.is_file() or numbered_of(path, plan.video) is not None:
            return None
        if finished.paired is not None and reads_as_original(finished.paired.path, path, finished.language):
            return None
        kept = entries(self.root / _digest(_made_of(plan.video, finished)))
        results = (result for result in kept if result.suffix == f".{finished.format}")
        return next((result for result in results if reads_as_original(result, path, finished.language)), None)

    def _is_original(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> bool:
        """Whether the subtitle as laid reads as the paired file it was made of."""
        if finished.paired is None:
            return False
        layered = self.laid(plan, finished, finished.edits)
        return layered is not None and reads_as_cues(finished.paired.path, layered.cues, finished.language)

    def _made(self, plan: SubtitlePlan, finished: FinishedSubtitle, edits: Sequence[Edit]) -> str:
        return self.edited(plan, finished, edits).relative_to(self.root).as_posix()

    def _own(self, plan: SubtitlePlan, finished: FinishedSubtitle, path: Path) -> bool:
        """Whether the file is as the app wrote it and was made of what `finished` is made of. A user's subtitle
        cleaned in place is made of itself, so no other subtitle ever takes its place."""
        entry = self.written.own(path)
        return entry is not None and entry.made.partition("/")[0] == _digest(_made_of(plan.video, finished))

    def sync_report(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> SyncReport | None:
        """What the finished subtitle's sync step found, with the checks as its shift step made them again; None before
        it has run, or for one with no sync."""
        settings = next((dict(step.settings) for step in finished.steps if step.kind is StepKind.SYNC), {})
        found = (read_report(output, settings) for output in self._synced(plan, finished))
        return next((report for report in found if report is not None), None)

    def _synced(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> list[Path]:
        """Where the finished subtitle's sync is kept: as shifted first, where it has a shift step."""
        kinds = (StepKind.SHIFT, StepKind.SYNC)
        at = [index for index, step in enumerate(finished.steps) if step.kind in kinds]
        return [self.output(plan, finished, index) for index in reversed(at)]

    def sync_anchors(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> Anchors | None:
        """The meaning anchors the finished subtitle's sync step made, once it has; None where it made none."""
        for index, step in enumerate(finished.steps):
            if step.kind is StepKind.SYNC:
                return read_anchors(anchors_path(self.output(plan, finished, index)))
        return None

    def synced(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> Path | None:
        """The result of the finished subtitle's sync step, with its shifts once they are laid; None before it has run,
        or for one with no sync."""
        return next((output for output in self._synced(plan, finished) if output.is_file()), None)

    def accept_sync(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> bool:
        """Take the finished subtitle's sync as it is, kept with its result; False where it has not run."""
        return (output := self.synced(plan, finished)) is not None and accept(output)

    def worked_against(self, plan: SubtitlePlan, rules: str = "") -> Path | None:
        """Where the reference is kept as the steps work against it: read, cleaned, synced and its starts moved, as far
        as the plan asks; None for the audio. `rules` as `reference` takes them."""
        reference = plan.reference
        if reference is None or (reference.track is None and reference.paired is None):
            return None
        if reads_speech(reference):
            return self.starts(plan)
        if reference.sync is not None:
            return self.synced_reference(plan)
        return self.cleaned(plan) if reference.clean is not None else self.reference(plan, rules)

    def checked_on(self, plan: SubtitlePlan) -> Path | None:
        """Where the speech map the plan's syncs are checked on is kept: the voice map where it is read, else the
        energy map; None where they are not checked."""
        reference = plan.reference
        return self.speech(plan, voice=reference.voice) if reference is not None and checks_speech(reference) else None

    def translate_report(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> TranslateReport | None:
        """What the finished subtitle's translation did, or has done so far while it runs; None before it ran, or for
        one with no translation."""
        for index, step in enumerate(finished.steps):
            if step.kind is StepKind.TRANSLATE:
                return read_translation(self.output(plan, finished, index))
        return None

    def again_report(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> TranslateReport | None:
        """What the last round of lines sent back to be translated again did, or has done so far while it runs; None
        before it ran, or for a subtitle never sent back. The rounds before it are kept results."""
        for index in reversed(range(len(finished.steps))):
            if finished.steps[index].kind is StepKind.AGAIN:
                return read_translation(self.output(plan, finished, index))
        return None

    def resplit_report(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> ResplitReport | None:
        """What the finished subtitle's re-split with AI did, or has done so far while it runs; None before it ran, or
        for one re-split by timing or not at all."""
        for index, step in enumerate(finished.steps):
            if step.kind is StepKind.RESPLIT and step.uses_ai:
                return read_resplit(self.output(plan, finished, index))
        return None

    def quality_report(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> QualityReport | None:
        """The checks of the finished subtitle's result, once it is finished; None before, or for one with no steps."""
        if not finished.steps:
            return None
        limits = plan.timing.limits
        found = read_quality(self.edited(plan, finished, finished.edits), limits)
        if found is None and (finished.edits or self.final(plan, finished).is_file()):
            # Edited since the last Apply, or kept with other limits: counted on the subtitle as it will be written.
            layered = self.laid(plan, finished, finished.edits)
            return check(layered.cues, limits) if layered is not None else None
        return found

    def timing_fixes(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> list[Fix]:
        """The ends the finished subtitle's timing step moved, once it ran; none before, or for one with no such
        step."""
        for index, step in enumerate(finished.steps):
            if step.kind is StepKind.TIMING:
                return read_fixes(self.output(plan, finished, index))
        return []

    def reference(self, plan: SubtitlePlan, rules: str = "") -> Path:
        """Where the file's reference is kept once read, as text. `rules` is the fingerprint of the rules the reading
        applies (the OCR fixes), so a changed rule reads it again."""
        return self.root / _digest((str(plan.video), _reference_key(plan), rules)) / "reference.srt"

    def synced_reference(self, plan: SubtitlePlan) -> Path:
        """Where a paired reference is kept synced to the audio: kept apart by its cleaning, the sync's engine and the
        settings that make its result, and the sync's revision."""
        reference = plan.reference
        sync = engine_step(reference.sync) if reference is not None and reference.sync is not None else None
        cleaned = repr(reference.clean) if reference is not None and reference.clean is not None else ""
        return self.reference(plan, f"{sync!r}{cleaned}{SYNC_REVISION}")

    def cleaned(self, plan: SubtitlePlan) -> Path:
        """Where the reference is kept cleaned with the place's sets: apart from its read, so a changed rule cleans it
        again without reading it again."""
        return self.root / _digest((str(plan.video), _reference_key(plan), *_cleaning(plan))) / "reference.srt"

    def starts(self, plan: SubtitlePlan) -> Path:
        """Where the reference is kept with its starts moved to the speech: apart from its read, so a changed setting
        moves them again without reading it again, and found from the plan alone, so the views read its report."""
        reference = plan.reference
        sync = engine_step(reference.sync) if reference is not None and reference.sync is not None else None
        made_of = (str(plan.video), _reference_key(plan), *_cleaning(plan), repr(sync))
        moved = (repr(reference.starts if reference else None), MOVE_REVISION)
        return self.root / _digest((*made_of, *moved)) / "reference.srt"

    def starts_report(self, plan: SubtitlePlan) -> StartsReport | None:
        """What the move of the reference's starts did, once it ran; None before, or where they are not moved."""
        if plan.reference is None or plan.reference.starts is None:
            return None
        return read_starts(self.starts(plan))

    def speech(self, plan: SubtitlePlan, voice: bool = False) -> Path:
        """Where the speech map of the audio track the reference's starts are moved against is kept, or with `voice`
        its voice map: made once per video and track, whatever reads it, and made again by another way of making it.
        The two are kept apart by their detector, so neither is ever read as the other."""
        starts = plan.reference.starts if plan.reference is not None else None
        audio = dict(starts.settings) if starts is not None else {}
        made_of: tuple[object, ...] = (str(plan.video), audio.get(AUDIO), audio.get(CHANNELS), SPEECH_REVISION)
        if voice:
            made_of += ("silero", VOICE_REVISION, SILERO_MODEL.sha256)
        return self.root / _digest(made_of) / "speech.map"

    def captions(self, plan: SubtitlePlan, speech: Path, model: str) -> Path:
        """Where the captions burned into the picture in the holes of the reference are kept: found by the reference as
        its starts were moved and the speech map they are found on (`speech`), apart from any sync, so they are read
        once per video; read again by another way of reading or another Tesseract `model`."""
        return self.root / _digest((str(self.starts(plan)), str(speech), CAPTIONS_REVISION, model)) / "captions.srt"

    def words(self, plan: SubtitlePlan, speech: Path | None, whole: bool = True) -> Path:
        """Where the words said in the video are kept: found by the reference as its starts were moved and the speech
        map its holes are found on (`speech`), apart from any sync, so they are heard once per video; heard again by
        another way of hearing or another model. The holes alone (not `whole`) are kept apart from the whole track, so
        a file that comes to be re-split has its whole track heard then."""
        made_of = (str(self.starts(plan)), str(speech), whole, WORDS_REVISION, SPEECH_MODEL.sha256)
        return self.root / _digest(made_of) / "words.json"

    def heard_report(self, plan: SubtitlePlan, finished: FinishedSubtitle) -> tuple[int, str] | None:
        """What the heard words did for the finished subtitle's re-split: the lines started on them, and why none could
        be; None where its re-split read no words, or before it ran."""
        for index, step in enumerate(finished.steps):
            if step.kind is StepKind.RESPLIT:
                return read_heard_report(self.output(plan, finished, index))
        return None

    def of_plan(self, plan: SubtitlePlan, rules: str = "", model: str = "") -> set[Path]:
        """The folders the plan's results are kept in, made or not: those of its finished subtitles, whatever their
        steps, and those of its reference and of what is read from the video for it. `rules` and `model` name a
        reference read by OCR and the captions, as `reference` and `captions` take them."""
        every = (*plan.finished, *plan.written_earlier, *plan.left_out, *plan.cannot)
        folders = {self.root / _digest(_made_of(plan.video, finished)) for finished in every}
        if plan.reference is None:
            return folders
        maps = (self.speech(plan), self.speech(plan, voice=True))
        paths = [self.reference(plan, rules), self.synced_reference(plan), self.cleaned(plan), self.starts(plan), *maps]
        paths += [self.captions(plan, found, model) for found in maps]
        paths += [self.words(plan, found, whole) for found in (*maps, None) for whole in (True, False)]
        return folders | {path.parent for path in paths}

    def records(self) -> Records:
        """What every kept result was made from, by its folder; none where the results folder is a link."""
        if is_link(self.root):
            return {}
        return {f: _recorded(f) for f in entries(self.root) if f.name != _DROPPED and not is_link(f) and f.is_dir()}

    def of_stamps(self, records: Records, stamps: Collection[FileStamp], folders: Collection[Path] = ()) -> set[Path]:
        """The folders of `records` whose results were made from the files with these stamps or from the results in
        `folders`, by any settings, and those made from these in turn, until nothing new is found; those of `folders`
        that exist are among them."""
        found = {folder for folder in folders if folder in records}
        known, new = set(stamps), set(found)
        while True:
            known |= {made for folder in new for output, _ in records[folder] if (made := _seen(output)) is not None}
            new = {
                folder
                for folder, held in records.items()
                if folder not in found and any(not known.isdisjoint(inputs) for _, inputs in held)
            }
            if not new:
                return found
            found |= new

    def drop(self, folders: Iterable[Path]) -> Cleared:
        """Delete result folders. Each is first moved out from under its name, so one that cannot be deleted whole
        never leaves half a result a later run would take up; one in use stays whole and is counted."""
        cleared = Cleared()
        if is_link(self.root):
            return cleared
        aside = self.root / _DROPPED
        if is_link(aside):  # nothing is moved out of the results folder
            delete(aside, cleared)
        left = [folder for folder in folders if folder.parent == self.root]
        for last in (False, True):  # a view can be reading one for a moment
            held = []
            for folder in left:
                target = aside / uuid4().hex
                try:
                    aside.mkdir(exist_ok=True)
                    folder.rename(target)
                except FileNotFoundError:
                    continue
                except OSError as error:
                    held.append(folder)
                    _log.warning("Could not drop %s: %s", folder, error)
                    continue
                delete(target, cleared)
            left = held
            if not left:
                break
            if not last:
                time.sleep(_RETRY_SECONDS)
        cleared.in_use += len(left)
        with contextlib.suppress(OSError):
            aside.rmdir()  # stays where a file in it is still in use
        return cleared

    def complete(self, plan: SubtitlePlan, rules: str = "") -> bool:
        """Whether the result of every step of the plan is still there, so running it again makes no line anew. What a
        run can end without (the maps, the captions and the words) is not asked for."""
        made = [self.output(plan, finished, n) for finished in plan.finished for n in range(len(finished.steps))]
        reference = plan.reference
        if reference is not None and reference.track is not None:
            made.append(self.reference(plan, rules))
            made += [self.cleaned(plan)] if reference.clean is not None else []
            made += [self.synced_reference(plan)] if reference.sync is not None else []
            made += [self.starts(plan)] if reads_speech(reference) else []
        return all(path.is_file() for path in made)

    def kept(self, output: Path, inputs: Sequence[Path]) -> bool:
        """Whether `output` is there and was made from `inputs` as they are now."""
        try:
            held = json.loads((output.parent / (output.name + _RECORD)).read_text(encoding="utf-8"))
            current = _stamps(inputs)
        except (OSError, ValueError):
            return False
        if not output.is_file() or held != current:
            return False
        os.utime(output.parent)  # in use, so not pruned
        return True

    def keep(self, output: Path, inputs: Sequence[Path]) -> None:
        """Record what `output`, just written, was made from. Written last, so a result cut short is never reused."""
        write_json_atomic(output.parent / (output.name + _RECORD), _stamps(inputs))

    def prune(self, now: float | None = None, needed: Collection[Path] = ()) -> None:
        """Remove the folders no run has written or reused for the keep time (0: none), but for those `needed`, and the
        entries of the written subtitles gone or changed since."""
        self.written.prune()
        days = load_settings().value.keep_days
        if days == 0:
            return
        limit = (time.time() if now is None else now) - days * 86400
        try:
            folders = [entry for entry in self.root.iterdir() if entry.is_dir() and entry not in needed]
        except OSError:
            return
        for folder in folders:
            try:
                if folder.stat().st_mtime < limit:
                    shutil.rmtree(folder)
            except OSError:
                continue  # in use or gone; tried again next time


def subtitle_key(video: Path, finished: FinishedSubtitle) -> str:
    """The name of a finished subtitle that holds through every rerun: what it is made of, not how. The edit layer
    keeps the user's work under it."""
    return json.dumps(_made_of(video, finished), ensure_ascii=False)


def _made_of(video: Path, finished: FinishedSubtitle) -> tuple[object, ...]:
    return (
        str(video),
        finished.source.value,
        finished.language.ietf if finished.language else "",
        str(finished.paired.path) if finished.paired else "",
        finished.track.id if finished.track else None,
    )


def _revisions(plan: SubtitlePlan, steps: Sequence[Step]) -> tuple[object, ...]:
    """The revisions of the code that made each of `steps` and of what fed them: the speech maps, the move of the
    reference's starts and the captions a sync reads, the voice map a re-split reads, and the words both read. A later
    step is made from the earlier ones' results, so a raised revision makes another result of its step and of every step
    after it, which the plan then finds missing and plans again, while the steps before it stay reused."""
    reference = plan.reference
    voice = (VOICE_REVISION, SILERO_MODEL.sha256) if reference is not None and reference.voice else ()
    speech = (SPEECH_REVISION, MOVE_REVISION, *voice) if reads_speech(reference) else ()
    captions = (CAPTIONS_REVISION,) if reads_captions(reference) else ()
    words = (WORDS_REVISION, SPEECH_MODEL.sha256) if reference is not None and reference.words else ()
    revisions: list[object] = []
    for step in steps:
        if step.kind is StepKind.SYNC:
            revisions += (SYNC_REVISION, *speech, *captions, *words)
        elif step.kind is StepKind.RESPLIT:
            revisions += (RESPLIT_REVISION, *(voice if speech else ()), *(words if reads_words(step) else ()))
        elif step.kind is StepKind.TIMING:
            revisions.append(TIMING_REVISION)
    return tuple(revisions)


def _reference_key(plan: SubtitlePlan) -> object:
    """What the reference is: a paired file by its path, since its place among the paired files can shift; a track by
    its number in the video; None for the audio."""
    reference = plan.reference
    if reference is None or reference.track is None:
        return None
    return str(reference.paired.path) if reference.paired is not None else reference.track.id


def _cleaning(plan: SubtitlePlan) -> tuple[str, ...]:
    """How the reference is cleaned before the work against it: the sets and their rules' fingerprint. Nothing for a
    reference no set cleans, so the results made before it could be cleaned stay reused."""
    clean = plan.reference.clean if plan.reference is not None else None
    return (repr(clean),) if clean is not None else ()


def _stamp_of(path: Path) -> FileStamp | None:
    try:
        return stamp(path)
    except OSError:
        _log.warning("The subtitle %s cannot be read, so it is not recorded as written", path)
        return None


def _seen(path: Path) -> FileStamp | None:
    try:
        return stamp(path)
    except OSError:
        return None


def _recorded(folder: Path) -> list[tuple[Path, set[FileStamp]]]:
    """The results in `folder` that have a record beside them, each with the stamps of what it was made from."""
    found = []
    for record in folder.glob(f"*{_RECORD}"):
        output = record.with_name(record.name.removesuffix(_RECORD))
        try:
            if output.is_file():
                held = json.loads(record.read_text(encoding="utf-8"))
                found.append((output, {FileStamp(**inputs) for inputs in held}))
        except (OSError, ValueError, TypeError):
            continue  # no record, or a damaged one: it names nothing
    return found


def _stamps(inputs: Sequence[Path]) -> list[dict[str, object]]:
    return [asdict(stamp(path)) for path in inputs]


def _digest(value: object) -> str:
    return hashlib.blake2b(repr(value).encode("utf-8"), digest_size=10).hexdigest()
