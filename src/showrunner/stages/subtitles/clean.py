"""The cleanup engine: the rules of the chosen sets applied to the cues of a subtitle, and the OCR fixes for the text a
picture subtitle was read into."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.stages.subtitles.edits import Decline
from showrunner.stages.subtitles.plan import declines_of
from showrunner.stages.subtitles.work import Runner, StepWork
from showrunner.tools.cleanit import CueResult, RuleBook, clean_cues, kept_cues


def clean_runner(book: Callable[[], RuleBook]) -> Runner:
    """The runner of the clean step. `book` is asked for the rule sets at each run, so it reads what the files hold
    then. A cleaning is a matter of milliseconds, so it is not interrupted by a cancel; the job stops before its next
    step."""

    def run(work: StepWork, cancel: threading.Event | None) -> None:
        if work.source is None:
            raise ValueError("cleaning needs the subtitle it works on")
        compiled = book().compile(work.step.sets, work.language)
        results = clean_cues(read_cues(work.source, work.language), compiled)
        cues = kept_cues(keep_declined(results, declines_of(work.step)))
        write_cues(work.output, cues, like=work.source, language=work.language)

    return run


def keep_declined(results: Sequence[CueResult], declines: frozenset[Decline]) -> list[CueResult]:
    """The results with each declined change undone: a line a declined rule dropped or changed keeps its text. A
    decline names its line by the text before cleanup, since the times are not yet synced."""
    if not declines:
        return list(results)
    return [
        CueResult(r.cue, r.cue.text) if any(Decline(rule, r.cue.text) in declines for rule in r.rules) else r
        for r in results
    ]


def fix_ocr(cues: Sequence[Cue], language: Language | None, book: RuleBook) -> list[Cue]:
    """The cues of a picture subtitle after the OCR fixes: cleanit's set for the language and the user's additions.
    They are always applied to text read by OCR, whatever sets a place chooses."""
    return kept_cues(clean_cues(cues, book.ocr(language)))
