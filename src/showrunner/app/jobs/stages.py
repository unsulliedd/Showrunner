"""The shape every stage has for the job queue: plan one file, apply one plan. The stage engines stay as they are;
the classes here only adapt them."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import ClassVar, Protocol

from showrunner.app.ai import AI
from showrunner.app.jobs.hashing import FileStamp, stamp
from showrunner.app.jobs.results import ResultStore
from showrunner.app.profiles.profile import Profile
from showrunner.app.rules import RULES
from showrunner.app.storage.paths import results_dir
from showrunner.core.cue import read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import MediaItem
from showrunner.stages.metadata import MetadataPlan, MetadataRefused, apply_metadata, plan_metadata
from showrunner.stages.mux import Failure, MuxPlan, MuxRefused, MuxResult, apply_mux, plan_mux, resume_mux
from showrunner.stages.subtitles import (
    AiModels,
    ReferenceTrack,
    Source,
    Step,
    StepKind,
    SubtitlePlan,
    SyncEngine,
    checks_speech,
    plan_subtitles,
    reads_captions,
    reads_speech,
    reads_words,
)
from showrunner.stages.subtitles.beside import (
    BesideError,
    BesideFailure,
    finish_replace,
    reads_as_original,
    write_beside,
    written_before,
)
from showrunner.stages.subtitles.captions import CaptionsError, CaptionsRunner, captions_runner
from showrunner.stages.subtitles.clean import clean_runner
from showrunner.stages.subtitles.plan import AUDIO, CHANNELS, EditsOf, KeptAs
from showrunner.stages.subtitles.quality import FASTEST, SHORTEST, check
from showrunner.stages.subtitles.quality import read_report as read_quality
from showrunner.stages.subtitles.quality import report_path as quality_path
from showrunner.stages.subtitles.quality import write_report as write_quality
from showrunner.stages.subtitles.read import keep_runner, ocr_runner, read_runner
from showrunner.stages.subtitles.resplit_ai import by_phrases, resplit_runner
from showrunner.stages.subtitles.resplit_ai import read_report as read_resplit
from showrunner.stages.subtitles.starts import starts_runner
from showrunner.stages.subtitles.sync import MEANING_FAILED, holes, settle, shift_runner, sync_runner, uses_meaning
from showrunner.stages.subtitles.sync import read_report as read_sync
from showrunner.stages.subtitles.timing import timing_runner
from showrunner.stages.subtitles.translate import again_runner, read_report, translate_runner
from showrunner.stages.subtitles.words import WordsRunner, words_runner
from showrunner.stages.subtitles.work import Runner, StepWork
from showrunner.stages.tracks import PlanRefused, plan_tracks
from showrunner.tools.cleanit import OCR_EXTRA, OCR_SET, RuleBook, RuleSet
from showrunner.tools.dependencies.install import BUNDLE_RECORD
from showrunner.tools.dependencies.specs import MEANING_MODEL
from showrunner.tools.meaning import MeaningModel
from showrunner.tools.meaning import load as load_meaning
from showrunner.tools.ocr import READING, installed_languages, model_stamp
from showrunner.tools.ocr.tesseract import tesseract_code
from showrunner.tools.probe import Programs
from showrunner.tools.recycle import recycle
from showrunner.tools.silero import SileroVad
from showrunner.tools.speech import SpeechModel
from showrunner.tools.speech import load as load_speech
from showrunner.tools.sync import ENGINES, SyncAdapter
from showrunner.tools.turkish import TurkishWords
from showrunner.tools.turkish import load as load_turkish

StepProgress = Callable[[float], None]  # the fraction of the step done, from 0 to 1
# The sync engines that can run, each with whether it can work against the audio; sorted, so it can be part of a stamp.
type SyncSupport = tuple[tuple[SyncEngine, bool], ...]


class PlanState(StrEnum):
    CHANGES = "changes"
    UNCHANGED = "unchanged"
    REFUSED = "refused"  # the stage's own refusal is in `plan`
    BLOCKED = "blocked"  # the stage's options have a problem, so it was not planned for any file


@dataclass(frozen=True, slots=True)
class StagePlan:
    stage: str
    state: PlanState
    # The stage's own plan or refusal (`TrackPlan`, `MetadataRefused`, ...), for the views; None when blocked.
    plan: object = None
    # True when this stage's `apply` has something to write. A stage can have changes that another one writes:
    # the track rules decide the flags, and Metadata or a remux writes them.
    writes: bool = False
    # Only a stage that writes a new file can carry the plan out.
    needs_remux: bool = False


@dataclass(frozen=True, slots=True)
class StepResult:
    ok: bool
    message: str = ""  # what the program reported, for the log
    detail: object = None  # the stage's own result, for the views
    # The file's path after the step, when the step gave the file another one (a remux to a new name).
    moved_to: Path | None = None
    # The file waits for the user's approval before its later steps run; the step is not finished.
    held: bool = False


class Recovery(StrEnum):
    """What a stage makes of a step that was running when the app stopped."""

    # Read the file again: done when the plan comes out unchanged, run again when it is as planned.
    RECHECK = "recheck"
    REDO = "redo"  # the file is as planned; run the step again
    SETTLED = "settled"  # the stage finished or failed the step itself, see `Resumed.result`
    STALE = "stale"  # the files match no point of the step; nothing is touched


@dataclass(frozen=True, slots=True)
class Resumed:
    recovery: Recovery
    result: StepResult | None = None  # for SETTLED


class Stage(Protocol):
    """One stage of the pipeline. Its options are `profile.for_stage(id)`; it plans changes only where they ask
    for one.

    `plan` reads nothing from disk and writes nothing. `apply` is called only with a plan whose `writes` is set,
    and only from a background thread; `progress`, when given, takes the fraction done. `resume` is asked about a
    step that was running when the app stopped, with the file's stamp at preview. The fields of a stage are its
    settings for the batch (program paths, the batch's source), so its `repr` is part of the options stamp of a
    preview.
    """

    id: ClassVar[str]
    remuxes: ClassVar[bool]  # writes a new file, so it can carry out a plan that needs a remux

    def plan(self, item: MediaItem, profile: Profile) -> StagePlan: ...

    def apply(
        self, plan: StagePlan, cancel: threading.Event | None, progress: StepProgress | None = None
    ) -> StepResult: ...

    def resume(self, plan: StagePlan, before: FileStamp, cancel: threading.Event | None) -> Resumed: ...


RECHECK = Resumed(Recovery.RECHECK)
# The message of a metadata step whose edits the file does not show when read back: "missed: <missed>/<planned>".
MISSED = "missed"
# The message of a subtitle step whose engine is missing at Apply: "not-available: <phase>", the phase being a step
# kind or `reference_phase` for the reference. The plan leaves out work no engine can do, so this is said
# only when an engine went missing between the plan and the run.
NOT_AVAILABLE = "not-available"
# The message of a subtitle step made again whose subtitle file is no longer beside the video: "source-gone: <name>".
SOURCE_GONE = "source-gone"
APPROVAL = StepKind.APPROVAL.value
# The engines that need no program, by the kind of work they do; an engine registers here. The pipeline adds the ones
# that need a program it found (`reading_runners`), and its stages plan only the work these can do, so a missing engine
# leaves its subtitles out and nothing else.
# Translation and re-split with AI need no program but a server that answers, which the plans check as the `AI` kind of
# work; re-split by timing needs nothing.
RUNNERS: dict[StepKind, Runner] = {
    StepKind.KEEP: keep_runner,
    StepKind.CLEAN: clean_runner(RULES.book),
    StepKind.SHIFT: shift_runner,
    StepKind.TRANSLATE: translate_runner(lambda: AI.backend, RULES.book),
    StepKind.RESPLIT: resplit_runner(lambda: AI.backend),
    StepKind.TIMING: timing_runner,
    StepKind.AGAIN: again_runner(lambda: AI.backend, RULES.book),
}
# The Jobs phases of a file's subtitle step in the order they run; a file shows the ones its plan holds. "beside"
# writes the subtitles that go beside the video, once their work is done.
SUBTITLE_PHASES = (
    "reference",
    "ocr",
    "read",
    "starts",
    "words",
    "keep",
    "translate",
    "clean",
    "sync",
    "shift",
    "resplit",
    "timing",
    "again",
    "approval",
    "beside",
)


@dataclass(frozen=True, slots=True)
class CleanupSets:
    """The cleanup rule sets that exist, for the plans to choose from. A stage holds them like its other settings: they
    are part of the stamp of a preview through `stamp`, which names each set by its rules' fingerprint, so a rule
    that changes makes the preview out of date."""

    sets: Mapping[str, RuleSet] = field(default_factory=dict, repr=False)
    stamp: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "stamp", "|".join(f"{name}:{found.fingerprint}" for name, found in self.sets.items()))


def available(runners: Mapping[StepKind, Runner]) -> tuple[StepKind, ...]:
    """The kinds of work `runners` can do, in the order they run."""
    return tuple(kind for kind in StepKind if kind in runners)


def reference_phase(step: Step) -> str:
    """How a reference read is named in a step's message and the drawer: apart from reading a track to clean it."""
    return "ocr" if step.kind is StepKind.OCR else "reference"


def _reference_phase(reference: ReferenceTrack) -> str:
    """The phase the reference's cleaning shows under: its reading's, since it runs before anything that follows it."""
    return reference_phase(reference.step) if reference.step is not None else "reference"


def subtitle_phases(plan: SubtitlePlan) -> tuple[str, ...]:
    """The phases of a file's subtitle step: reading its reference, each kind of work its finished subtitles take,
    then the approval when the file waits for one."""
    held = {step.kind.value for finished in plan.finished for step in finished.steps}
    if plan.reference is not None and plan.reference.step is not None:
        held.add(reference_phase(plan.reference.step))
    if plan.reference is not None and plan.reference.clean is not None:
        held.add(_reference_phase(plan.reference))
    if plan.reference is not None and plan.reference.sync is not None:
        held.add(StepKind.SYNC.value)
    if reads_speech(plan.reference):
        held.add(StepKind.STARTS.value)
    if hears_track(plan):
        held.add(StepKind.WORDS.value)
    if plan.waits:
        held.add(APPROVAL)
    if plan.written:
        held.add("beside")
    return tuple(name for name in SUBTITLE_PHASES if name in held)


def hears_words(plan: SubtitlePlan) -> bool:
    """Whether the file's words may be heard: for a text reference whose starts move, where its syncs or re-splits read
    them. A file with syncs alone hears only the reference's holes, and nothing where it has none."""
    return (
        plan.reference is not None
        and plan.reference.words
        and any(step.kind in (StepKind.SYNC, StepKind.RESPLIT) for finished in plan.finished for step in finished.steps)
    )


def hears_track(plan: SubtitlePlan) -> bool:
    """Whether the whole track is heard, as a phase of its own: where a re-split starts lines on the words, as its
    place's Heard words setting says."""
    return hears_words(plan) and any(reads_words(step) for finished in plan.finished for step in finished.steps)


def _reads_captions(plan: SubtitlePlan) -> bool:
    """Whether the file's sync steps look for burned-in captions: where a text reference is checked on the speech, so
    its holes are known."""
    return reads_captions(plan.reference) and any(
        step.kind is StepKind.SYNC for finished in plan.finished for step in finished.steps
    )


@lru_cache(maxsize=8)
def _models(tesseract: Path, folder_time: int | None) -> tuple[str, ...] | None:
    found = installed_languages(tesseract)
    return None if found is None else tuple(sorted(found))


def ocr_languages(tesseract: Path | None) -> tuple[str, ...] | None:
    """The Tesseract models installed, sorted, or None where OCR is not asked for or cannot say. Kept for as long as
    the folder of the models beside the program is as it was, so adding a model is seen without a restart. The first
    call runs the program, which takes a moment."""
    if tesseract is None:
        return None
    try:
        changed = (tesseract.parent / "tessdata").stat().st_mtime_ns
    except OSError:
        changed = None
    return _models(tesseract, changed)


def reading_runners(
    mkvextract: Path | None, tesseract: Path | None, book: Callable[[], RuleBook] | None = None
) -> dict[StepKind, Runner]:
    """The engines that read a subtitle out of the video, for the programs found: a text track needs mkvextract, a
    picture track Tesseract as well. A program that is missing leaves out its engine only."""
    found: dict[StepKind, Runner] = {}
    if mkvextract is not None:
        found[StepKind.READ] = read_runner(mkvextract)
        if tesseract is not None:
            found[StepKind.OCR] = ocr_runner(mkvextract, tesseract, book or RULES.book)
    return found


def meaning_opener(folder: Path) -> Callable[[], MeaningModel]:
    """The meaning model of the bundle in `folder`, opened on first call and held by the runner that asks, so it is
    let go with the job's stages; a failure to open is raised again at every call."""
    opened: list[MeaningModel] = []
    lock = threading.Lock()

    def model() -> MeaningModel:
        with lock:
            if not opened:
                opened.append(load_meaning(folder))
            return opened[0]

    return model


def speech_opener(folder: Path) -> Callable[[], SpeechModel]:
    """The speech-to-text model of the bundle in `folder`, opened on first call and held by the runner, so it is let go
    with the job's stages; a failure to open is raised again at every call."""
    opened: list[SpeechModel] = []
    lock = threading.Lock()

    def model() -> SpeechModel:
        with lock:
            if not opened:
                opened.append(load_speech(folder))
            return opened[0]

    return model


def turkish_opener(folder: Path) -> Callable[[], TurkishWords]:
    """The Turkish word analysis of the bundle in `folder`, opened on first call and held by the runner, so it is let go
    with the job's stages; a failure to open is raised again at every call."""
    opened: list[TurkishWords] = []
    lock = threading.Lock()

    def words() -> TurkishWords:
        with lock:
            if not opened:
                opened.append(load_turkish(folder))
            return opened[0]

    return words


def sync_runners(
    ffmpeg: Path | None,
    programs: Mapping[str, Path] | None = None,
    meaning: Path | None = None,
    turkish: Path | None = None,
) -> tuple[dict[StepKind, Runner], SyncSupport]:
    """The sync engines that can run and the support they give the plans: one runner for the step, which picks the
    engine the step names. `programs` are the executables found, by dependency id. An engine whose library or program
    is missing is left out, and one that reads the audio through ffmpeg cannot listen without it, so only a subtitle
    reference can be synced with it. `meaning` is the folder of the meaning model's bundle where it was found: the
    runner then pairs lines by meaning first, and a re-split runner pairs its pieces with the reference's cues, the
    model opened once for both. `turkish` is the folder of the Turkish word analysis, by which a re-split runner cuts
    Turkish lines."""
    opener = meaning_opener(meaning) if meaning is not None else None
    words = turkish_opener(turkish) if turkish is not None else None
    resplit = {StepKind.RESPLIT: resplit_runner(lambda: AI.backend, opener, words)} if opener or words else {}
    adapters: dict[str, SyncAdapter] = {
        name: found for name, engine in ENGINES.items() if (found := engine.found(ffmpeg, programs or {})) is not None
    }
    if not adapters:
        return resplit, ()
    support = tuple(sorted(((SyncEngine(name), found.audio) for name, found in adapters.items()), key=repr))
    if opener is None:
        return {StepKind.SYNC: sync_runner(adapters)}, support
    runner = sync_runner(adapters, opener, MEANING_MODEL.sha256)
    return {StepKind.SYNC: runner, StepKind.MEANING: runner, **resplit}, support


def starts_runners(ffmpeg: Path | None, silero: SileroVad | None = None) -> dict[StepKind, Runner]:
    """The engine that moves the reference's starts to the speech, which reads the audio with ffmpeg; none without it,
    so the plans keep the starts as they are and say why. With Silero it also reads the voice map, so the plans have
    the syncs' holes and checks read it."""
    if ffmpeg is None:
        return {}
    runner = starts_runner(ffmpeg, silero)
    return {StepKind.STARTS: runner, StepKind.VOICE: runner} if silero is not None else {StepKind.STARTS: runner}


def _results() -> ResultStore:
    return ResultStore(results_dir())


def subtitle_plan(
    item: MediaItem,
    profile: Profile,
    can_do: Sequence[StepKind],
    cleanup: CleanupSets,
    models: tuple[str, ...] | None = None,
    syncs: SyncSupport | None = None,
    ai: AiModels | None = None,
    results: ResultStore | None = None,
    edits: EditsOf | None = None,
    again: KeptAs | None = None,
) -> SubtitlePlan:
    """The file's subtitle plan; with `results`, a new file an earlier run wrote is checked against the kept result, so
    one that changed is planned again under the next free number. `edits` gives each finished subtitle the user's
    work, which makes it a planned change until it is written. `again` says which files to write again in place of the
    marks `results` holds."""
    return plan_subtitles(
        item,
        profile.for_stage("subtitles"),
        profile.for_stage("tracks"),
        available=can_do,
        rule_sets=cleanup.sets,
        ocr_languages=models,
        syncs=None if syncs is None else dict(syncs),
        ai=ai,
        kept_as=results.reads_as if results is not None else None,
        edits_of=edits,
        own_earlier=results.own_earlier if results is not None else None,
        again=again or (results.marked_again if results is not None else None),
    )


@dataclass(frozen=True, slots=True)
class TracksStage:
    """Decides which tracks stay and which flags change; it writes nothing itself."""

    id: ClassVar[str] = "tracks"
    remuxes: ClassVar[bool] = False

    def plan(self, item: MediaItem, profile: Profile) -> StagePlan:
        result = plan_tracks(item, profile.for_stage(self.id))
        if isinstance(result, PlanRefused):
            return StagePlan(self.id, PlanState.REFUSED, result)
        changed = (
            result.reordered
            or bool(result.dropped)
            or any(k.external is not None or k.flag_changes for k in result.kept)
        )
        state = PlanState.CHANGES if changed else PlanState.UNCHANGED
        return StagePlan(self.id, state, result, needs_remux=result.needs_remux)

    def apply(
        self, plan: StagePlan, cancel: threading.Event | None, progress: StepProgress | None = None
    ) -> StepResult:
        raise NotImplementedError("track plans never write; Metadata or a remux carries them out")

    def resume(self, plan: StagePlan, before: FileStamp, cancel: threading.Event | None) -> Resumed:
        return RECHECK


@dataclass(frozen=True, slots=True)
class MetadataStage:
    """Header edits through mkvpropedit, checked by reading the file again."""

    mkvpropedit: Path
    programs: Programs  # for the read after the edit
    source: str = ""  # the `{source}` token for the batch
    available: tuple[StepKind, ...] = ()  # the subtitle work that can run, which may ask for a new file
    cleanup: CleanupSets = field(default_factory=CleanupSets)
    models: tuple[str, ...] | None = None  # the Tesseract models installed, sorted; None leaves them unchecked
    syncs: SyncSupport | None = None  # the sync engines that can run; None leaves them unchecked
    ai: AiModels | None = None  # the AI models, while a server answers

    id: ClassVar[str] = "metadata"
    remuxes: ClassVar[bool] = False

    def plan(self, item: MediaItem, profile: Profile) -> StagePlan:
        result = plan_metadata(
            item,
            profile.for_stage(self.id),
            profile.for_stage("naming"),
            profile.for_stage("tracks"),
            source=self.source,
            remux=bool(
                subtitle_plan(item, profile, self.available, self.cleanup, self.models, self.syncs, self.ai).into_video
            ),
        )
        if isinstance(result, MetadataRefused):
            return StagePlan(self.id, PlanState.REFUSED, result)
        state = PlanState.CHANGES if result.changes else PlanState.UNCHANGED
        writes = bool(result.changes) and not result.needs_remux
        return StagePlan(self.id, state, result, writes=writes, needs_remux=result.needs_remux)

    def apply(
        self, plan: StagePlan, cancel: threading.Event | None, progress: StepProgress | None = None
    ) -> StepResult:
        if not isinstance(plan.plan, MetadataPlan):
            raise TypeError(f"not a metadata plan: {type(plan.plan).__name__}")
        result = apply_metadata(plan.plan, self.mkvpropedit, self.programs, cancel=cancel)
        missed = f"{MISSED}: {len(result.missed)}/{len(plan.plan.changes)}"
        return StepResult(result.ok, result.error or (missed if result.missed else ""), result)

    def resume(self, plan: StagePlan, before: FileStamp, cancel: threading.Event | None) -> Resumed:
        return RECHECK


@dataclass(frozen=True, slots=True)
class MuxStage:
    """A new file through mkvmerge for a video whose track plan needs one, checked before the original goes."""

    mkvmerge: Path
    programs: Programs  # for the read that checks the new file
    source: str = ""  # the `{source}` token, for the names Metadata gives
    results: ResultStore = field(default_factory=_results)  # where the finished subtitles it adds are kept
    available: tuple[StepKind, ...] = ()  # the subtitle work that can run, whose results it adds
    cleanup: CleanupSets = field(default_factory=CleanupSets)
    models: tuple[str, ...] | None = None  # the Tesseract models installed, sorted; None leaves them unchecked
    syncs: SyncSupport | None = None  # the sync engines that can run; None leaves them unchecked
    ai: AiModels | None = None  # the AI models, while a server answers
    # Not a setting of the batch, so not part of the stamp; tests put a stand-in for the shell here.
    recycle: Callable[[Sequence[Path]], None] = field(default=recycle, repr=False, compare=False)
    # The user's work on the finished subtitles; read at each plan, so not part of the stamp.
    edits: EditsOf | None = field(default=None, repr=False, compare=False)

    id: ClassVar[str] = "mux"
    remuxes: ClassVar[bool] = True

    def plan(self, item: MediaItem, profile: Profile) -> StagePlan:
        subtitles = subtitle_plan(
            item, profile, self.available, self.cleanup, self.models, self.syncs, self.ai, edits=self.edits
        )
        result = plan_mux(
            item,
            profile.for_stage(self.id),
            profile.for_stage("tracks"),
            profile.for_stage("metadata"),
            profile.for_stage("naming"),
            source=self.source,
            # The subtitles written beside the video stay out of the new file.
            finished=[
                (finished, self.results.edited(subtitles, finished, finished.edits))
                for finished in subtitles.into_video
            ],
        )
        if result is None:
            return StagePlan(self.id, PlanState.UNCHANGED)
        if isinstance(result, MuxRefused):
            return StagePlan(self.id, PlanState.REFUSED, result)
        # `needs_remux` too, so Apply counts the file among the remuxed ones.
        return StagePlan(self.id, PlanState.CHANGES, result, writes=True, needs_remux=True)

    def apply(
        self, plan: StagePlan, cancel: threading.Event | None, progress: StepProgress | None = None
    ) -> StepResult:
        if not isinstance(plan.plan, MuxPlan):
            raise TypeError(f"not a mux plan: {type(plan.plan).__name__}")
        result = apply_mux(
            plan.plan, self.mkvmerge, self.programs, recycle=self.recycle, progress=progress, cancel=cancel
        )
        return _mux_step(plan.plan, result)

    def resume(self, plan: StagePlan, before: FileStamp, cancel: threading.Event | None) -> Resumed:
        if not isinstance(plan.plan, MuxPlan):
            return RECHECK
        try:
            unchanged = stamp(plan.plan.source) == before
        except OSError:
            unchanged = False
        result = resume_mux(plan.plan, self.programs, source_unchanged=unchanged, recycle=self.recycle, cancel=cancel)
        if result is None:
            return Resumed(Recovery.REDO)
        if result.failure is Failure.STALE:
            return Resumed(Recovery.STALE)
        return Resumed(Recovery.SETTLED, _mux_step(plan.plan, result))


@dataclass(frozen=True, slots=True)
class SubtitlesStage:
    """The slow subtitle work of a file (reading the reference and moving its starts to the speech, translation,
    cleanup, sync, re-split), each result kept for a resume. The finished subtitles then go into the new file through
    Mux, or, where the place's Output says so, are written beside the video by this stage, with no new file for them.

    `runners` carry out the steps, by kind, and say what can run (`available`): a finished subtitle that needs other
    work is left out of the plan, and the file's other changes go on without it."""

    results: ResultStore = field(default_factory=_results)
    runners: Mapping[StepKind, Runner] = field(default_factory=dict, repr=False, compare=False)
    cleanup: CleanupSets = field(default_factory=CleanupSets)
    models: tuple[str, ...] | None = None  # the Tesseract models installed, sorted; None leaves them unchecked
    syncs: SyncSupport | None = None  # the sync engines that can run; None leaves them unchecked
    # The AI models while a server answers; None while none does, which makes AI work unavailable.
    ai: AiModels | None = None
    # Not a setting of the batch, so not part of the stamp; tests put a stand-in for the shell here.
    recycle: Callable[[Sequence[Path]], None] = field(default=recycle, repr=False, compare=False)
    # The OCR program, whose model is part of the name a reference read by OCR is kept under; it does not change a plan.
    tesseract: Path | None = field(default=None, repr=False, compare=False)
    # The user's work on the finished subtitles; read at each plan, so not part of the stamp.
    edits: EditsOf | None = field(default=None, repr=False, compare=False)
    # The meaning model's file where its bundle was found: a sync it pairs lines for is made again when it comes or
    # goes. Its presence is in `available`.
    meaning: Path | None = field(default=None, repr=False, compare=False)
    # Reads the captions burned into the picture where the reference has holes; None without ffmpeg or Tesseract.
    captions: CaptionsRunner | None = field(default=None, repr=False, compare=False)
    # Hears the words said in the video; None without ffmpeg or the speech-to-text model. Its presence is in
    # `available`.
    speech: WordsRunner | None = field(default=None, repr=False, compare=False)
    # The file that stands for the Turkish word analysis where its bundle was found: a re-split that cuts by phrases is
    # made again when it comes or goes.
    turkish: Path | None = field(default=None, repr=False, compare=False)
    # Part of the stamp of a preview, unlike the runners themselves: what can run decides the plan.
    available: tuple[StepKind, ...] = field(init=False)

    def __post_init__(self) -> None:
        server = {StepKind.AI: None} if self.ai is not None else {}
        words = {StepKind.WORDS: None} if self.speech is not None else {}
        # The Review screen approves a waiting file, so the wait is work that can always be done.
        object.__setattr__(self, "available", available({**self.runners, **server, **words, StepKind.APPROVAL: None}))

    id: ClassVar[str] = "subtitles"
    remuxes: ClassVar[bool] = False

    def _captions(
        self,
        work: SubtitlePlan,
        reference: Path | None,
        heard: Path | None,
        language: Language | None,
        cancel: threading.Event | None,
    ) -> Path | None:
        """The captions burned into the picture in the holes of `reference` on the speech map `heard`, read once per
        video and kept; None where they cannot be read (no reader, no map, no model for the language, or a program
        failed), so the syncs go on as without them."""
        if self.captions is None or self.tesseract is None or reference is None or heard is None:
            return None
        if self.models is not None and tesseract_code(language) not in self.models:
            return None
        store = self.results
        found = store.captions(work, heard, model_stamp(self.tesseract, language))
        inputs = [work.video, reference, heard]
        if store.kept(found, inputs):
            return found
        found.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.captions(
                work.video, holes(read_cues(reference, language), heard.read_bytes()), language, found, cancel
            )
        except CaptionsError:
            return None
        store.keep(found, inputs)
        return found

    def _words(
        self,
        work: SubtitlePlan,
        reference: Path | None,
        heard: Path | None,
        language: Language | None,
        cancel: threading.Event | None,
        progress: Callable[[float], None],
        whole: bool,
    ) -> Path | None:
        """The words said in the video, heard once per video and track and kept: where `whole`, those of the whole
        track; and the sentences of each hole of `reference` on the speech map `heard`. None where they cannot be
        heard, or nothing is to be: the holes alone and none found. Where the model does not open, the file says why
        and is not kept, so the steps that read it say so and the next run tries again."""
        starts = work.reference.starts if work.reference is not None else None
        if self.speech is None or reference is None or starts is None:
            return None
        gaps = holes(read_cues(reference, language), heard.read_bytes()) if heard is not None else ()
        if not whole and not gaps:
            return None
        settings = dict(starts.settings)
        store = self.results
        found = store.words(work, heard, whole)
        inputs = [work.video, reference, *([heard] if heard is not None else [])]
        if store.kept(found, inputs):
            return found
        channels = int(settings.get(CHANNELS) or 0) or None
        if self.speech(work.video, int(settings[AUDIO]), channels, gaps, language, found, cancel, progress, whole):
            store.keep(found, inputs)
        return found

    def plan(self, item: MediaItem, profile: Profile) -> StagePlan:
        result = subtitle_plan(
            item, profile, self.available, self.cleanup, self.models, self.syncs, self.ai, self.results, self.edits
        )
        if result.finished:
            return StagePlan(self.id, PlanState.CHANGES, result, writes=True, needs_remux=bool(result.into_video))
        return StagePlan(self.id, PlanState.REFUSED if result.cannot else PlanState.UNCHANGED, result)

    def plan_again(self, item: MediaItem, profile: Profile, again: KeptAs) -> SubtitlePlan:
        """The file's subtitle work with the files `again` names written again, marked or not."""
        given = (self.available, self.cleanup, self.models, self.syncs, self.ai, self.results, self.edits)
        return subtitle_plan(item, profile, *given, again)

    def apply(
        self, plan: StagePlan, cancel: threading.Event | None, progress: StepProgress | None = None
    ) -> StepResult:
        """The detail of a finished step is how many results were reused from an earlier run; no view shows it
        yet. The subtitles written beside the video are written last, once all the work of the file is done."""
        work = plan.plan
        if not isinstance(work, SubtitlePlan):
            raise TypeError(f"not a subtitle plan: {type(work).__name__}")
        store = self.results
        # The app's own files to be replaced, as they are now: one the user changes from here on stays. Asked before
        # the results that tell them are made again.
        own = {
            finished.target: stamp(finished.target)
            for finished in work.finished
            if finished.overwrites
            and finished.target is not None
            and finished.target.is_file()
            and store.own_earlier(work, finished, finished.target)
        }
        phases = subtitle_phases(work)
        # The steps of each phase, so a phase reports how far through its own steps it is.
        steps_in: Counter[str] = Counter(step.kind.value for finished in work.finished for step in finished.steps)
        if work.reference is not None and work.reference.step is not None:
            steps_in[reference_phase(work.reference.step)] += 1
        if work.reference is not None and work.reference.clean is not None:
            steps_in[_reference_phase(work.reference)] += 1
        if work.reference is not None and work.reference.sync is not None:
            steps_in[StepKind.SYNC.value] += 1
        if reads_speech(work.reference):
            steps_in[StepKind.STARTS.value] += 1
        if hears_track(work):
            steps_in[StepKind.WORDS.value] += 1
        steps_in["beside"] = int(bool(work.written))
        count = {"reused": 0}
        done_in: Counter[str] = Counter()
        furthest = [0.0]

        def report(phase: str, fraction: float) -> None:
            """The fraction of the step over its phases. Finished subtitles run one after the other, each through its
            own phases, so a later one can be in an earlier phase: the fraction never goes back, and the phase shown is
            the furthest one reached."""
            if progress is not None and phase in phases:
                within = (done_in[phase] + fraction) / steps_in[phase]
                furthest[0] = max(furthest[0], min((phases.index(phase) + within) / len(phases), 1.0))
                progress(furthest[0])

        def run(given: StepWork, inputs: Sequence[Path], phase: str) -> str:
            """Reuse or run one step; the message of a step that cannot run, empty otherwise."""
            if store.kept(given.output, inputs):
                count["reused"] += 1
                if given.step.kind is StepKind.SYNC and given.source is not None:
                    settle(given.output, given.source, dict(given.step.settings))
            else:
                runner = self.runners.get(given.step.kind)
                if runner is None:
                    return f"{NOT_AVAILABLE}: {phase}"
                given.output.parent.mkdir(parents=True, exist_ok=True)
                runner(replace(given, progress=lambda fraction: report(phase, fraction)), cancel)
                # A translation or re-split where windows fell back is not kept, so the next run asks for those windows
                # again and reuses the answered ones.
                if not _fell_back(given):
                    store.keep(given.output, inputs)
            report(phase, 1.0)
            done_in[phase] += 1
            return ""

        reference: Path | None = None
        # The speech map the results of a sync are checked against and find their holes in: the voice map where the
        # starts step read one, else the energy map where it read one from a centre channel.
        heard: Path | None = None
        # The voice map alone, which a re-split's line ends follow; never the energy map, which hears music as speech.
        voice: Path | None = None
        language = work.reference.track.language if work.reference and work.reference.track else None
        if work.reference is not None and (step := work.reference.step) is not None:
            reference = store.reference(work, self.reading_rules(work))
            track = work.reference.track
            given = StepWork(step, work.video, None, None, track.language if track else None, track, reference)
            if failed := run(given, [work.video], reference_phase(step)):
                return StepResult(False, failed)
        elif work.reference is not None and (paired := work.reference.paired) is not None:
            reference = store.reference(work)
            # Stamped with the file, so a reference changed on disk is read again and the work against it runs again.
            # A file that cannot be read fails the step with its own error, as a step's engine does.
            if not store.kept(reference, [paired.path]):
                cues = read_cues(paired.path, language)
                reference.parent.mkdir(parents=True, exist_ok=True)
                write_cues(reference, cues, language=language)
                store.keep(reference, [paired.path])
        if reference is not None and work.reference is not None and (clean := work.reference.clean) is not None:
            cleaned = store.cleaned(work)
            given = StepWork(clean, work.video, reference, None, language, None, cleaned)
            if failed := run(given, [reference], _reference_phase(work.reference)):
                return StepResult(False, failed)
            reference = cleaned
        if reference is not None and work.reference is not None and (sync := work.reference.sync) is not None:
            # A paired file synced to the audio (no reference given).
            synced = store.synced_reference(work)
            given = StepWork(sync, work.video, reference, None, language, None, synced)
            if failed := run(given, [work.video, reference], StepKind.SYNC.value):
                return StepResult(False, failed)
            reference = synced
        if reads_speech(work.reference) and work.reference is not None and (starts := work.reference.starts):
            # The speech maps are kept by the video's stamp, apart from the move, so the audio is read once.
            speech = store.speech(work)
            voice = store.speech(work, voice=True) if work.reference.voice else None
            unmapped = [found for found in (speech, voice) if found is not None and not store.kept(found, [work.video])]
            for found in unmapped:
                found.unlink(missing_ok=True)
            if reference is None:
                # The audio is the reference: only its maps are read, the energy map being the step's result.
                given = StepWork(starts, work.video, None, speech, None, None, speech, speech=voice)
                if failed := run(given, [work.video], StepKind.STARTS.value):
                    return StepResult(False, failed)
            else:
                moved = store.starts(work)
                if unmapped:
                    # A kept move would skip the step, and with it the map it reads.
                    moved.unlink(missing_ok=True)
                given = StepWork(starts, work.video, reference, speech, language, None, moved, speech=voice)
                if failed := run(given, [work.video, reference], StepKind.STARTS.value):
                    return StepResult(False, failed)
                reference = moved
            for found in unmapped:
                if found.is_file():
                    store.keep(found, [work.video])
            heard = (voice or speech) if checks_speech(work.reference) else None
        # Read in the phase of the starts, which made the map the holes are found on.
        captions = self._captions(work, reference, heard, language, cancel) if _reads_captions(work) else None
        words: Path | None = None
        if hears_words(work):
            # The holes alone, for syncs, are heard in the phase of the starts, as the captions are read.
            whole = hears_track(work)
            words = self._words(
                work,
                reference,
                heard,
                language,
                cancel,
                lambda fraction: report(StepKind.WORDS.value, fraction),
                whole,
            )
            if whole:
                report(StepKind.WORDS.value, 1.0)
                done_in[StepKind.WORDS.value] += 1
        settled: set[int] = set()
        for number, finished in enumerate(work.finished):
            # Its original is in the Recycle Bin, so the steps made of it cannot run again; the checked copy is the
            # result.
            if finished.replaces and finished.target is not None and finish_replace(finished.target):
                store.enter(work, finished, finished.edits, finished.target)
                settled.add(number)
                continue
            source = finished.paired.path if finished.paired is not None else None
            if finished.source is Source.REFERENCE:
                source = reference
            unsynced: Path | None = None
            for index, step in enumerate(finished.steps):
                output = store.output(work, finished, index)
                inputs = [work.video, *([source] if source else []), *([reference] if reference else [])]
                # A sync is made again against another map, as when voice detection is installed or removed, and
                # where the meaning model comes or goes; its shifts are checked on the same map.
                on_speech = step.kind in (StepKind.SYNC, StepKind.SHIFT)
                if on_speech and heard is not None:
                    inputs.append(heard)
                # And with the captions read again, as when Tesseract or its model is installed.
                if step.kind is StepKind.SYNC and captions is not None:
                    inputs.append(captions)
                # A re-split is made again when voice detection is installed or removed.
                if step.kind is StepKind.RESPLIT and voice is not None:
                    inputs.append(voice)
                # Both are made again with the words heard again, as when the speech-to-text model comes or goes; a
                # re-split whose place does not use them reads none.
                reads = step.kind is StepKind.SYNC or reads_words(step)
                if reads and words is not None:
                    inputs.append(words)
                # A sync and a re-split pair by meaning, so each is made again where the meaning model comes or goes.
                if (
                    step.kind in (StepKind.SYNC, StepKind.RESPLIT)
                    and self.meaning is not None
                    and reference is not None
                    and uses_meaning(finished.language, language)
                ):
                    inputs.append(self.meaning)
                if (
                    step.kind is StepKind.RESPLIT
                    and self.turkish is not None
                    and by_phrases(step.way, finished.language)
                ):
                    inputs.append(self.turkish)
                given = StepWork(
                    step,
                    work.video,
                    source,
                    reference,
                    finished.language,
                    finished.track,
                    output,
                    language,
                    speech=heard if on_speech else voice if step.kind is StepKind.RESPLIT else None,
                    frame_rate=work.frame_rate if step.kind is StepKind.SYNC else None,
                    captions=captions if step.kind is StepKind.SYNC else None,
                    words=words if reads else None,
                    unsynced=unsynced if step.kind is StepKind.SHIFT else None,
                )
                if failed := run(given, inputs, step.kind.value):
                    return StepResult(False, failed)
                unsynced, source = source, output
            if finished.steps:
                # The user's edits laid over the steps' result, in a file of its own; the report counts what is written.
                edited = store.write_edited(work, finished, finished.edits)
                if edited is None:
                    return StepResult(False, f"{BesideFailure.WRITE.value}: {store.final(work, finished).name}")
                keep_quality(store, edited, finished.language, work.timing.limits)
        # The subtitles are made: the file waits for the user, who approves it on the Review screen, before anything
        # is written beside the video or muxed.
        if work.waits:
            return StepResult(True, held=True)
        for number, finished in enumerate(work.finished):
            if finished.target is None or number in settled:
                continue
            result = store.edited(work, finished, finished.edits)
            # A new file beside a subtitle that came out as it went in (already in sync, nothing to clean) would only
            # copy it: no change was asked for, so no file is written. A replacement of it is left as it is anyway.
            if finished.paired is not None and reads_as_original(result, finished.paired.path, finished.language):
                store.written.unmark(finished.target)
                continue
            try:
                # The kept result the plan compared with can be pruned, so a rerun of the same work comes here with a
                # numbered target; the file that already holds it stays the only one.
                if not finished.replaces and (
                    held := written_before(result, finished.target, work.video, finished.language)
                ):
                    store.enter_found(work, finished, held)
                    store.written.unmark(finished.target)
                    continue
                unchanged = (
                    finished.target in own
                    and finished.target.is_file()
                    and stamp(finished.target) == own[finished.target]
                )
                wrote = write_beside(
                    result,
                    finished.target,
                    finished.language,
                    replaces=finished.replaces or unchanged,
                    recycle=self.recycle,
                )
                if wrote or unchanged:
                    store.enter(work, finished, finished.edits, finished.target)
                else:
                    store.enter_found(work, finished, finished.target)
            except BesideError as error:
                return StepResult(False, str(error))
            except OSError as error:
                return StepResult(False, f"{BesideFailure.WRITE.value}: {error}")
        report("beside", 1.0)
        return StepResult(True, detail=count["reused"])

    def folders(self, work: SubtitlePlan) -> set[Path]:
        """The folders of the kept results of the plan, with the programs and rules as they are now."""
        track = work.reference.track if work.reference is not None else None
        model = model_stamp(self.tesseract, track.language) if self.tesseract is not None and track is not None else ""
        return self.results.of_plan(work, self.reading_rules(work), model)

    def complete(self, work: SubtitlePlan) -> bool:
        """Whether every result of the plan is still kept."""
        return self.results.complete(work, self.reading_rules(work))

    def reading_rules(self, work: SubtitlePlan) -> str:
        """`_ocr_rules` for a plan whose reference is read by OCR; empty for one read as text."""
        reference = work.reference
        if reference is None or reference.track is None or reference.step is None:
            return ""
        return self._ocr_rules(reference.track.language) if reference.step.kind is StepKind.OCR else ""

    def _ocr_rules(self, language: Language | None) -> str:
        """The fingerprint of how a reference in `language` is read by OCR: the way the pictures are read, the model
        Tesseract reads them with and the OCR fixes."""
        sets = self.cleanup.sets
        model = model_stamp(self.tesseract, language) if self.tesseract is not None else ""
        fixes = (f"{name}:{sets[name].fingerprint}" for name in (OCR_SET, OCR_EXTRA) if name in sets)
        return "+".join([READING, model, *fixes])

    def resume(self, plan: StagePlan, before: FileStamp, cancel: threading.Event | None) -> Resumed:
        # The kept results tell what is done, so running the step again repeats only what was not; a subtitle already
        # written beside the video reads as its result and is left as it is. The step never writes the video, so one
        # that changed is another file than the one planned.
        try:
            unchanged = not isinstance(plan.plan, SubtitlePlan) or stamp(plan.plan.video) == before
        except OSError:
            unchanged = False
        return Resumed(Recovery.REDO if unchanged else Recovery.STALE)


def keep_quality(
    store: ResultStore, result: Path, language: Language | None, limits: tuple[float, float] = (SHORTEST, FASTEST)
) -> None:
    """Check a finished subtitle's result by the place's limits and keep the report beside it, unless one is kept for
    it as it is now, made with the same limits."""
    report = quality_path(result)
    if store.kept(report, [result]) and read_quality(result, limits) is not None:
        return
    write_quality(result, check(read_cues(result, language), limits))
    store.keep(report, [result])


def _fell_back(work: StepWork) -> bool:
    if work.step.kind is StepKind.SYNC:
        # The meaning model did not open: made again once it does.
        return (found := read_sync(work.output)) is not None and found.meaning.startswith(MEANING_FAILED)
    if work.step.kind is StepKind.RESPLIT:
        return work.step.uses_ai and (split := read_resplit(work.output)) is not None and bool(split.by_timing)
    return (
        work.step.kind in (StepKind.TRANSLATE, StepKind.AGAIN)
        and (found := read_report(work.output)) is not None
        and found.needs_review
    )


def _mux_step(plan: MuxPlan, result: MuxResult) -> StepResult:
    message = "" if result.ok else f"{result.failure}: {result.detail}".rstrip(": ")
    moved = plan.output if result.ok and plan.output != plan.source else None
    return StepResult(result.ok, message, result, moved)


def renamed_to(plan: StagePlan) -> Path | None:
    """The new name a finished step gave its file, from the stored plan: a run that resumes a job does not hold the
    result of the steps an earlier run finished."""
    mux = plan.plan
    return mux.output if isinstance(mux, MuxPlan) and mux.output != mux.source else None


def pipeline(
    programs: Programs,
    mkvpropedit: Path | None,
    *,
    source: str = "",
    results: ResultStore | None = None,
    runners: Mapping[StepKind, Runner] | None = None,
    cleanup: CleanupSets | None = None,
    tesseract: Path | None = None,
    ffmpeg: Path | None = None,
    ai: AiModels | None = None,
    sync_programs: Mapping[str, Path] | None = None,
    edits: EditsOf | None = None,
    silero: SileroVad | None = None,
    meaning: Path | None = None,
    speech: Path | None = None,
    turkish: Path | None = None,
) -> tuple[Stage, ...]:
    """The stages in the order they run. A stage whose program is missing is left out, so its features are off
    and nothing else; a new stage is one more entry here. On a file Mux remuxes it writes the header as well and
    Metadata writes nothing, so Mux is that file's only writing step. Subtitles needs no program of its own: the work
    of an engine that is missing (`runners`, by default `RUNNERS` and the readers of the programs found) is left out,
    and without mkvmerge its work needs a new file that cannot be written. `cleanup` are the rule sets plans may
    choose from, the user's rule store's by default. `tesseract` is the OCR program, and with it the models it has
    decide which picture tracks can be read. `ffmpeg` is what syncing against the audio and moving the reference's
    starts to its speech need. `ai` are the AI models while a server answers; without them AI work is left out.
    `sync_programs` are the executables found, by dependency id, of the sync engines that run a program. `edits` gives
    the plans the user's work on each finished subtitle. `silero` is the loaded voice detector, whose map the syncs'
    holes and checks read on any track; without it they read the energy map of a centre channel. `meaning` is the folder
    of the meaning model's bundle, with which the syncs pair lines by meaning first. `speech` is the folder of the
    speech-to-text model's bundle, with which the words said in a video are heard. `turkish` is the folder of the
    Turkish word analysis, by which a re-split cuts Turkish lines between their phrases; without it, word lists tell
    them."""
    results = results or _results()
    cleanup = cleanup or CleanupSets(RULES.book().sets)
    models = ocr_languages(tesseract) if runners is None else None
    sync, syncs = sync_runners(ffmpeg, sync_programs, meaning, turkish) if runners is None else ({}, None)
    reading = reading_runners(programs.mkvextract, tesseract)
    engines = {**RUNNERS, **reading, **sync, **starts_runners(ffmpeg, silero)} if runners is None else runners
    model = meaning / MEANING_MODEL.name if meaning is not None and runners is None else None
    analysis = turkish / BUNDLE_RECORD if turkish is not None and runners is None else None
    reader = (
        captions_runner(ffmpeg, tesseract) if ffmpeg is not None and tesseract is not None and runners is None else None
    )
    hears = (
        words_runner(ffmpeg, speech_opener(speech))
        if ffmpeg is not None and speech is not None and runners is None
        else None
    )
    subtitles = SubtitlesStage(
        results,
        engines,
        cleanup,
        models,
        syncs,
        ai,
        tesseract=tesseract,
        edits=edits,
        meaning=model,
        captions=reader,
        speech=hears,
        turkish=analysis,
    )
    stages: list[Stage] = [TracksStage(), subtitles]
    if programs.mkvmerge is not None:
        mux = MuxStage(
            programs.mkvmerge, programs, source, results, subtitles.available, cleanup, models, syncs, ai, edits=edits
        )
        stages.append(mux)
    if mkvpropedit is not None:
        stages.append(MetadataStage(mkvpropedit, programs, source, subtitles.available, cleanup, models, syncs, ai))
    return tuple(stages)
