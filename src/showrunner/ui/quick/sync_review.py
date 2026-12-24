"""Review's Sync view: the files of the selected place whose sync needs review, each with its stretches off the speech
or the meaning pairs, and the files whose stretches the user shifted; and the bar above a file's lines that goes from
stretch to stretch.

What a sync found is read on a pool thread, where a shift just made is laid and checked too, so the window reads only
what was found last. A shift is kept in the workspace's edit layer, with the edits of the file, which move with it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Property, QObject, Signal, Slot

from showrunner.app.batches.edits import FileEdits
from showrunner.app.jobs.stages import SubtitlesStage
from showrunner.app.review.syncs import (
    LaidShift,
    Stretch,
    SyncState,
    run_shifts,
    shift_all,
    sync_state,
    voiced,
    with_file_shifts,
)
from showrunner.core.cue import Cue
from showrunner.core.media import Episode, MediaItem, Movie
from showrunner.stages.subtitles import StepKind
from showrunner.stages.subtitles.plan import with_shifts
from showrunner.stages.subtitles.shifts import Shift, lay_shifts
from showrunner.ui.i18n.catalog import tr, tr_plural
from showrunner.ui.library.model import episode_name, movie_name
from showrunner.ui.quick.plans import LivePlanner
from showrunner.ui.quick.preview import clock, sync_moved, sync_reason
from showrunner.ui.quick.tracks import code

if TYPE_CHECKING:
    from showrunner.ui.quick.review import ReviewScreen, Subtitle

LINES, SYNC = "lines", "sync"
_STRIP = 40.0  # seconds of a stretch its strip shows
_WHOLE = "whole"  # the row of a file with no stretch to shift


@dataclass(frozen=True, slots=True)
class _Fact:
    """What the sync of one finished subtitle found, with the shifts as they were when it was read."""

    subtitle: Subtitle
    held: FileEdits
    state: SyncState
    busy: bool  # its steps are being made again: nothing to do here until they are back
    can: int  # how many stretches "every stretch" shifts
    after: tuple[str, ...]  # the steps after the shift whose results are not made yet


@dataclass(frozen=True, slots=True)
class _Stop:
    """A stretch to go to: its file, its subtitle among the file's and its row."""

    path: str
    which: int
    key: str
    stretch: Stretch


class SyncReview(QObject):
    changed = Signal()
    settled = Signal()  # a sync was accepted, or a shift laid and checked: the marks and the job's drawer follow

    def __init__(self, screen: ReviewScreen) -> None:
        super().__init__(screen)
        self._screen = screen
        self._workspace = screen.workspace
        self._mode = LINES
        self._facts: dict[str, _Fact] = {}  # by the subtitle's key, in the order of the files
        self._known = False  # the facts are those of the open place
        self._selected = ("", "")  # the subtitle and row of the stretch that is chosen
        self._note = ""
        self._built: dict[str, Any] | None = None
        self._made = False  # a shift was laid since the marks were last told
        self._maps: dict[Path, bytes] = {}  # the speech map of the strip shown
        self.job_files: Callable[[], Sequence[Path]] = tuple  # the finished job's files whose sync needs review
        self._reader = LivePlanner(self)
        self._reader.planned.connect(self._on_read)

    # Reading the syncs

    def look(self) -> None:
        """Read the syncs of the open place again, off the window's thread."""
        screen, workspace = self._screen, self._workspace
        store, locked = screen.store(), workspace.locked
        remade = {w.path for w in screen.waiting() if w.busy}
        given = [
            (s, workspace.batches.edits.of(s.key), s.item.file.path in remade)
            for s in screen.subtitles(workspace.items)
            if any(step.kind is StepKind.SYNC for step in s.finished.steps)
        ]
        stages = workspace.stages(workspace.statuses or {}) if any(held.shifts for _, held, _ in given) else ()

        def read() -> dict[str, _Fact]:
            stage = next((s for s in stages if isinstance(s, SubtitlesStage)), None)
            facts = {}
            for subtitle, held, busy in given:
                plan, finished = subtitle.plan, subtitle.finished
                rules = stage.reading_rules(plan) if stage is not None else ""
                try:
                    if held.shifts and not locked and not busy and run_shifts(store, plan, finished, rules):
                        self._made = True
                    state = sync_state(store, plan, finished, held.shifts)
                except (OSError, ValueError):
                    continue  # a result deleted or being written: read again with the next change
                if state is None:
                    continue
                at = next((n for n, s in enumerate(finished.steps) if s.kind is StepKind.SHIFT), None)
                after = finished.steps[at + 1 :] if at is not None else ()
                facts[subtitle.key] = _Fact(
                    subtitle,
                    held,
                    state,
                    busy,
                    len(shift_all(state)) - len(state.shifts) if state.stretches else 0,
                    tuple(s.kind.value for s in after) if not store.final(plan, finished).is_file() else (),
                )
            return facts

        self._reader.request((workspace.key, bool(workspace.current_files())), read)

    def _on_read(self, token: object, facts: dict[str, _Fact]) -> None:
        key, known = token  # type: ignore[misc]
        if key != self._workspace.key:
            return
        same = known == self._known and facts == self._facts
        self._facts, self._known = facts, known
        if not same:
            self._screen.show_again()
        if self._made:
            self._made = False
            self.settled.emit()

    def place_opened(self) -> None:
        """Another place opened: nothing of the last one shows."""
        self._facts, self._known, self._selected, self._note = {}, False, ("", ""), ""

    def forget(self) -> None:
        self._built = None
        self.changed.emit()

    # What QML reads

    @property
    def mode(self) -> str:
        """The view that shows: Sync only where the selected place has a synced subtitle, or while it is read."""
        return SYNC if self._mode == SYNC and (not self._known or self._here()) else LINES

    @Property("QVariantMap", notify=changed)
    def view(self) -> dict[str, Any]:
        if self._built is None:
            self._built = self._build()
        return self._built

    def _here(self) -> list[_Fact]:
        """The facts of the selected place."""
        paths = {i.file.path for i in self._screen.files_of(self._screen.place)}
        return [f for f in self._facts.values() if f.subtitle.item.file.path in paths]

    def _kind(self) -> str:
        """What the open place's files are called."""
        items = self._workspace.items
        if all(isinstance(i.identity, Episode) for i in items):
            return "episode"
        return "movie" if all(isinstance(i.identity, Movie) for i in items) else "file"

    def _build(self) -> dict[str, Any]:
        here = self._here()
        switch = self._switch(here)
        view = {"mode": self.mode, "switch": switch, "bar": self._bar(), "cards": [], "strip": {}}
        if self.mode != SYNC:
            return view
        review = _files(f for f in here if f.state.to_review)
        off = sum(len(f.state.stretches) for f in here)
        shifted = _files(f for f in here if any(s.laid for s in f.state.shifts))
        kind, place = self._kind(), self._screen.place
        label = self._screen.place_label(place)
        chosen = self._chosen_file(here)
        separator = tr("status.separator")
        said = [tr_plural("review.sync.off_voice", off)] if off else []
        said += [tr_plural(f"review.sync.shifted.{kind}", shifted)] if shifted else []
        cards = [self._card(f) for f in here if f.state.listed]
        accept = _files(f for f in here if f.state.report.needs_look and not f.busy)
        can, every = sum(f.can for f in chosen if not f.busy), sum(f.can for f in here if not f.busy)
        locked = self._workspace.locked
        single = len(self._screen.files_of(place)) == 1
        return {
            **view,
            "title": label,
            "need": tr_plural(f"review.sync.need.{kind}", _files(here), need=review) if review else "",
            "line": f" {separator} ".join(said),
            "note": self._note,
            "locked": locked,
            "cards": cards,
            "strip": self._strip(),
            "empty": ""
            if cards
            else tr("review.sync.fine.one" if single else f"review.sync.fine.{kind}", place=label)
            if self._known
            else tr("review.sync.reading"),
            "foot": tr(f"review.sync.foot.{kind}") if cards else "",
            "shift_menu": [
                {"key": "file", "text": tr(f"review.sync.shift.{kind}", count=can), "enabled": can > 0},
                *(
                    []
                    if single
                    else [
                        {
                            "key": "place",
                            "text": tr("review.sync.shift.place", place=label, count=every),
                            "enabled": every > 0,
                        }
                    ]
                ),
            ],
            "can_shift": every > 0 and not locked,
            "accept_menu": [
                {
                    "key": "file",
                    "text": tr(f"review.sync.accept.{kind}"),
                    "enabled": any(f.state.report.needs_look and not f.busy for f in chosen),
                },
                *(
                    []
                    if single
                    else [
                        {
                            "key": "place",
                            "text": tr(f"review.sync.accept.place.{kind}", place=label, count=accept),
                            "enabled": accept > 0,
                        }
                    ]
                ),
            ],
            "can_accept": accept > 0 and not locked,
        }

    def _switch(self, here: Sequence[_Fact]) -> list[dict[str, Any]]:
        """The Lines / Sync switch; empty where the place has no synced subtitle. Sync counts the files that need
        review, and in one file its stretches."""
        if not here and self.mode != SYNC:
            return []
        if len(self._screen.files_of(self._screen.place)) == 1:
            count = sum(max(len(f.state.stretches), int(f.state.to_review)) for f in here)
        else:
            count = _files(f for f in here if f.state.to_review)
        return [
            {"key": LINES, "label": tr("review.mode.lines"), "tip": tr("review.mode.lines_tip")},
            {
                "key": SYNC,
                "label": tr("review.mode.sync"),
                "tip": tr("review.mode.sync_tip"),
                "count": str(count) if count else "",
            },
        ]

    def place_count(self, files: Sequence[MediaItem]) -> tuple[str, str]:
        """What the place list says of these files while Sync shows, with its tone."""
        paths = {i.file.path for i in files}
        states = [f.state for f in self._facts.values() if f.subtitle.item.file.path in paths]
        if off := sum(len(s.stretches) for s in states):
            return tr("review.sync.count.off", count=off), "change"
        if left := sum(s.to_review for s in states):
            if len(files) > 1:
                return tr("review.sync.count.review", count=left), "change"
            unlaid = not any(s.report.needs_look for s in states)
            return tr("review.sync.count.not_applied" if unlaid else "review.sync.count.no_stretch"), "change"
        return (tr("review.sync.count.shifted"), "add") if any(s.shifts for s in states) else ("", "")

    def _card(self, fact: _Fact) -> dict[str, Any]:
        state, subtitle = fact.state, fact.subtitle
        report = state.report
        laid = sum(s.laid for s in state.shifts)
        said = [tr_plural("review.sync.shifts", laid)] if laid else []
        if fact.after and laid:
            steps = tr("common.list_separator").join(tr(f"review.sync.step.{kind}") for kind in fact.after)
            said.append(tr_plural("review.sync.runs_again", len(fact.after), steps=steps))
        fine = not report.needs_look and laid > 0
        moved = sync_moved(report, short=bool(report.parts))
        rows = [
            *((s.start, self._stretch_row(fact, s)) for s in state.stretches),
            *((s.shift.start, self._shift_row(fact, n, s)) for n, s in enumerate(state.shifts)),
        ]
        rows.sort(key=lambda row: row[0])
        whole = report.needs_look and not state.stretches
        if whole:
            rows.append((0.0, self._whole_row(fact)))
        return {
            "key": subtitle.key,
            "title": file_title(subtitle.item),
            "language": code(subtitle.finished.language),
            "moved": "" if fine else moved,
            "fine": tr("review.sync.fine_now") if fine else "",
            "line": f" {tr('status.separator')} ".join(said),
            "show": whole,
            "accept": report.needs_look,
            "busy": fact.busy,
            "rows": [row for _, row in rows],
        }

    def _row(self, fact: _Fact, name: str, start: float, end: float, lines: int) -> dict[str, Any]:
        return {
            "id": name,
            "kind": "stretch",
            "time": tr("review.sync.span", start=clock(start), end=clock(end)),
            "lines": tr_plural("review.sync.lines", lines),
            "off": "",
            "tone": "ink",
            "why": "",
            "action": "",
            "can": False,
            "tip": "",
            "selected": self._selected == (fact.subtitle.key, name),
        }

    def _stretch_row(self, fact: _Fact, stretch: Stretch) -> dict[str, Any]:
        row = self._row(fact, _name(stretch), stretch.start, stretch.end, len(stretch.lines))
        why = [tr("review.sync.off_pairs" if stretch.pairs else "review.sync.off_speech")]
        if stretch.whole:
            why = [tr("review.sync.whole_part", why=why[0])]
        tip = ""
        if not stretch.measured:
            why.append(tr("review.sync.too_far"))
            tip = tr("review.sync.too_far_tip")
        elif stretch.taken:
            why.append(tr("review.sync.taken"))
            tip = tr("review.sync.taken_tip")
        return {
            **row,
            "off": _off(stretch),
            "tone": "ink" if stretch.measured else "change",
            "why": f" {tr('status.separator')} ".join(why),
            "action": _shift_text(stretch),
            "can": stretch.can_shift,
            "tip": tip,
        }

    def _shift_row(self, fact: _Fact, number: int, laid: LaidShift) -> dict[str, Any]:
        shift = laid.shift
        row = self._row(fact, f"shift:{number}", shift.start, shift.end, laid.lines)
        was = tr("review.sync.was_off_pairs" if shift.pairs else "review.sync.was_off_speech")
        now = tr("review.sync.now", off=f"{abs(laid.now):.1f}") if laid.now is not None else ""
        if not laid.laid:
            return {
                **row,
                "kind": "unlaid",
                "off": tr("review.sync.not_applied", by=_signed(shift.by)),
                "tone": "change",
                "why": tr("review.sync.not_applied_why"),
                "action": tr("review.unfit_drop"),
                "can": True,
            }
        return {
            **row,
            "kind": "shift",
            "off": tr("review.sync.shifted_by", by=_signed(shift.by)),
            "tone": "add",
            "why": f" {tr('status.separator')} ".join(part for part in (was, now) if part),
            "action": tr("review.sync.undo"),
            "can": True,
        }

    def _whole_row(self, fact: _Fact) -> dict[str, Any]:
        row = self._row(fact, _WHOLE, 0.0, 0.0, len(fact.state.cues))
        return {
            **row,
            "kind": _WHOLE,
            "time": tr("review.sync.whole_file"),
            "off": tr("review.no_count"),
            "why": tr("review.sync.no_stretch", reason=sync_reason(fact.state.report)),
        }

    def _strip(self) -> dict[str, Any]:
        """The voice and the lines over the first seconds of the chosen stretch, before and after its shift, as parts
        of the width; empty where no speech map is kept."""
        fact = self._facts.get(self._selected[0])
        if fact is None:
            return {}
        found = _chosen(fact, self._selected[1])
        if found is None:
            return {}
        if found in [s.shift for s in fact.state.shifts if not s.laid]:
            return {}
        path = self._screen.store().checked_on(fact.subtitle.plan)
        try:
            if path is not None and path not in self._maps:
                self._maps = {path: path.read_bytes()}
        except OSError:
            return {}
        if path is None:
            return {}
        state, cues = fact.state, fact.state.cues
        start, end = found.start, min(found.end, found.start + _STRIP)
        if isinstance(found, Stretch):
            now = state.shifted.cues
            after = lay_shifts(cues, shift_all(state, found)).cues if found.can_shift else ()
            labels = ("review.sync.strip.now", "review.sync.strip.shifted")
        else:
            others = [s.shift for s in state.shifts if s.shift is not found]
            now, after = lay_shifts(cues, others).cues, state.shifted.cues
            labels = ("review.sync.strip.before", "review.sync.strip.shifted")
        rows = [("voice", "review.sync.strip.voice", voiced(self._maps[path], start, end)), ("now", labels[0], now)]
        rows += [("shifted", labels[1], after)] if after else []
        return {
            "rows": [
                {"tone": tone, "label": tr(label), "blocks": _blocks(spans, start, end)} for tone, label, spans in rows
            ],
            "start": clock(start),
            "end": clock(end),
            "caption": tr("review.sync.strip.caption", seconds=round(end - start)),
        }

    # The bar above a file's lines, and going from stretch to stretch

    def _stops(self) -> list[_Stop]:
        """Every stretch F7 goes through, in order: those of the selected place, or of the open place where one file
        is selected."""
        place = self._screen.place
        facts = self._here() if len(self._screen.files_of(place)) > 1 else list(self._facts.values())
        return [
            _Stop(str(f.subtitle.item.file.path), f.subtitle.which, f.subtitle.key, s)
            for f in facts
            for s in f.state.stretches
        ]

    def _shown(self) -> tuple[_Fact, LaidShift | Stretch | None] | None:
        """What the lines that show have to say about their sync: the chosen stretch, else the first."""
        current = self._screen.current()
        fact = self._facts.get(current.key) if current is not None else None
        if fact is None:
            return None
        chosen = _chosen(fact, self._selected[1]) if self._selected[0] == fact.subtitle.key else None
        if isinstance(chosen, Shift):
            return fact, next(s for s in fact.state.shifts if s.shift is chosen)
        return fact, chosen or next(iter(fact.state.stretches), None)

    @property
    def bar_shown(self) -> bool:
        """Whether the bar stands in place of the sync's own line."""
        shown = self._shown()
        return shown is not None and (shown[1] is not None or any(s.laid for s in shown[0].state.shifts))

    def _bar(self) -> dict[str, Any]:
        shown = self._shown()
        if shown is None or not self.bar_shown:
            return {}
        fact, at = shown
        stretches = fact.state.stretches
        separator = f" {tr('status.separator')} "
        bar: dict[str, Any] = {"action": "", "can": False, "tip": "", "locked": self._workspace.locked or fact.busy}
        if isinstance(at, Stretch):
            side = "pairs" if at.pairs else "speech"
            off = tr(f"review.sync.on_{side}", off=_off(at))
            parts = [
                tr("review.sync.bar", number=stretches.index(at) + 1, count=len(stretches)),
                tr("review.sync.span", start=clock(at.start), end=clock(at.end)),
                tr_plural("review.sync.lines", len(at.lines)),
                off,
            ]
            row = self._stretch_row(fact, at)
            bar.update(action=row["action"], can=row["can"], tip=row["tip"])
        else:
            parts = [tr_plural("review.sync.shifts", sum(s.laid for s in fact.state.shifts))]
            if at is not None:
                parts.append(tr("review.sync.span", start=clock(at.shift.start), end=clock(at.shift.end)))
                parts.append(tr("review.sync.shifted_by", by=_signed(at.shift.by)))
        bar["text"] = separator.join(parts)
        bar["previous"], bar["next"] = self._next(False) is not None, self._next(True) is not None
        return bar

    def tinted(self) -> tuple[float, float] | None:
        """The span whose lines are tinted in Lines: the stretch of the bar."""
        shown = self._shown()
        if shown is None or shown[1] is None or not self.bar_shown:
            return None
        at = shown[1]
        if isinstance(at, Stretch):
            return at.start, at.end
        # A shifted stretch's lines lie where the shift took them.
        return at.shift.start + at.shift.by, at.shift.end + at.shift.by

    def _next(self, forward: bool) -> _Stop | None:
        """The stretch after or before the one that shows or is chosen, into the other files of the place too."""
        stops = self._stops()
        order = {key: number for number, key in enumerate(self._facts)}
        fact = self._facts.get(self._selected[0])
        at = _chosen(fact, self._selected[1]) if fact is not None else None
        if self.mode == LINES and (shown := self._shown()) is not None:
            fact, found = shown
            at = found.shift if isinstance(found, LaidShift) else found
        if fact is not None:
            here = (order[fact.subtitle.key], at.start if at is not None else -1.0, at is not None and at.pairs)
        else:  # nothing is chosen, or a file with no sync shows
            files = [str(f.subtitle.item.file.path) for f in self._facts.values()]
            shown_at = self._place_of(self._screen.path)
            here = (sum(self._place_of(path) < shown_at for path in files), -1.0, False)

        def lies(stop: _Stop) -> tuple[int, float, bool]:
            return order[stop.key], stop.stretch.start, stop.stretch.pairs

        found_there = [s for s in stops if (lies(s) > here if forward else lies(s) < here)]
        return found_there[0 if forward else -1] if found_there else None

    def _place_of(self, path: str) -> int:
        return next((n for n, i in enumerate(self._workspace.items) if str(i.file.path) == path), 0)

    @Slot(bool, result=bool)
    def next_stretch(self, forward: bool) -> bool:
        """F7 and Shift+F7, Next and Previous: the next or previous stretch, into the next or previous file too."""
        stop = self._next(forward)
        if stop is None:
            return False
        self._go(stop.key, _name(stop.stretch), show=self.mode == LINES)
        return True

    @Slot(str, str)
    def show_lines(self, key: str, row: str) -> None:
        """Show lines: Lines on the row's first line."""
        self._mode = LINES
        self._go(key, row, show=True)

    def _go(self, key: str, row: str, *, show: bool) -> None:
        fact = self._facts.get(key)
        if fact is None:
            return
        self._selected, self._note = (key, "" if row == _WHOLE else row), ""
        subtitle = fact.subtitle
        self._screen.show_file(str(subtitle.item.file.path), subtitle.which)
        if show and (span := self.tinted()) is not None:
            self._screen.show_line_at(*span)

    # Choosing

    @Slot(str)
    def pick(self, mode: str) -> None:
        self._mode, self._note = mode, ""
        self._screen.show_again()

    @Slot(str, str)
    def select(self, key: str, row: str) -> None:
        """Choose a stretch, which shows its strip, or choose it no longer."""
        self._selected = ("", "") if self._selected == (key, row) else (key, row)
        self.forget()

    @Slot(str)
    def open_file(self, path: str) -> None:
        """Show, from Preview: the Sync view of that file."""
        self._screen.open(path)
        self.pick(SYNC)

    @Slot()
    def open_job(self) -> None:
        """Review sync, from Jobs: the place that holds the finished job's files that need review."""
        files = [str(p) for p in self.job_files()]
        if not files:
            return
        self._screen.open(files[0])
        within = [i for i in self._workspace.items if str(i.file.path) in files]
        if len(within) > 1:
            seasons = {i.identity.season if isinstance(i.identity, Episode) else None for i in within}
            season = seasons.pop() if len(seasons) == 1 else None
            several = len({i.identity.season for i in self._workspace.items if isinstance(i.identity, Episode)}) > 1
            self._screen.pick_place(f"s{season}" if season is not None and several else "")
        self.pick(SYNC)

    def to_lines(self) -> None:
        """The screen was opened on a file's lines."""
        self._mode = LINES

    # Shifting and accepting

    def _chosen_file(self, here: Sequence[_Fact]) -> list[_Fact]:
        """The file the menus' first entry acts on: the chosen stretch's, else the one whose lines show, else the
        first that is listed."""
        paths = [str(f.subtitle.item.file.path) for f in here if f.subtitle.key == self._selected[0] and f.state.listed]
        shown = self._screen.path
        paths += [shown] if any(str(f.subtitle.item.file.path) == shown and f.state.listed for f in here) else []
        paths += [str(f.subtitle.item.file.path) for f in here if f.state.listed]
        return [f for f in here if paths and str(f.subtitle.item.file.path) == paths[0]]

    def _free(self, fact: _Fact | None) -> bool:
        return fact is not None and not fact.busy and not self._workspace.locked

    def _set(self, fact: _Fact, shifts: Sequence[Shift]) -> bool:
        """Keep the shifts of a file, its edits moved with their lines."""
        layer = self._workspace.batches.edits
        held = layer.of(fact.subtitle.key)
        if held.shifts != fact.held.shifts:
            return False  # changed since it was read, as by a second click: what shows is a step behind
        return layer.set(fact.subtitle.key, with_file_shifts(held, fact.state, shifts, fact.subtitle.finished))

    @Slot(str, str)
    def act(self, key: str, row: str) -> None:
        """A row's button: Shift, Undo, or Drop for a shift that is not applied."""
        fact = self._facts.get(key)
        found = _chosen(fact, row) if fact is not None else None
        if fact is None or found is None or not self._free(fact):
            return
        self._note = ""
        if isinstance(found, Stretch):
            shifts = shift_all(fact.state, found)
            chosen = f"shift:{len(shifts) - 1}"
        else:
            shifts = [s.shift for s in fact.state.shifts if s.shift is not found]
            chosen = ""
        if self._set(fact, shifts):
            if self._selected[0] == key:
                self._selected = (key, chosen if self._selected[1] == row else "")
            self._screen.changed_by_sync()

    @Slot()
    def shift_shown(self) -> None:
        """The bar's Shift."""
        shown = self._shown()
        if shown is not None and isinstance(shown[1], Stretch):
            self._selected = (shown[0].subtitle.key, _name(shown[1]))
            self.act(*self._selected)

    @Slot(bool)
    def shift_every(self, place: bool) -> None:
        """Shift every stretch that can be, in the chosen file or in the selected place, and say what was done."""
        here = self._here()
        chosen = [f for f in (here if place else self._chosen_file(here)) if self._free(f)]
        done = [f for f in chosen if f.can and self._set(f, shift_all(f.state))]
        far = sum(not s.measured for f in chosen for s in f.state.stretches)
        said = []
        if done:
            stretches = tr_plural("review.sync.stretches", sum(f.can for f in done))
            files = tr_plural(f"review.sync.files.{self._kind()}", _files(done))
            said.append(tr("review.sync.shifted_note", stretches=stretches, files=files))
        said += [tr_plural("review.sync.far_note", far)] if far else []
        self._note, self._selected = " ".join(said), ("", "")
        if done:
            self._screen.changed_by_sync()
        else:
            self.forget()

    @Slot(str)
    def accept(self, key: str) -> None:
        """Accept the sync: taken as it is."""
        self._accept([f for f in self._facts.values() if f.subtitle.key == key])

    @Slot(bool)
    def accept_every(self, place: bool) -> None:
        here = self._here()
        self._accept(here if place else self._chosen_file(here))

    def _accept(self, facts: Sequence[_Fact]) -> None:
        store = self._screen.store()
        taken = [
            f
            for f in facts
            if self._free(f) and f.state.report.needs_look and store.accept_sync(f.subtitle.plan, f.subtitle.finished)
        ]
        if taken:
            self._note = ""
            # What shows follows at once; the reading that follows says the same.
            for fact in taken:
                state = replace(fact.state, report=replace(fact.state.report, accepted=True), stretches=())
                self._facts[fact.subtitle.key] = replace(fact, state=state, can=0)
            self._screen.show_again()
            self.settled.emit()


def relaid(subtitle: Subtitle, shifts: Sequence[Shift]) -> Subtitle:
    """The subtitle with the stretches of its sync shifted as they are now, before the place is planned again."""
    return replace(subtitle, finished=with_shifts(subtitle.finished, shifts))


def file_title(item: MediaItem) -> str:
    media = item.identity
    if isinstance(media, Episode):
        return episode_name(media)
    if isinstance(media, Movie):
        return movie_name(media)
    return item.file.path.stem


def _files(facts: Any) -> int:
    return len({f.subtitle.item.file.path for f in facts})


def _name(stretch: Stretch) -> str:
    return f"{'pairs' if stretch.pairs else 'speech'}:{stretch.start}"


def _chosen(fact: _Fact, row: str) -> Stretch | Shift | None:
    """The stretch or the shift a row of the fact's card stands for."""
    if row.startswith("shift:"):
        number = int(row.removeprefix("shift:"))
        return fact.state.shifts[number].shift if number < len(fact.state.shifts) else None
    return next((s for s in fact.state.stretches if _name(s) == row), None)


def _signed(seconds: float) -> str:
    return f"{seconds:+.1f}".replace("-", "\N{MINUS SIGN}")


def _off(stretch: Stretch) -> str:
    """ "1.2 s early": lines to be moved later lie early."""
    if not stretch.measured:
        return tr("review.sync.off_or_more", off=f"{abs(stretch.by):.0f}")
    return tr("review.sync.early" if stretch.by > 0 else "review.sync.late", off=f"{abs(stretch.by):.1f}")


def _shift_text(stretch: Stretch) -> str:
    return tr("review.sync.shift_by", by=_signed(stretch.by)) if stretch.can_shift else tr("review.sync.shift_off")


def _blocks(spans: Sequence[Cue] | Sequence[tuple[float, float]], start: float, end: float) -> list[list[float]]:
    """Where each span lies between two times, as its left edge and width in parts of the whole."""
    found = []
    for span in spans:
        first, last = (span.start, span.end) if isinstance(span, Cue) else span
        first, last = max(first, start), min(last, end)
        if last > first:
            found.append([(first - start) / (end - start), (last - first) / (end - start)])
    return found
