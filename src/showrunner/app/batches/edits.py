"""The edit layer: the user's work on each finished subtitle, kept with the workspace and never pruned.

A finished subtitle is named by what it is made of (`ResultStore.subtitle_key`): the video, where it comes from, its
language, its paired file or track. For each it holds the edits laid over the steps' last result, the cleanup changes
declined, which its clean step reads, the translated lines marked to translate again, the rounds of marked lines sent
back, each an again step of its plan, and the shifted stretches of its sync, which its shift step lays. The kept step
results stay caches; nothing here points into them.

Undo and redo hold every change of a subtitle's layer while the app runs, whichever view made it; Revert works on the
layer itself, so it outlives them.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field, replace
from typing import Any

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.edits import Anchor, Decline, Edit, MovedEdit
from showrunner.stages.subtitles.plan import Round
from showrunner.stages.subtitles.shifts import Shift


@dataclass(frozen=True, slots=True)
class FileEdits:
    edits: tuple[Edit, ...] = ()
    declines: frozenset[Decline] = frozenset()
    marks: frozenset[Anchor] = frozenset()  # lines as the steps made them, marked to translate again
    rounds: tuple[Round, ...] = ()  # the marked lines of each Send back, in order
    shifts: tuple[Shift, ...] = ()  # the stretches of the sync shifted, in the order they were

    def __bool__(self) -> bool:
        return bool(self.edits or self.declines or self.marks or self.rounds or self.shifts)


@dataclass(slots=True)
class _History:
    undo: list[FileEdits] = field(default_factory=list)
    redo: list[FileEdits] = field(default_factory=list)


class EditLayer:
    def __init__(self) -> None:
        self.files: dict[str, FileEdits] = {}
        self._history: dict[str, _History] = {}  # while the app runs only
        # Translated lines accepted as they are, which then show no ✓ and ✕; accepting is the default, so nothing
        # is kept of it but this, while the app runs.
        self.accepted: dict[str, set[Anchor]] = {}

    def of(self, key: str) -> FileEdits:
        return self.files.get(key, FileEdits())

    def set(self, key: str, edits: FileEdits) -> bool:
        """Replace the subtitle's layer, kept for undo; False when nothing changes."""
        before = self.of(key)
        if edits == before:
            return False
        history = self._history.setdefault(key, _History())
        history.undo.append(before)
        history.redo.clear()
        self._put(key, edits)
        return True

    def set_edits(self, key: str, edits: tuple[Edit, ...] | list[Edit]) -> bool:
        return self.set(key, replace(self.of(key), edits=tuple(edits)))

    def decline(self, key: str, decline: Decline, declined: bool = True) -> bool:
        """Decline a cleanup change, or take the decline back (accept, the default)."""
        held = self.of(key).declines
        return self.set(key, replace(self.of(key), declines=held | {decline} if declined else held - {decline}))

    def mark(self, key: str, anchors: Collection[Anchor], marked: bool = True) -> bool:
        """Mark lines to translate again, or take the mark back."""
        held = self.of(key).marks
        return self.set(key, replace(self.of(key), marks=held | set(anchors) if marked else held - set(anchors)))

    def send(self, key: str, lines: Round) -> None:
        """A round sent back: its lines become an again step and every mark goes. Not undone with the line actions,
        since the job already runs it: the history of the subtitle starts again here."""
        held = self.of(key)
        self._put(key, replace(held, marks=frozenset(), rounds=(*held.rounds, lines)))
        self._history.pop(key, None)

    def can_undo(self, key: str) -> bool:
        return bool(self._history.get(key, _History()).undo)

    def can_redo(self, key: str) -> bool:
        return bool(self._history.get(key, _History()).redo)

    def undo(self, key: str) -> bool:
        history = self._history.get(key)
        if history is None or not history.undo:
            return False
        history.redo.append(self.of(key))
        self._put(key, history.undo.pop())
        return True

    def redo(self, key: str) -> bool:
        history = self._history.get(key)
        if history is None or not history.redo:
            return False
        history.undo.append(self.of(key))
        self._put(key, history.redo.pop())
        return True

    def _put(self, key: str, edits: FileEdits) -> None:
        if edits:
            self.files[key] = edits
        else:
            self.files.pop(key, None)

    def to_json(self) -> list[dict[str, Any]]:
        return [
            {
                "subtitle": key,
                "edits": [_edit_json(edit) for edit in held.edits],
                "declines": [[d.rule, d.text] for d in sorted(held.declines)],
                "marks": [_anchor_json(a) for a in sorted(held.marks, key=_anchor_json)],
                "rounds": [[_anchor_json(a) for a in lines] for lines in held.rounds],
                "shifts": [[s.start, s.end, s.by, s.pairs, s.runs] for s in held.shifts],
            }
            for key, held in sorted(self.files.items())
        ]

    @classmethod
    def from_json(cls, data: Any) -> EditLayer:
        """Forgiving: an entry that cannot be read is skipped, the rest of its subtitle kept."""
        layer = cls()
        for entry in data if isinstance(data, list) else ():
            if not isinstance(entry, dict) or not isinstance(key := entry.get("subtitle"), str) or not key:
                continue
            edits = []
            for edit in entry.get("edits") or ():
                try:
                    anchors = tuple(Anchor(float(a[0]), float(a[1]), str(a[2])) for a in edit["anchors"])
                    lines = tuple(Cue(float(c[0]), float(c[1]), str(c[2]), str(c[3])) for c in edit["lines"])
                    moved = float(edit.get("moved", 0.0))
                except (IndexError, KeyError, TypeError, ValueError):
                    continue
                if anchors:
                    edits.append(MovedEdit(anchors, lines, moved) if moved else Edit(anchors, lines))
            declines = frozenset(
                Decline(d[0], d[1])
                for d in entry.get("declines") or ()
                if isinstance(d, list) and len(d) == 2 and all(isinstance(v, str) for v in d)
            )
            marks = frozenset(found for a in entry.get("marks") or () if (found := _anchor(a)) is not None)
            rounds = tuple(
                lines
                for r in entry.get("rounds") or ()
                if isinstance(r, list) and (lines := tuple(a for a in map(_anchor, r) if a is not None))
            )
            shifts = tuple(found for s in entry.get("shifts") or () if (found := _shift(s)) is not None)
            layer._put(key, FileEdits(tuple(edits), declines, marks, rounds, shifts))
        return layer


def _edit_json(edit: Edit) -> dict[str, object]:
    found: dict[str, object] = {
        "anchors": [_anchor_json(a) for a in edit.anchors],
        "lines": [_cue_json(c) for c in edit.lines],
    }
    return {**found, "moved": edit.moved} if isinstance(edit, MovedEdit) else found


def _shift(data: Any) -> Shift | None:
    try:
        runs = tuple(tuple(float(start) for start in run) for run in data[4])
        return Shift(float(data[0]), float(data[1]), float(data[2]), bool(data[3]), runs) if any(runs) else None
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def _anchor_json(anchor: Anchor) -> list[object]:
    return [anchor.start, anchor.end, anchor.text]


def _anchor(data: Any) -> Anchor | None:
    try:
        return Anchor(float(data[0]), float(data[1]), str(data[2]))
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def _cue_json(cue: Cue) -> list[object]:
    return [cue.start, cue.end, cue.text, cue.style]
