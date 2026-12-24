"""Apply: a current preview becomes a stored job, and the job runs one step at a time. The same run resumes a job
that was interrupted."""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from showrunner.app.jobs.groups import ChangeGroup
from showrunner.app.jobs.hashing import stamp
from showrunner.app.jobs.preview import Preview
from showrunner.app.jobs.stages import (
    SOURCE_GONE,
    PlanState,
    Recovery,
    Stage,
    StagePlan,
    StepResult,
    SubtitlesStage,
    renamed_to,
)
from showrunner.app.jobs.store import FINAL, JobStore, StepState, StoredJob, StoredStep
from showrunner.app.profiles.profile import Profile
from showrunner.core.media import MediaFile
from showrunner.stages.mux import MuxPlan
from showrunner.stages.subtitles import SubtitlePlan
from showrunner.stages.subtitles.plan import asks_approval
from showrunner.tools.process import ProcessCancelledError

Progress = Callable[[int, int], None]  # steps finished, steps in the job
# The file and stage of the running step, and the fraction of it done; for a step that takes long, a remux.
StepProgress = Callable[[Path, str, float], None]
Read = Callable[[Path], MediaFile]  # reads a file's tracks again, as the library load does
# Told of each step as it starts running and as it ends, with what the step gave; for a view of the job.
StepChanged = Callable[["StepRecord"], None]


class StalePreviewError(Exception):
    """The options, the stages, the blocked stages or the groups left out changed since the preview."""


@dataclass(frozen=True, slots=True)
class StepRecord:
    position: int
    path: Path
    stage: str
    state: StepState
    message: str = ""
    # The stage's own result (`ApplyResult` for Metadata) for a step run by this call; None otherwise, since only
    # the state and the message are stored.
    detail: object = None
    written: Path | None = None  # the file's new path, when the step gave it one


@dataclass(frozen=True, slots=True)
class JobResult:
    steps: tuple[StepRecord, ...]
    cancelled: bool = False
    paused: bool = False  # stopped between two steps by `pause`; the rest waits for the next run


def create_job(
    store: JobStore,
    preview: Preview,
    profile: Profile | Mapping[Path, Profile],
    stages: Sequence[Stage],
    *,
    blocked: Collection[str] = (),
    left_out: Collection[ChangeGroup] = (),
    left_out_files: Collection[Path] = (),
) -> int:
    """Store one step per plan that writes, in file order and then pipeline order, for every file but those in
    `left_out_files`. `profile` (one, or one per file by path, see `Preview.is_current`), `stages`, `blocked` and
    `left_out` are the current ones; a preview made with others raises `StalePreviewError`. A file's plans do not
    depend on which files are left out, so leaving one out or putting it back needs no new preview."""
    if not preview.is_current(profile, stages, blocked, left_out):
        raise StalePreviewError("the options changed since the preview")
    out = set(left_out_files)
    steps = [
        (f.item, f.stamp, plan, f.options_key)
        for f in preview.files
        if f.stamp is not None and f.item.file.path not in out
        for plan in f.writes
    ]
    used = {key: preview.profiles[key] for *_, key in steps} or preview.profiles
    return store.create(preview.options_key, used, steps)


def run_job(
    store: JobStore,
    job_id: int,
    stages: Sequence[Stage],
    *,
    read: Read,
    progress: Progress | None = None,
    step_progress: StepProgress | None = None,
    cancel: threading.Event | None = None,
    step_changed: StepChanged | None = None,
    pause: threading.Event | None = None,
) -> JobResult:
    """Run every step that has not finished; `pause` stops the run before the next step and, unlike `cancel`, lets
    the running one end. A file whose stamp differs from the preview is not written. A step
    that was running when the app stopped is first given to its stage's `resume`; by default it is checked
    against the file read again: done when the file already shows it, run again when the file is as it was
    planned, stale otherwise. A file whose mux still needs a kept result that is gone has its subtitles made again
    first; where the place asks for approval, it then waits for it again."""
    job = store.load(job_id)
    by_id = {stage.id: stage for stage in stages}
    states = {step.position: (step.state, step.message) for step in job.steps}
    details: dict[int, object] = {}
    written: dict[int, Path] = {
        step.position: moved
        for step in job.steps
        if step.state is StepState.DONE and (moved := renamed_to(step.plan)) is not None
    }
    cancelled = paused = False
    subtitles = next((stage for stage in stages if isinstance(stage, SubtitlesStage)), None)
    if subtitles is not None:
        subtitles.results.prune(needed=_needed(job, subtitles))

    def record(step: StoredStep, state: StepState, message: str = "") -> None:
        store.set_state(job_id, step.position, state, message)
        states[step.position] = (state, message)

    def finished(result: StepResult) -> tuple[StepState, str, StepResult]:
        if result.held:
            return StepState.HELD, result.message, result
        return StepState.DONE if result.ok else StepState.FAILED, result.message, result

    def attempt(step: StoredStep) -> tuple[StepState, str, StepResult | None]:
        earlier = [states[s.position][0] for s in job.steps if s.path == step.path and s.position < step.position]
        # The file waits for approval: its later steps wait with it rather than being skipped.
        if StepState.HELD in earlier:
            return StepState.HELD, "", None
        if any(state is not StepState.DONE for state in earlier):
            return StepState.SKIPPED, "", None
        stage = by_id.get(step.plan.stage)
        if stage is None:
            return StepState.FAILED, f"stage {step.plan.stage!r} is not available", None
        verdict: StepState | None = None
        message = ""
        if step.state is StepState.RUNNING:
            try:
                resumed = stage.resume(step.plan, step.stamp, cancel)
            except ProcessCancelledError:
                raise
            except Exception as error:  # a file that cannot be settled fails alone, as in apply
                return StepState.FAILED, str(error) or type(error).__name__, None
            if resumed.recovery is Recovery.SETTLED:
                return finished(resumed.result) if resumed.result is not None else (StepState.STALE, "", None)
            if resumed.recovery is Recovery.STALE:
                return StepState.STALE, "", None
            if resumed.recovery is Recovery.RECHECK:
                verdict, message = _recheck(step, stage, job.profile_of(step), read)
        elif not earlier:
            # Only the file's first step can compare stamps: each step that writes changes them.
            verdict, message = _check_stamp(step)
        if verdict is not None:
            return verdict, message, None
        if any(not path.is_file() for path in _contents(step.plan)):
            made = make_again(step)
            if made is not StepState.DONE:
                return StepState.HELD if made is StepState.HELD else StepState.SKIPPED, "", None
        return carry_out(step, stage)

    def carry_out(step: StoredStep, stage: Stage) -> tuple[StepState, str, StepResult | None]:
        plan = step.plan
        if stage is subtitles and (asking := _asking_again(step, subtitles, job.profile_of(step))) is not None:
            plan = asking
            store.set_plan(job_id, step.position, plan)
        # The message stays while the step runs: a step sent back says so until it ends.
        record(step, StepState.RUNNING, step.message)
        if step_changed is not None:
            step_changed(StepRecord(step.position, step.path, step.plan.stage, StepState.RUNNING))
        report = None if step_progress is None else lambda fraction: step_progress(step.path, step.plan.stage, fraction)
        try:
            result = stage.apply(plan, cancel, report)
        except ProcessCancelledError:
            raise
        except Exception as error:  # one file's failure never stops the batch
            return StepState.FAILED, str(error) or type(error).__name__, None
        return finished(result)

    def make_again(step: StoredStep) -> StepState:
        """Run the file's finished subtitle step again, since `step` takes a result of it that is gone."""
        earlier = next(
            (s for s in job.steps[: step.position] if s.path == step.path and s.plan.stage == "subtitles"), None
        )
        if earlier is None or subtitles is None:
            return StepState.DONE  # nothing can make it: the step itself says what it lacks
        state, message = _check_stamp(earlier)
        result: StepResult | None = None
        if state is None and (gone := _source_gone(earlier.plan)):
            state, message = StepState.FAILED, f"{SOURCE_GONE}: {gone}"
        if state is None:
            state, message, result = carry_out(earlier, subtitles)
        end(earlier, state, message, result)
        return state

    def end(step: StoredStep, state: StepState, message: str, result: StepResult | None) -> None:
        if result is not None:
            details[step.position] = result.detail
            if result.moved_to is not None:
                written[step.position] = result.moved_to
        record(step, state, message)
        if step_changed is not None:
            ended = (details.get(step.position), written.get(step.position))
            step_changed(StepRecord(step.position, step.path, step.plan.stage, state, message, *ended))

    for step in job.steps:
        # A file that waits for approval goes on only once it is approved, which makes its steps pending again.
        if step.state in FINAL or step.state is StepState.HELD:
            continue
        if cancel is not None and cancel.is_set():
            cancelled = True
            break
        if pause is not None and pause.is_set():
            paused = True
            break
        try:
            state, message, result = attempt(step)
        except ProcessCancelledError:
            cancelled = True  # the step keeps its state, so a resume checks what it wrote
            break
        end(step, state, message, result)
        if progress is not None:
            progress(sum(state in FINAL for state, _ in states.values()), len(job.steps))

    records = tuple(
        StepRecord(
            s.position, s.path, s.plan.stage, *states[s.position], details.get(s.position), written.get(s.position)
        )
        for s in job.steps
    )
    return JobResult(records, cancelled, paused)


def _contents(plan: StagePlan) -> list[Path]:
    """The kept results a remux takes its finished subtitles from; none for another step."""
    mux = plan.plan
    return [track.content for track in mux.tracks if track.content is not None] if isinstance(mux, MuxPlan) else []


def _needed(job: StoredJob, subtitles: SubtitlesStage) -> set[Path]:
    """The result folders the steps of the job that are not done yet take their work from, a failed one's too: it can
    be tried again."""
    needed: set[Path] = set()
    for step in job.steps:
        if step.state is StepState.DONE:
            continue
        needed |= {path.parent for path in _contents(step.plan)}
        if isinstance(work := step.plan.plan, SubtitlePlan):
            needed |= subtitles.folders(work)
    return needed


def _asking_again(step: StoredStep, subtitles: SubtitlesStage, profile: Profile) -> StagePlan | None:
    """The plan of an approved file with its wait back, where a result it was approved with is gone: made again, its
    lines can differ from the ones the user saw. None where the plan runs as it is."""
    work = step.plan.plan
    if not isinstance(work, SubtitlePlan) or work.waits:
        return None
    approval = profile.for_stage("subtitles").approval
    asking = tuple(replace(f, waits=asks_approval(f.source, approval)) for f in work.finished)
    if not any(f.waits for f in asking) or subtitles.complete(work):
        return None
    return replace(step.plan, plan=replace(work, finished=asking))


def _source_gone(plan: StagePlan) -> str:
    """The name of a subtitle file the plan's work is made of that is no longer there; empty where all are."""
    work = plan.plan
    if not isinstance(work, SubtitlePlan):
        return ""
    files = [finished.paired for finished in work.finished]
    files.append(work.reference.paired if work.reference is not None else None)
    return next((file.path.name for file in files if file is not None and not file.path.is_file()), "")


def _check_stamp(step: StoredStep) -> tuple[StepState | None, str]:
    try:
        current = stamp(step.path)
    except OSError as error:
        return StepState.STALE, str(error)
    return (None, "") if current == step.stamp else (StepState.STALE, "")


def _recheck(step: StoredStep, stage: Stage, profile: Profile, read: Read) -> tuple[StepState | None, str]:
    try:
        file = read(step.path)
    except ProcessCancelledError:
        raise
    except Exception as error:  # the file cannot be checked, so it is not written
        return StepState.FAILED, str(error) or type(error).__name__
    fresh = stage.plan(replace(step.item, file=file), profile)
    if fresh.state is PlanState.UNCHANGED:
        return StepState.DONE, ""
    return (None, "") if fresh == step.plan else (StepState.STALE, "")
