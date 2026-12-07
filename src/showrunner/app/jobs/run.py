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
from showrunner.app.jobs.stages import PlanState, Recovery, Stage, StepResult, renamed_to
from showrunner.app.jobs.store import FINAL, JobStore, StepState, StoredStep
from showrunner.app.profiles.profile import Profile
from showrunner.core.media import MediaFile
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
    planned, stale otherwise."""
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
        # The message stays while the step runs: a step sent back says so until it ends.
        record(step, StepState.RUNNING, step.message)
        if step_changed is not None:
            step_changed(StepRecord(step.position, step.path, step.plan.stage, StepState.RUNNING))
        report = None if step_progress is None else lambda fraction: step_progress(step.path, step.plan.stage, fraction)
        try:
            result = stage.apply(step.plan, cancel, report)
        except ProcessCancelledError:
            raise
        except Exception as error:  # one file's failure never stops the batch
            return StepState.FAILED, str(error) or type(error).__name__, None
        return finished(result)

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
        if result is not None:
            details[step.position] = result.detail
            if result.moved_to is not None:
                written[step.position] = result.moved_to
        record(step, state, message)
        if step_changed is not None:
            ended = (details.get(step.position), written.get(step.position))
            step_changed(StepRecord(step.position, step.path, step.plan.stage, state, message, *ended))
        if all(states[s.position][0] is StepState.DONE for s in job.steps if s.path == step.path):
            moved = [written[s.position] for s in job.steps if s.path == step.path and s.position in written]
            _mark_finished(store, step.options_key, moved[-1] if moved else step.path)
        if progress is not None:
            progress(sum(state in FINAL for state, _ in states.values()), len(job.steps))

    records = tuple(
        StepRecord(
            s.position, s.path, s.plan.stage, *states[s.position], details.get(s.position), written.get(s.position)
        )
        for s in job.steps
    )
    return JobResult(records, cancelled, paused)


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


def _mark_finished(store: JobStore, options_key: str, path: Path) -> None:
    try:
        after = stamp(path)
    except OSError:
        return  # moved away already; it is only not recognized later
    store.mark_finished(after.content_hash, options_key)
