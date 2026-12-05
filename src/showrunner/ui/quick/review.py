"""The Review screen: the finished subtitles of the open place, one file's lines at a time, with the user's edits laid
over the steps' result, the cleanup changes to accept or decline, and the line actions.

Every action goes through one `LineActions` on the workspace's edit layer, which the Lines panel shares, so an edit
made in one view shows in the others and Ctrl+Z undoes the last change to the file wherever it was made. An edit is a
planned change until Apply: each action plans the place again, so Preview and the top bar count it.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from showrunner.app.jobs.preview import FilePreview
from showrunner.app.jobs.results import ResultStore, subtitle_key
from showrunner.app.review.actions import LineActions, needing_look, next_needing_look, save, save_new_file
from showrunner.app.rules import RULES, RuleStore
from showrunner.app.rules.effect import cues_effect
from showrunner.app.storage.paths import results_dir
from showrunner.core.cue import Cue, read_cues
from showrunner.core.media import Episode, MediaItem, Movie
from showrunner.stages.subtitles import FinishedSubtitle, StepKind, SubtitlePlan
from showrunner.stages.subtitles.beside import Recycle, numbered_of
from showrunner.stages.subtitles.edits import Decline, Edit, Layered
from showrunner.stages.subtitles.plan import declines_of
from showrunner.stages.subtitles.quality import FASTEST, SHORTEST, check
from showrunner.stages.subtitles.timing import Fix, Timing
from showrunner.tools.recycle import recycle as shell_recycle
from showrunner.ui.i18n.catalog import tr, tr_plural
from showrunner.ui.library.model import episode_name, movie_name
from showrunner.ui.quick.lines import rule_label
from showrunner.ui.quick.preview import subtitle_work, sync_found
from showrunner.ui.quick.tracks import code
from showrunner.ui.quick.workspace import Workspace

FILTERS = ("all", "look", "steps", "edited")
_SHOWN = 3000  # lines drawn at most, as the Lines panel


@dataclass(frozen=True, slots=True)
class _Subtitle:
    """One finished subtitle of a file, with what the screen needs to show and act on it."""

    item: MediaItem
    plan: SubtitlePlan
    finished: FinishedSubtitle
    key: str


class LineSlots(QObject):
    """The line actions as Qt slots, on the finished subtitle a view shows (`_target`): the Review screen's file, or
    the Lines panel's. Both write the workspace's one edit layer, so a change made in one shows in the other and Ctrl+Z
    undoes it from either."""

    def __init__(
        self, workspace: Workspace, results: Callable[[], ResultStore] | None = None, parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._workspace = workspace
        self._results = results or (lambda: ResultStore(results_dir()))
        self._read: dict[Path, tuple[float, list[Cue]]] = {}  # kept results by path, with their time on disk

    @property
    def actions(self) -> LineActions:
        return LineActions(self._workspace.batches.edits, self._timing())

    def _timing(self) -> Timing:
        """The timing values of the place the shown subtitle's file belongs to."""
        shown = self._target()
        return shown.plan.timing if shown is not None else Timing()

    def store(self) -> ResultStore:
        return self._results()

    def refresh(self) -> None:
        raise NotImplementedError

    def _target(self) -> _Subtitle | None:
        raise NotImplementedError

    # Line actions, on the file that shows

    @Slot(int, str)
    def edit(self, index: int, text: str) -> None:
        self._act(lambda s, base: self.actions.edit(s.key, base, index, text))

    @Slot(int)
    def remove_line(self, index: int) -> None:
        self._act(lambda s, base: self.actions.delete(s.key, base, index))

    @Slot(int, bool)
    def move_end(self, index: int, later: bool) -> None:
        self._act(lambda s, base: self.actions.end(s.key, base, index, later))

    @Slot(int, bool)
    def move_start(self, index: int, later: bool) -> None:
        self._act(lambda s, base: self.actions.start(s.key, base, index, later))

    @Slot(int)
    def merge(self, index: int) -> None:
        self._act(lambda s, base: self.actions.merge(s.key, base, index))

    @Slot(int, int)
    def split(self, index: int, at: int) -> None:
        self._act(lambda s, base: self.actions.split(s.key, base, index, at))

    @Slot(int, int)
    def words_to_next(self, index: int, at: int) -> None:
        self._act(lambda s, base: self.actions.words_to_next(s.key, base, index, at))

    @Slot(int, int)
    def words_to_previous(self, index: int, at: int) -> None:
        self._act(lambda s, base: self.actions.words_to_previous(s.key, base, index, at))

    @Slot(int)
    def revert_line(self, index: int) -> None:
        self._act(lambda s, base: self.actions.revert_line(s.key, base, index))

    @Slot()
    def revert_file(self) -> None:
        self._act(lambda s, base: self.actions.revert_file(s.key))

    @Slot(str, str, bool)
    def decline(self, rule: str, text: str, declined: bool) -> None:
        self._act(lambda s, base: self.actions.decline(s.key, Decline(rule, text), declined))

    @Slot(int)
    def stretch(self, index: int) -> None:
        """Stretch to reading time: the line's end toward the place's fastest reading speed."""
        self._act(lambda s, base: self.actions.stretch(s.key, base, index))

    @Slot(int, bool)
    def decline_timing(self, index: int, declined: bool) -> None:
        """Decline a timing fix, so the line keeps the end the steps gave it, or accept it again."""

        def act(subtitle: _Subtitle, base: list[Cue]) -> bool:
            laid = self.actions.laid(subtitle.key, base).lines
            if not 0 <= index < len(laid):
                return False
            if not declined:
                return self.actions.revert_line(subtitle.key, base, index)
            found = _fix_at(laid[index].cue, self.store().timing_fixes(subtitle.plan, subtitle.finished))
            return found is not None and self.actions.keep_end(subtitle.key, base, index, found.before)

        self._act(act)

    @Slot()
    def undo(self) -> None:
        self._act(lambda s, base: self.actions.undo(s.key))

    @Slot()
    def redo(self) -> None:
        self._act(lambda s, base: self.actions.redo(s.key))

    @Slot(int, bool, result=int)
    def next_look(self, index: int, forward: bool) -> int:
        """F8 and Shift+F8: the row of the next or previous line that needs a look; -1 for none."""
        subtitle = self._target()
        base = self._base(subtitle) if subtitle is not None else None
        if subtitle is None or base is None:
            return -1
        limits = subtitle.plan.timing.limits
        found = next_needing_look(self.actions.laid(subtitle.key, base).cues, index, forward, limits)
        return -1 if found is None else found

    def _act(self, action: Callable[[_Subtitle, list[Cue]], bool]) -> None:
        subtitle = self._target()
        base = self._base(subtitle) if subtitle is not None else None
        if subtitle is None or base is None:
            return
        self._after(action(subtitle, base))

    def _after(self, changed: bool) -> None:
        if changed:
            self._workspace.save_soon()
            self._workspace.replan()
            self.refresh()

    def _edits(self, subtitle: _Subtitle) -> tuple:
        return self._workspace.batches.edits.of(subtitle.key).edits

    def _base(self, subtitle: _Subtitle) -> list[Cue] | None:
        """The steps' last result of the subtitle, read again only once it changed on disk."""
        path = self._results().final(subtitle.plan, subtitle.finished)
        try:
            mtime = path.stat().st_mtime
            if (held := self._read.get(path)) is None or held[0] != mtime:
                self._read[path] = held = (mtime, read_cues(path, subtitle.finished.language))
        except (OSError, ValueError):
            return None
        return held[1]


class ReviewScreen(LineSlots):
    review_changed = Signal()
    opened = Signal()  # Open in Review: the window shows the screen
    line_asked = Signal(int)  # Open in Review named a line: the screen shows it
    written = Signal(object)  # Save wrote files, by video: the library reads them as paired with it

    def __init__(
        self,
        workspace: Workspace,
        results: Callable[[], ResultStore] | None = None,
        rules: RuleStore = RULES,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(workspace, results, parent)
        self._rules = rules
        self.recycle: Recycle = shell_recycle  # takes the app's earlier file when Save replaces it
        self._place = ""  # the selected place: "" the whole open place, "s<n>" a season, else a file's path
        self._path = ""  # the file whose lines show
        self._which = 0  # which of its finished subtitles
        self._filter = "all"
        self._built: dict[str, Any] | None = None
        self._opened = workspace.key  # the place the selection belongs to
        self._last: _Subtitle | None = None  # the subtitle last shown, while its file is planned again
        workspace.plans_changed.connect(self.refresh)
        workspace.batch_changed.connect(self._place_opened)

    # What QML reads

    def _view(self) -> dict[str, Any]:
        if self._built is None:
            self._built = self._build()
        return self._built

    view = Property("QVariantMap", _view, notify=review_changed)

    def _get_filter(self) -> str:
        return self._filter

    def _set_filter(self, key: str) -> None:
        if key in FILTERS and key != self._filter:
            self._filter = key
            self.refresh()

    filter = Property(str, _get_filter, _set_filter, notify=review_changed)

    def refresh(self) -> None:
        self._built = None
        self.review_changed.emit()

    def _place_opened(self) -> None:
        """Another place opened: the screen starts on its first file. The same place locked or unlocked keeps it."""
        if self._workspace.key != self._opened:
            self._opened = self._workspace.key
            self._place, self._path, self._which = "", "", 0
            self._last = None
        self.refresh()

    # Choosing what shows

    @Slot(str)
    def pick_place(self, place: str) -> None:
        self._place = place
        files = self._files_of(place)
        self._path = str(files[0].file.path) if files else ""
        self._which = 0
        self.refresh()

    @Slot(int)
    def pick_subtitle(self, number: int) -> None:
        self._which = number
        self.refresh()

    @Slot(str, int)
    def open(self, path: str, line: int = -1) -> None:
        """Open in Review: the screen on that file, and on that line where one is named."""
        self._place = self._path = path
        self._which = 0
        self._filter = "all"
        self.refresh()
        self.opened.emit()
        if line >= 0:
            self.line_asked.emit(line)

    @Slot()
    def revert_place(self) -> None:
        """Every edit and decline of every finished subtitle in the selected place goes."""
        changed = False
        for subtitle in self._subtitles(self._files_of(self._place)):
            changed = self.actions.revert_file(subtitle.key) or changed
        self._after(changed)

    @Slot(bool, result="QVariantMap")
    def fix_timing(self, place: bool) -> dict[str, Any]:
        """Fix timing on the file that shows or on every file of the place, each by its own place's values: how many
        lines moved, in words; `warn` where nothing did."""
        chosen = self._subtitles(self._files_of(self._place)) if place else [s for s in [self._current()] if s]
        moved = flagged = 0
        for subtitle in chosen:
            if (base := self._base(subtitle)) is not None:
                actions = LineActions(self._workspace.batches.edits, subtitle.plan.timing)
                moved += actions.fix_timing(subtitle.key, base)
                flagged += self._looks(subtitle) or 0
        self._after(moved > 0)
        if moved:
            return {"text": tr_plural("review.fixed", moved), "warn": False}
        text = tr_plural("review.no_room", flagged) if flagged else tr("review.nothing_to_fix")
        return {"text": text, "warn": True}

    @Slot(bool, result=str)
    def save(self, place: bool) -> str:
        """Save, for the file that shows or every file of the place: each subtitle with something unwritten goes to its
        own file beside the video. What was written, in words; empty where there was nothing to do."""
        if self._workspace.locked:
            return ""
        chosen = self._subtitles(self._files_of(self._place)) if place else [s for s in [self._current()] if s]
        written: dict[Path, list[Path]] = {}
        names, failed, skipped, numbered = [], [], 0, False
        results = self._results()
        for subtitle in chosen:
            state = self._save_state(subtitle)
            if state != "unsaved":
                skipped += state != "saved"
                continue
            try:
                path = save(results, subtitle.plan, subtitle.finished, self._edits(subtitle), self.recycle)
            except OSError as error:
                failed.append(str(error))
                continue
            names.append(path.name)
            written.setdefault(subtitle.plan.video, []).append(path)
            numbered = numbered or numbered_of(path, subtitle.plan.video) is not None
        if written:
            self.written.emit(written)
        if failed:
            return tr("review.saved_failed", error=failed[0])
        if not names:
            return tr_plural("review.save_skipped", skipped) if skipped else ""
        if numbered and len(names) == 1:
            text = tr("review.save.changed", file=names[0])
        else:
            text = tr_plural("review.save.done", len(names), file=names[0])
        return f"{text} {tr_plural('review.save_skipped', skipped)}" if skipped else text

    def _save_state(self, subtitle: _Subtitle) -> str:
        """Whether Save can write the subtitle: "unsaved"; "saved" with nothing to write; "video" where it goes into
        the new file; "apply" where only Apply can do it (steps to run, an approval, a file replaced in place)."""
        finished = subtitle.finished
        if finished.target is None:
            return "video"
        if finished.waits or finished.replaces or self._base(subtitle) is None:
            return "apply"
        # The plan can be a step behind the last edit, so the layer is asked too.
        if finished in subtitle.plan.finished or self._edits(subtitle) != finished.edits:
            return "unsaved"
        return "saved"

    @Slot(int, int)
    def place_unfit(self, number: int, index: int) -> None:
        self._act(lambda s, base: self.actions.place_unfit(s.key, base, number, index))

    @Slot(int)
    def drop_unfit(self, number: int) -> None:
        self._act(lambda s, base: self.actions.drop_unfit(s.key, number))

    @Slot(bool, result=str)
    def save_new_file(self, place: bool) -> str:
        """Save as new file, for the file that shows or every file of the place: what was written, in words."""
        chosen = self._subtitles(self._files_of(self._place)) if place else [s for s in [self._current()] if s]
        written, failed = [], []
        results = self._results()
        for subtitle in chosen:
            try:
                written.append(save_new_file(results, subtitle.plan, subtitle.finished, self._edits(subtitle)).name)
            except OSError as error:
                failed.append(str(error))
        if failed:
            return tr("review.saved_failed", error=failed[0])
        return tr_plural("review.saved", len(written), file=written[0] if written else "")

    # The files and their subtitles

    def _files(self) -> list[MediaItem]:
        return list(self._workspace.items)

    def _files_of(self, place: str) -> list[MediaItem]:
        items = self._files()
        if place.startswith("s") and place[1:].isdigit():
            return [i for i in items if isinstance(i.identity, Episode) and i.identity.season == int(place[1:])]
        if place:
            return [i for i in items if str(i.file.path) == place] or items
        return items

    def _preview_of(self, item: MediaItem) -> FilePreview | None:
        return next((f for f in self._workspace.current_files() if f.item.file.path == item.file.path), None)

    def _subtitles(self, items: Sequence[MediaItem]) -> list[_Subtitle]:
        found = []
        for item in items:
            work = subtitle_work(self._preview_of(item))
            # Those an earlier Apply wrote beside the video plan nothing until edited, and show all the same.
            for finished in (*work.finished, *work.written_earlier) if work is not None else ():
                if finished.steps:
                    found.append(_Subtitle(item, work, finished, subtitle_key(work.video, finished)))
        return found

    def _target(self) -> _Subtitle | None:
        return self._current()

    def _current(self) -> _Subtitle | None:
        items = [i for i in self._files() if str(i.file.path) == self._path]
        if not items and self._path and self._path == self._place:
            return None  # Open in Review named a file outside the open place
        items = items or self._files_of(self._place)[:1]
        subtitles = self._subtitles(items[:1])
        if subtitles:
            self._last = subtitles[min(self._which, len(subtitles) - 1)]
            return self._last
        # Planned again after each action: until the new plan arrives, the subtitle shown a moment ago stands, so a
        # key pressed right after another acts.
        last = self._last
        return last if last is not None and items[:1] and last.item.file.path == items[0].file.path else None

    def _looks(self, subtitle: _Subtitle) -> int | None:
        """The lines that need a look; None where the subtitle is not made (its steps have not run, or failed)."""
        base = self._base(subtitle)
        if base is None:
            return None
        return len(needing_look(self.actions.laid(subtitle.key, base).cues, subtitle.plan.timing.limits))

    # Building the view

    def _build(self) -> dict[str, Any]:
        places = self._places()
        subtitle = self._current()
        empty = {"places": places, "rows": [], "filters": [], "strip": [], "unfit": [], "subtitles": []}
        if subtitle is None:
            return {**empty, "empty": tr("review.none")}
        self._path = str(subtitle.item.file.path)
        head = self._head(subtitle)
        base = self._base(subtitle)
        if base is None:
            return {**empty, "head": head, "save": "apply", "empty": tr("review.not_made")}
        layered = self.actions.laid(subtitle.key, base)
        limits = subtitle.plan.timing.limits
        flagged = check(layered.cues, limits)
        fixable = self.actions.fixable(layered.cues)
        held = self._workspace.batches.edits.of(subtitle.key).edits
        fixes = self._results().timing_fixes(subtitle.plan, subtitle.finished)
        lines = line_rows(layered, held, self._reference(subtitle), limits, fixes)
        cleanup = self._cleanup_rows(subtitle)
        every = sorted([*lines, *cleanup], key=lambda row: (row["start"], row["kind"] == "line"))
        counts = {
            "all": len(lines),
            "look": sum(row["look"] != "" for row in lines),
            "steps": len(cleanup) + sum(row["fix"] for row in lines),
            "edited": sum(row["edited"] for row in lines),
        }
        shown = {
            "all": every,
            "look": [r for r in lines if r["look"]],
            "steps": sorted([*cleanup, *(r for r in lines if r["fix"])], key=lambda r: r["start"]),
            "edited": [r for r in lines if r["edited"]],
        }[self._filter]
        return {
            **empty,
            "head": head,
            "save": "apply" if self._workspace.locked else self._save_state(subtitle),
            "unsaved_in_place": not self._workspace.locked
            and any(self._save_state(s) == "unsaved" for s in self._subtitles(self._files_of(self._place))),
            "empty": "" if shown else tr("review.no_lines"),
            "subtitles": [code(s.finished.language) for s in self._subtitles([subtitle.item])],
            "which": min(self._which, len(self._subtitles([subtitle.item])) - 1),
            "strip": [
                {
                    "text": tr_plural(f"review.strip.{name}", len(found))
                    + (f" {tr('status.separator')} {tr('review.strip.fixable', count=fix)}" if fix else ""),
                    "count": len(found),
                }
                for (name, found), fix in zip(
                    (("fast", flagged.too_fast), ("short", flagged.too_short), ("overlap", flagged.overlaps)),
                    fixable,
                    strict=True,
                )
            ],
            "sync": self._sync(subtitle),
            "filters": [{"key": k, "label": tr(f"review.filter.{k}", count=counts[k])} for k in FILTERS],
            "filter": self._filter,
            "rows": shown[:_SHOWN],
            "unfit": [
                {"number": u.number, "before": u.before, "after": u.after}
                for u in self.actions.unfit(subtitle.key, base)
            ],
            "unfit_text": tr_plural("review.unfit", len(layered.unmatched)),
            "edited": bool(held),
        }

    def _sync(self, subtitle: _Subtitle) -> str:
        """What the sync found where it needs review, with where; empty otherwise."""
        report = self._results().sync_report(subtitle.plan, subtitle.finished)
        return sync_found(report) if report is not None and report.needs_look else ""

    def _head(self, subtitle: _Subtitle) -> dict[str, Any]:
        item, finished = subtitle.item, subtitle.finished
        where = (
            tr("review.beside", file=finished.target.name) if finished.target is not None else tr("review.into_video")
        )
        steps = tr("common.list_separator").join(tr(f"jobs.phase.{s.kind.value}") for s in finished.steps)
        return {
            "title": _title(item),
            "language": code(finished.language),
            "waits": finished.waits,
            "line": tr("review.head", where=where, steps=steps),
        }

    def _reference(self, subtitle: _Subtitle) -> list[Cue]:
        """The reference as the steps worked against it, where it was kept: moved to the speech, else cleaned."""
        plan = subtitle.plan
        if plan.reference is None or plan.reference.track is None:
            return []
        results = self._results()
        language = plan.reference.track.language
        for path in (results.starts(plan), results.cleaned(plan)):
            try:
                return read_cues(path, language)
            except (OSError, ValueError):
                continue
        return []

    def _cleanup_rows(self, subtitle: _Subtitle) -> list[dict[str, Any]]:
        """What the clean step changed, from its input again: a dropped line struck, a changed part with its new text,
        each placed among the finished lines by its time before the sync."""
        finished = subtitle.finished
        number = next((n for n, s in enumerate(finished.steps) if s.kind is StepKind.CLEAN), None)
        if number is None:
            return []
        step = finished.steps[number]
        if number > 0:
            source: Path | None = self._results().output(subtitle.plan, finished, number - 1)
        else:
            source = finished.paired.path if finished.paired is not None else None
        try:
            cues = read_cues(source, finished.language) if source is not None else None
        except (OSError, ValueError):
            cues = None
        effect = cues_effect(cues, finished.language, step.sets, self._rules.book()) if cues else None
        held = self._workspace.batches.edits.of(subtitle.key).declines | declines_of(step)
        rows = []
        for result in effect.results if effect is not None else ():
            if not (result.dropped or result.changed):
                continue
            rule = result.rules[0] if result.rules else ""
            rows.append(
                {
                    "kind": "cleanup",
                    "index": -1,
                    "start": result.cue.start,
                    "time": line_clock(result.cue.start, False),
                    "end": line_clock(result.cue.end, False),
                    "duration": duration(result.cue),
                    "reference": "",
                    "text": result.cue.text,
                    "after": result.text or "",
                    "dropped": result.dropped,
                    "rule": rule,
                    "why": tr("review.dropped_by" if result.dropped else "review.changed_by", rule=rule_label(rule)),
                    "declined": any(Decline(r, result.cue.text) in held for r in result.rules),
                    "edited": False,
                    "look": "",
                }
            )
        return rows

    def _places(self) -> list[dict[str, Any]]:
        items = self._files()
        if not items:
            return []
        subtitles = {id(s.item): s for s in self._subtitles(items)}
        looks = {path: self._looks(s) for path, s in ((s.item.file.path, s) for s in subtitles.values())}
        waits = {s.item.file.path for s in subtitles.values() if s.finished.waits}

        def row(place: str, label: str, depth: int, files: Sequence[MediaItem]) -> dict[str, Any]:
            paths = [i.file.path for i in files]
            return {
                "id": place,
                "label": label,
                "depth": depth,
                # A place none of whose subtitles is made shows no count rather than a 0 that reads as all fine.
                "count": str(sum(c for p in paths if (c := looks.get(p)) is not None))
                if any(looks.get(p) is not None for p in paths)
                else tr("review.no_count"),
                "waits": sum(p in waits for p in paths),
                "selected": place == self._place,
            }

        rows = [row("", self._workspace.batch["title"], 0, items)]
        episodes = [i for i in items if isinstance(i.identity, Episode)]
        by_season = itertools.groupby(
            sorted(episodes, key=lambda i: i.identity.season), key=lambda i: i.identity.season
        )
        seasons = [(season, list(files)) for season, files in by_season]
        for season, files in seasons:
            if len(seasons) > 1:
                rows.append(row(f"s{season}", tr("library.season", number=season), 1, files))
            rows += [row(str(i.file.path), _title(i), 2 if len(seasons) > 1 else 1, [i]) for i in files]
        rows += [row(str(i.file.path), _title(i), 1, [i]) for i in items if not isinstance(i.identity, Episode)]
        return rows


class FinishedLines(LineSlots):
    """The line actions of the Lines panel, on the finished subtitle it shows once that is made."""

    changed = Signal()

    def __init__(
        self, workspace: Workspace, results: Callable[[], ResultStore] | None = None, parent: QObject | None = None
    ) -> None:
        super().__init__(workspace, results, parent)
        self.subtitle: _Subtitle | None = None

    def show(self, item: MediaItem, plan: SubtitlePlan, finished: FinishedSubtitle) -> list[dict[str, Any]] | None:
        """The finished subtitle's lines as laid, to show in place of its source; None while it is not made."""
        self.subtitle = _Subtitle(item, plan, finished, subtitle_key(plan.video, finished))
        base = self._base(self.subtitle)
        if base is None:
            return None
        fixes = self.store().timing_fixes(plan, finished)
        rows = line_rows(
            self.actions.laid(self.subtitle.key, base), self._edits(self.subtitle), (), plan.timing.limits, fixes
        )
        return rows

    def refresh(self) -> None:
        self.changed.emit()

    def _target(self) -> _Subtitle | None:
        return self.subtitle


_SAME = 5e-4  # seconds two times may differ by and be one line's, a subtitle file holding whole milliseconds


def _fix_at(cue: Cue, fixes: Sequence[Fix]) -> Fix | None:
    """The timing fix that gave this line its end, if one did."""
    for found in fixes:
        if found.text == cue.text and abs(found.start - cue.start) < _SAME and abs(found.after - cue.end) < _SAME:
            return found
    return None


def line_rows(
    layered: Layered,
    edits: Sequence[Edit],
    reference: Sequence[Cue],
    limits: tuple[float, float] = (SHORTEST, FASTEST),
    fixes: Sequence[Fix] = (),
) -> list[dict[str, Any]]:
    """The rows every view draws a finished subtitle's lines with: start and end, how long it shows, the reference's
    text over the line's time, the text, the change of its end where an edit or a timing fix moved it (`fix`, and
    `fix_declined` where the user kept the end the steps gave), whether it is edited, and why it needs a look."""
    hours = bool(layered.lines) and layered.lines[-1].cue.end >= 3600
    flagged = check(layered.cues, limits)
    reasons: dict[int, str] = {}
    for key, found in (("overlap", flagged.overlaps), ("short", flagged.too_short), ("fast", flagged.too_fast)):
        for n in found:
            reasons[n] = tr(f"review.look.{key}")
    rows = []
    for index, line in enumerate(layered.lines):
        cue = line.cue
        moved = ""
        fixed = declined = False
        if line.edit is None:
            if found := _fix_at(cue, fixes):
                fixed, moved = True, tr("review.moved", size=f"{found.after - found.before:+.2f}")
        elif len(edits[line.edit].anchors) == len(edits[line.edit].lines) == 1:
            anchor = edits[line.edit].anchors[0]
            by = cue.end - anchor.end
            found = _fix_at(Cue(anchor.start, anchor.end, anchor.text), fixes)
            # An edit that puts the end back as it was before a timing fix is that fix declined, not the user's edit.
            if found is not None and abs(cue.end - found.before) < _SAME and cue.text == anchor.text:
                fixed = declined = True
                moved = tr("review.moved", size=f"{found.after - found.before:+.2f}")
            else:
                moved = tr("review.moved", size=f"{by:+.1f}") if abs(by) >= 0.05 else ""
        rows.append(
            {
                "kind": "line",
                "index": index,
                "start": cue.start,
                "time": line_clock(cue.start, hours),
                "end": line_clock(cue.end, hours),
                "duration": duration(cue),
                "reference": " ".join(r.text for r in reference if r.start < cue.end and r.end > cue.start),
                "text": cue.text,
                "edited": line.edit is not None and not declined,
                "moved": moved,
                "fix": fixed,
                "fix_declined": declined,
                "look": reasons.get(index, ""),
            }
        )
    return rows


def line_clock(seconds: float, hours: bool) -> str:
    """`0:35.0`: minutes, seconds and the tenth; `1:00:35.0` with the hour, for a file an hour or longer."""
    tenths = round(seconds * 10)
    hour, rest = divmod(tenths, 36000)
    minutes, rest = divmod(rest, 600)
    if hours:
        return f"{hour}:{minutes:02d}:{rest // 10:02d}.{rest % 10}"
    return f"{hour * 60 + minutes}:{rest // 10:02d}.{rest % 10}"


def duration(cue: Cue) -> str:
    """How long a line is on screen, in seconds to a tenth: `1.4 s`."""
    return tr("review.duration", seconds=f"{cue.end - cue.start:.1f}")


def _title(item: MediaItem) -> str:
    media = item.identity
    if isinstance(media, Episode):
        return episode_name(media)
    if isinstance(media, Movie):
        return movie_name(media)
    return item.file.path.stem
