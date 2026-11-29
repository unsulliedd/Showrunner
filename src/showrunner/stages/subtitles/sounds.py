"""Sound descriptions: the cues of a subtitle for the deaf and hard of hearing that say a sound rather than words, such
as "[laughter]" or "♪". A fixed rule rather than the place's cleanup sets, so the rules a user writes for the finished
text do not change what a sync engine or re-split sees.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from showrunner.core.cue import Cue

_MARKUP = re.compile(r"<[^>]*>|\{[^}]*\}")
_DESCRIPTION = re.compile(r"\[[^\]]*\]|\([^)]*\)")
_MARK = re.compile(r"[\[(♪♫#]")
# What may stand beside the descriptions in a sound-only cue: music marks, speaker dashes, punctuation and space.
_BESIDE = re.compile(r"[♪♫#\s\-–—.,!?…]")  # noqa: RUF001


def sound_only(text: str) -> bool:
    """Whether the whole text is bracketed or parenthesised descriptions and music marks, with no word said."""
    plain = _MARKUP.sub("", text)
    return bool(_MARK.search(plain)) and not _BESIDE.sub("", _DESCRIPTION.sub("", plain))


def without_sounds(cues: Sequence[Cue]) -> list[Cue]:
    """The cues that hold words."""
    return [cue for cue in cues if not sound_only(cue.text)]
