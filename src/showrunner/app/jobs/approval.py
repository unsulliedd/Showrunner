"""Files that wait for approval, and what the Review screen does with one: approve it, send lines back to be translated
again, or mux it without one of its subtitles. Each changes the stored job, so a restart finds the file as it was left.

A file waits once its subtitle step has made the subtitles (`StepState.HELD`); its later steps wait with it. The job
holds the subtitles as they were planned, so each change lays the user's work over them again (`with_edits`): the edit
layer's edits and declines, and one again step per round sent back. The new file's tracks named the subtitles as laid
when the job was stored; they are pointed at the subtitles as now laid, so the mux writes what the screen shows.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from showrunner.app.jobs.results import ResultStore, subtitle_key
from showrunner.app.jobs.store import JobStore, StepState, StoredJob, StoredStep, UnresumableJobError
from showrunner.stages.mux import MuxPlan
from showrunner.stages.subtitles import FinishedSubtitle, Source, SubtitlePlan
from showrunner.stages.subtitles.plan import EditsOf, with_edits

# The message of a waiting file's subtitle step made again while it is still to end: "sent-back: <lines>", the lines
# sent back to be translated again; 0 where the file's cleanup changed (a decline) and its steps run again.
SENT_BACK = "sent-back"
_SUBTITLES = "subtitles"


@dataclass(frozen=True, slots=True)
class Waiting:
    """A file that waits for approval, as its job holds it."""

    job: int
    position: int  # of its subtitle step
    plan: SubtitlePlan
    sending: int = 0  # lines being translated again
    busy: bool = False  # its subtitles are being made again; it waits for the user once they are

    @property
    def path(self) -> Path:
        return self.plan.video


def waiting(store: JobStore) -> list[Waiting]:
    """Every file that waits for approval, or whose lines are being translated again, oldest job first. A job this
    version cannot read is left out: it can only be removed."""
    found = []
    for job_id in store.holding(SENT_BACK):
        try:
            job = store.load(job_id)
        except (KeyError, UnresumableJobError):
            continue
        for step in job.steps:
            work = step.plan.plan
            if step.plan.stage != _SUBTITLES or not isinstance(work, SubtitlePlan) or not work.waits:
                continue
            kind, _, lines = step.message.partition(": ")
            if step.state is StepState.HELD:
                found.append(Waiting(job_id, step.position, work))
            elif kind == SENT_BACK and step.state in (StepState.PENDING, StepState.RUNNING):
                found.append(Waiting(job_id, step.position, work, int(lines) if lines.isdigit() else 0, busy=True))
    return found


def approve(store: JobStore, results: ResultStore, file: Waiting, edits_of: EditsOf) -> bool:
    """The file goes on: its subtitles as laid now, without the wait, and its later steps to run. Where the user's work
    changed a step (a cleanup change declined) or a result is no longer kept, the subtitles are made again first and
    the file waits once more, so the mux never takes lines the screen did not show; False then."""
    if not _same_steps(results, file, edits_of):
        _relay(store, results, file, edits_of, waits=True)
        store.set_state(file.job, file.position, StepState.PENDING, f"{SENT_BACK}: 0")
        return False
    _relay(store, results, file, edits_of, waits=False)
    _release(store, store.load(file.job), file)
    return True


def without(store: JobStore, results: ResultStore, file: Waiting, key: str, edits_of: EditsOf) -> None:
    """The file goes on without the finished subtitle `key`: a track made only of it is left out of the new file, an
    embedded track keeps its text as the video has it, and a subtitle for beside the video is not written. Its lines
    and the user's work on them stay in the edit layer and the kept results."""
    _relay(store, results, file, edits_of, waits=False, drop=key)
    _release(store, store.load(file.job), file)


def send_back(store: JobStore, results: ResultStore, file: Waiting, edits_of: EditsOf, lines: int) -> None:
    """The file's subtitles as laid now, the round just sent back among them, made again while the file keeps waiting.
    `edits_of` already holds the round; `lines` is how many it sends."""
    _relay(store, results, file, edits_of, waits=True)
    store.set_state(file.job, file.position, StepState.PENDING, f"{SENT_BACK}: {lines}")


def _same_steps(results: ResultStore, file: Waiting, edits_of: EditsOf) -> bool:
    """Whether the subtitles as laid now are made of the steps the job ran, and their results are still kept."""
    for finished in file.plan.finished:
        laid = with_edits(finished, *edits_of(file.path, finished))
        if laid.steps != finished.steps or not results.final(file.plan, finished).is_file():
            return False
    return True


def _relay(
    store: JobStore, results: ResultStore, file: Waiting, edits_of: EditsOf, *, waits: bool, drop: str = ""
) -> None:
    job = store.load(file.job)
    step = job.steps[file.position]
    old = step.plan.plan
    if not isinstance(old, SubtitlePlan):
        raise TypeError(f"not a subtitle plan: {type(old).__name__}")
    kept: list[FinishedSubtitle] = []
    made_of: dict[Path, tuple[FinishedSubtitle, FinishedSubtitle | None]] = {}  # before -> (as planned, as laid now)
    for finished in old.finished:
        laid = replace(with_edits(finished, *edits_of(old.video, finished)), waits=waits and finished.waits)
        dropped = bool(drop) and subtitle_key(old.video, finished) == drop
        made_of[results.edited(old, finished, finished.edits)] = (finished, None if dropped else laid)
        if not dropped:
            kept.append(laid)
    new = replace(old, finished=tuple(kept))
    store.set_plan(file.job, file.position, replace(step.plan, plan=new))
    for other in _file_steps(job, file):
        if isinstance(mux := other.plan.plan, MuxPlan):
            store.set_plan(file.job, other.position, replace(other.plan, plan=_relinked(mux, made_of, new, results)))


def _relinked(
    mux: MuxPlan,
    made_of: dict[Path, tuple[FinishedSubtitle, FinishedSubtitle | None]],
    plan: SubtitlePlan,
    results: ResultStore,
) -> MuxPlan:
    tracks = []
    for track in mux.tracks:
        if track.content is None or track.content not in made_of:
            tracks.append(track)
            continue
        before, laid = made_of[track.content]
        if laid is not None:
            tracks.append(replace(track, content=results.edited(plan, laid, laid.edits)))
        elif before.source is Source.EMBEDDED:
            tracks.append(replace(track, content=None))
    return replace(mux, tracks=tuple(tracks))


def _file_steps(job: StoredJob, file: Waiting) -> list[StoredStep]:
    return [step for step in job.steps if step.path == file.path and step.position != file.position]


def _release(store: JobStore, job: StoredJob, file: Waiting) -> None:
    store.set_state(file.job, file.position, StepState.PENDING)
    for step in _file_steps(job, file):
        if step.state is StepState.HELD:
            store.set_state(file.job, step.position, StepState.PENDING)
