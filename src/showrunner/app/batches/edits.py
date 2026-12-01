"""The edit layer: the user's work on each finished subtitle, kept with the workspace and never pruned.

A finished subtitle is named by what it is made of (`ResultStore.subtitle_key`): the video, where it comes from, its
language, its paired file or track. For each it holds the edits laid over the steps' last result and the cleanup changes
declined, which its clean step reads. The kept step results stay caches; nothing here points into them.

Undo and redo hold every change of a subtitle's layer while the app runs, whichever view made it; Revert works on the
layer itself, so it outlives them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from showrunner.core.cue import Cue
from showrunner.stages.subtitles.edits import Anchor, Decline, Edit


@dataclass(frozen=True, slots=True)
class FileEdits:
    edits: tuple[Edit, ...] = ()
    declines: frozenset[Decline] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.edits or self.declines)


@dataclass(slots=True)
class _History:
    undo: list[FileEdits] = field(default_factory=list)
    redo: list[FileEdits] = field(default_factory=list)


class EditLayer:
    def __init__(self) -> None:
        self.files: dict[str, FileEdits] = {}
        self._history: dict[str, _History] = {}  # while the app runs only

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
        return self.set(key, FileEdits(tuple(edits), self.of(key).declines))

    def decline(self, key: str, decline: Decline, declined: bool = True) -> bool:
        """Decline a cleanup change, or take the decline back (accept, the default)."""
        held = self.of(key).declines
        return self.set(key, FileEdits(self.of(key).edits, held | {decline} if declined else held - {decline}))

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
                "edits": [
                    {"anchors": [_anchor_json(a) for a in edit.anchors], "lines": [_cue_json(c) for c in edit.lines]}
                    for edit in held.edits
                ],
                "declines": [[d.rule, d.text] for d in sorted(held.declines)],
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
                except (IndexError, KeyError, TypeError, ValueError):
                    continue
                if anchors:
                    edits.append(Edit(anchors, lines))
            declines = frozenset(
                Decline(d[0], d[1])
                for d in entry.get("declines") or ()
                if isinstance(d, list) and len(d) == 2 and all(isinstance(v, str) for v in d)
            )
            layer._put(key, FileEdits(tuple(edits), declines))
        return layer


def _anchor_json(anchor: Anchor) -> list[object]:
    return [anchor.start, anchor.end, anchor.text]


def _cue_json(cue: Cue) -> list[object]:
    return [cue.start, cue.end, cue.text, cue.style]
