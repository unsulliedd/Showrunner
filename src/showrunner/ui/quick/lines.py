"""The Lines panel beside the Subtitles place: the selected file's subtitle, one line per cue, with what the chosen
cleanup does to it marked live: a dropped line struck, a changed one shown with its new text, each with the rule that
did it. It reads a paired file as it is now; a text track inside the video is taken out in the background the first
time it is shown, and kept for as long as the video is as it was."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject, Signal, Slot

from showrunner.app.dependencies.service import programs_from
from showrunner.app.jobs.hashing import stamp
from showrunner.app.jobs.results import subtitle_key
from showrunner.app.library.loader import BackgroundJob
from showrunner.app.review.actions import LineActions
from showrunner.app.rules import RULES, RuleStore
from showrunner.app.rules.effect import Effect, cues_effect, file_effect
from showrunner.core.cue import Cue, read_cues
from showrunner.core.language import Language
from showrunner.core.media import MediaItem
from showrunner.core.naming.names import codec_display
from showrunner.core.track import ObjectAudio, Track
from showrunner.stages.scan.names import parse_subtitle_name
from showrunner.stages.subtitles import FinishedSubtitle, StepKind, SubtitlePlan
from showrunner.stages.subtitles.beside import is_result
from showrunner.stages.subtitles.edits import Decline
from showrunner.stages.subtitles.read import track_cues
from showrunner.tools.cleanit import CueResult, RuleBook
from showrunner.ui.i18n.catalog import tr, tr_plural
from showrunner.ui.quick.jobs import quality_text
from showrunner.ui.quick.preview import ai_model, missing_phases, subtitle_work, track_text
from showrunner.ui.quick.subtitles import STAGE, set_label, unavailable
from showrunner.ui.quick.tracks import code
from showrunner.ui.quick.workspace import Workspace

if TYPE_CHECKING:
    from showrunner.ui.quick.review import FinishedLines

# The lines drawn at most: a feature film has about two thousand, and a longer list is no longer read line by line.
_SHOWN = 3000


def clock(seconds: float) -> str:
    """`1:02:03.4`: the time a line starts, to a tenth of a second."""
    tenths = round(seconds * 10)
    hours, rest = divmod(tenths, 36000)
    minutes, rest = divmod(rest, 600)
    return f"{hours}:{minutes:02d}:{rest // 10:02d}.{rest % 10}"


def rule_label(name: str) -> str:
    """A rule's name without the set and language cleanit's own names carry in brackets."""
    return name.split("[", 1)[0]


@dataclass(frozen=True, slots=True)
class Shown:
    """One subtitle of a file the panel can show: a paired file, or a text track inside the video."""

    label: str
    name: str
    language: Language | None
    path: Path | None = None  # a paired file
    track: Track | None = None  # a track of the video

    def is_finished(self, finished: FinishedSubtitle) -> bool:
        """Whether the plan's finished subtitle is made of this one."""
        if self.path is not None:
            return finished.paired is not None and finished.paired.path == self.path
        return finished.track is not None and finished.track == self.track


def shown_in(item: MediaItem, results: Sequence[str] = ()) -> list[Shown]:
    """The subtitles of the file: its paired files, then its text tracks. A paired file named with one of `results`
    (the place's new-file and AI texts) is the app's own result of an earlier run, never an input, so it is left out;
    its subtitle shows as the finished one of the source it was made of."""
    found = [
        Shown(code(s.language), s.path.name, s.language, path=s.path)
        for s in item.subtitles
        if not any(is_result(s.path.name, text) for text in results)
    ]
    found += [
        Shown(f"{code(t.language)} {codec_display(t.codec, ObjectAudio.NONE)}", track_text(t), t.language, track=t)
        for t in item.file.subtitle_tracks
        if t.subtitle is not None and t.subtitle.text_based
    ]
    return found


class LinesPanel(QObject):
    lines_changed = Signal()
    track_read = Signal()  # a text track of a video was taken out, so it can be shown and tested

    def __init__(
        self,
        workspace: Workspace,
        rules: RuleStore = RULES,
        parent: QObject | None = None,
        finished: FinishedLines | None = None,
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace
        self._rules = rules
        # Once the shown subtitle is made, the panel shows its finished lines with the Review screen's actions.
        self.finished = finished
        if finished is not None:
            finished.changed.connect(self._changed)
        self._index = 0  # which of the file's subtitles
        self._path = ""
        self._built: dict[str, Any] | None = None
        # The last file read with the rules that cleaned it: a long rule set takes seconds on a long subtitle, and the
        # panel is built again at every change the window makes.
        self._read: tuple[tuple[Any, ...], Effect | None] | None = None
        # The lines of the text tracks taken out so far, by video and track; None for one that could not be read.
        self._tracks: dict[tuple[Any, ...], list[Cue] | None] = {}
        self._reading: set[tuple[Any, ...]] = set()
        for signal in (workspace.rebuilt, workspace.plans_changed, workspace.batch_changed, workspace.place_shown):
            signal.connect(self._follow)

    @property
    def view(self) -> dict[str, Any]:
        if self._built is None:
            self._built = self._build()
        return self._built

    def _follow(self) -> None:
        # Nothing is read while the place is hidden: the panel is built when read.
        if self._workspace.place != "subtitles":
            self._built = None
            return
        built = self._build()
        if built != self._built:
            self._built = built
            self.lines_changed.emit()

    def _changed(self) -> None:
        self._built = None
        self._follow()

    @Slot(str, str, bool)
    def decline(self, rule: str, text: str, declined: bool) -> None:
        """Decline a cleanup change of the shown subtitle, or accept it again: the same edit layer the Review screen
        writes, so the file's clean step keeps the line at the next Apply."""
        found = self._current()
        made = self._finished(*found) if found is not None else None
        if made is None or self._workspace.locked:
            return
        key = subtitle_key(made[0].video, made[1])
        if LineActions(self._workspace.batches.edits).decline(key, Decline(rule, text), declined):
            self._workspace.save_soon()
            self._workspace.replan()
            self._built = None
            self._follow()

    def _finished(self, item: MediaItem, shown: Shown) -> tuple[SubtitlePlan, FinishedSubtitle] | None:
        """The file's subtitle plan and the finished subtitle made of the shown one, if the plan makes one."""
        file = next((f for f in self._workspace.current_files() if f.item.file.path == item.file.path), None)
        work = subtitle_work(file)
        every = (*work.finished, *work.written_earlier) if work is not None else ()
        found = next((f for f in every if shown.is_finished(f)), None)
        return (work, found) if work is not None and found is not None else None

    @Slot(int)
    def pick(self, index: int) -> None:
        self._current()  # settles which file the index is of
        self._index = index
        self._follow()

    def subtitles(self) -> list[tuple[str, str]]:
        """Every subtitle of the batch's files as (key, name), for the rule editor to test with: a paired file by its
        file name, a track by its video, number and what it is, since two tracks may be alike in every other way."""
        return [
            (
                f"{item.file.path}\n{n}",
                shown.name
                if shown.track is None
                else tr("lines.track", video=item.file.path.stem, number=shown.track.id, name=shown.name),
            )
            for item in self._workspace.items
            for n, shown in enumerate(shown_in(item))
        ]

    def loaded(self, key: str = "") -> tuple[list[Cue], Language | None, str] | None:
        """The cues of the subtitle `key` names (one of `subtitles`), or of the one now shown when it is empty or gone,
        as it is, with its language and name: what the rule editor tests against. A track of the video is asked for
        here, so the editor can use it once it is read."""
        found = self._keyed(key) or self._current()
        if found is None:
            return None
        item, shown = found
        cues = self._cues(item, shown)
        return (cues, shown.language, shown.name) if cues is not None else None

    def _cues(self, item: MediaItem, shown: Shown) -> list[Cue] | None:
        """The lines of a subtitle, or None when they are not here (yet): a paired file is read now, a track of the
        video in the background."""
        if shown.path is not None:
            try:
                return read_cues(shown.path, shown.language)
            except (OSError, ValueError):
                return None
        assert shown.track is not None
        try:
            key = (item.file.path, stamp(item.file.path), shown.track.id)
        except OSError:
            return None
        if key not in self._tracks and key not in self._reading:
            self._read_track(key, item.file.path, shown)
        return self._tracks.get(key)

    def _read_track(self, key: tuple[Any, ...], video: Path, shown: Shown) -> None:
        extractor = programs_from(self._workspace.statuses or {}).mkvextract
        assert shown.track is not None
        if extractor is None:
            self._tracks[key] = None
            return
        track, language = shown.track, shown.language
        self._reading.add(key)
        job = BackgroundJob(lambda: track_cues(extractor, video, track, language))
        job.finished.connect(lambda cues: self._on_track(key, cues))
        job.failed.connect(lambda _error: self._on_track(key, None))
        job.start()

    def _on_track(self, key: tuple[Any, ...], cues: object) -> None:
        self._reading.discard(key)
        self._tracks[key] = cues if isinstance(cues, list) else None
        self._built = None
        self._follow()
        self.track_read.emit()

    def _results(self, item: MediaItem) -> tuple[str, ...]:
        """The texts the file's place names its results with, which the panel's picker leaves out."""
        if self._workspace.key is None:
            return ()
        options = self._workspace.batches.file_profiles([item], self._workspace.key)[item.file.path].for_stage(STAGE)
        return (options.new_file_text, options.ai_file_text)

    def _keyed(self, key: str) -> tuple[MediaItem, Shown] | None:
        path, _, index = key.rpartition("\n")
        item = next((i for i in self._workspace.items if str(i.file.path) == path), None) if path else None
        found = shown_in(item) if item is not None else []
        return (item, found[int(index)]) if item is not None and index.isdigit() and int(index) < len(found) else None

    def _current(self) -> tuple[MediaItem, Shown] | None:
        item = self._workspace.focus or (self._workspace.items[0] if self._workspace.items else None)
        if item is None:
            return None
        found = shown_in(item, self._results(item))
        if not found:
            return None
        if str(item.file.path) != self._path:
            self._path, self._index = str(item.file.path), 0
        return item, found[min(self._index, len(found) - 1)]

    def _sets(self, item: MediaItem, shown: Shown) -> tuple[tuple[str, ...], str]:
        """The rule sets the plan cleans this subtitle with, and why it cleans it with none: a paired file is not
        added, or other work it needs cannot run in this version."""
        file = next((f for f in self._workspace.current_files() if f.item.file.path == item.file.path), None)
        stage = file.plan_for(STAGE) if file is not None else None
        if stage is None or not isinstance(stage.plan, SubtitlePlan):
            return (), tr("lines.not_cleaned")
        for finished in stage.plan.finished:
            if shown.is_finished(finished):
                return next((s.sets for s in finished.steps if s.kind is StepKind.CLEAN), ()), tr("lines.not_cleaned")
        if any(s.path == shown.path for s in stage.plan.not_added):
            return (), tr("lines.not_added")
        for finished in stage.plan.left_out:
            if shown.is_finished(finished):
                return (), tr("lines.left_out", reason=unavailable(missing_phases(finished)[0], ai_model(finished)))
        return (), tr("lines.not_cleaned")

    def _build(self) -> dict[str, Any]:
        # What the last run's checks found in the file's finished subtitles, also for a video with no subtitle to
        # show (one read by OCR); the cues below are the subtitle before its work, so the findings are not marked on
        # them.
        focus = self._workspace.focus or (self._workspace.items[0] if self._workspace.items else None)
        file = next((f for f in self._workspace.current_files() if focus and f.item.file.path == focus.file.path), None)
        work = subtitle_work(file)
        looks = set(quality_text(work, looks=True)) if work is not None else set()
        quality = [{"text": t, "look": t in looks} for t in quality_text(work)] if work is not None else []
        found = self._current()
        if found is None:
            return {"empty": tr("lines.none"), "languages": [], "rows": [], "quality": quality}
        item, shown = found
        every = shown_in(item, self._results(item))
        languages = [
            {"label": label, "name": s.name, "current": s == shown}
            for s, label in zip(every, _labels(every), strict=True)
        ]
        made = self._finished(item, shown)
        rows = self.finished.show(item, *made) if self.finished is not None and made is not None else None
        if rows is not None:
            return {
                "finished": True,
                "path": str(item.file.path),
                "file": shown.name,
                "languages": languages,
                "index": every.index(shown),
                "summary": "",
                "rows": rows[:_SHOWN],
                "more": max(0, len(rows) - _SHOWN),
                "quality": quality,
            }
        names, why = self._sets(item, shown)
        book = self._rules.ready() or RuleBook()  # cleaned by no rule until the book is read
        effect = self._effect(item, shown, names, book)
        if effect is None:
            return {"empty": self._missing(item, shown), "languages": languages, "rows": [], "quality": quality}
        key = subtitle_key(made[0].video, made[1]) if made is not None else ""
        held = self._workspace.batches.edits.of(key).declines if made is not None else frozenset()
        return {
            "path": str(item.file.path),
            "can_decline": made is not None and bool(names),
            "empty": "",
            "file": shown.name,
            "languages": languages,
            "index": every.index(shown),
            "sets": tr("common.list_separator").join(set_label(n) for n in names),
            "summary": self._summary(effect) if names else why,
            "rows": [_row(result, held) for result in effect.results[:_SHOWN]],
            "more": max(0, len(effect.results) - _SHOWN),
            "quality": quality,
        }

    def _missing(self, item: MediaItem, shown: Shown) -> str:
        """Why a subtitle shows no lines: its track is being read out of the video, cannot be, or its file is no
        subtitle."""
        if shown.track is None:
            return tr("lines.unreadable", file=shown.name)
        try:
            reading = (item.file.path, stamp(item.file.path), shown.track.id) in self._reading
        except OSError:
            reading = False
        return tr("lines.reading", track=shown.name) if reading else tr("lines.track_unreadable", track=shown.name)

    def _effect(self, item: MediaItem, shown: Shown, names: tuple[str, ...], book: RuleBook) -> Effect | None:
        source = shown.path if shown.path is not None else item.file.path
        try:
            key = (source, stamp(source), shown.track.id if shown.track else None, names)
            key += tuple(s.fingerprint for s in book.known(names))
        except OSError:
            return None
        if self._read is not None and self._read[0] == key:
            return self._read[1]
        if shown.path is not None:
            found = file_effect(shown.path, shown.language, names, book)
        else:
            cues = self._cues(item, shown)
            if cues is None:
                return None
            found = cues_effect(cues, shown.language, names, book)
        self._read = (key, found)
        return found

    @staticmethod
    def _summary(effect: Effect) -> str:
        return tr(
            "cleanup.count_short",
            dropped=tr_plural("cleanup.lines", effect.dropped),
            changed=tr_plural("cleanup.lines", effect.changed),
        )


def _labels(every: Sequence[Shown]) -> list[str]:
    """Each subtitle's pill: its language and kind, and where several share that, what sets its file's name apart
    from theirs (`TUR · _cleaned (2)`), the plain one keeping the label alone."""
    out = []
    for shown in every:
        alike = [s for s in every if s.label == shown.label and s.path is not None]
        if shown.path is None or len(alike) < 2:
            out.append(shown.label)
            continue
        stems = [parse_subtitle_name(s.path.name).base for s in alike]
        common = os.path.commonprefix(stems)  # noqa: RUF071 (names, not paths: the characters they share)
        rest = parse_subtitle_name(shown.path.name).base[len(common) :].strip()
        out.append(tr("lines.file_label", label=shown.label, rest=rest) if rest else shown.label)
    return out


def _row(result: CueResult, declines: frozenset[Decline] = frozenset()) -> dict[str, Any]:
    state = "looped" if result.looped else "dropped" if result.dropped else "changed" if result.changed else "kept"
    return {
        "rule_key": result.rules[0] if result.rules else "",
        "before": result.cue.text,
        "declined": any(Decline(rule, result.cue.text) in declines for rule in result.rules),
        "time": clock(result.cue.start),
        "text": result.cue.text.replace("\n", " ⏎ "),
        "after": (result.text or "").replace("\n", " ⏎ ") if state == "changed" else "",
        "state": state,
        "rule": ", ".join(dict.fromkeys(rule_label(r) for r in result.rules)),
    }
