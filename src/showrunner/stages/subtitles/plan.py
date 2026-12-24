"""The subtitle work for one file: which finished subtitles it gets and the steps each needs. Pure logic: the plan names
the work and its inputs, and nothing is read, run or written until Apply.

A finished subtitle is one subtitle, in one language, that goes into the new file or beside the video, as the place's
Output asks. It is made in four cases only: a paired file gets the cleanup, sync and re-split the place asks for (into
the video only where the track plan adds it, beside the video whether it does or not); a wanted language is translated
from the reference where no subtitle of the file has it, or wherever the place asks for a translation always, and
nowhere where it asks for none; an embedded text track in a wanted language is cleaned; a picture reference's text
is kept where the place asks for it and no text subtitle of the file is in its language.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from itertools import count
from pathlib import Path

from showrunner.core.cue import FORMATS
from showrunner.core.language import Language
from showrunner.core.media import MediaItem, Movie, SubtitleFile
from showrunner.core.track import ObjectAudio, Track, TrackFlags, TrackKind, flags_with_name
from showrunner.stages.subtitles.beside import (
    is_result,
    language_name,
    new_file_name,
    numbered_copies,
    numbered_name,
    numbered_of,
)
from showrunner.stages.subtitles.edits import Anchor, Decline, Edit
from showrunner.stages.subtitles.options import (
    AS_THEY_ARE,
    HEARD,
    HEARD_OFF,
    KEEP,
    LONGEST_MOVE,
    SOUNDS,
    STARTS,
    TEXT,
    Approval,
    Lines,
    Output,
    ReferenceKind,
    SubtitlesOptions,
    SyncEngine,
    TimingFix,
    Translate,
    Wanted,
)
from showrunner.stages.subtitles.prompt import DEFAULT_CONTEXT, DEFAULT_WINDOW
from showrunner.stages.subtitles.shifts import Shift
from showrunner.stages.subtitles.timing import OVERLAPS_KEY, Timing
from showrunner.stages.tracks import (
    KindTest,
    PlannedTrack,
    PlanRefused,
    TrackMatch,
    TracksOptions,
    matches,
    plan_tracks,
    stand_in,
)
from showrunner.tools.cleanit import LYRICS_SET, SDH_SET, RuleSet
from showrunner.tools.ffmpeg.audio import CENTRE_FROM
from showrunner.tools.ocr import tesseract_code

PGS = "S_HDMV/PGS"  # the picture format OCR reads
# The language Automatic prefers for the reference: translation models translate best from English.
DEFAULT_REFERENCE_LANGUAGE = "en"
# The starts step's own settings, besides the place's: which audio track it reads, by its place among the video's audio
# tracks, and how many channels that track has.
AUDIO, CHANNELS = "audio", "channels"
# Measured on real files, the engines Best fit takes in turn, against a subtitle and against the audio: against a
# subtitle, alass was the only one right throughout on a source cut differently from the reference; against the audio,
# lapse was heard right where ffsubsync, as often far off, stretched the file, and alass was far off on most files.
_FITS = {
    False: (SyncEngine.ALASS, SyncEngine.LAPSE, SyncEngine.FFSUBSYNC),
    True: (SyncEngine.LAPSE, SyncEngine.FFSUBSYNC, SyncEngine.ALASS),
}
_TEXT_FORMATS = {"S_TEXT/ASS": "ass", "S_TEXT/SSA": "ssa", "S_TEXT/WEBVTT": "vtt"}


class StepKind(StrEnum):
    """The slow work of a finished subtitle, in the order it runs."""

    READ = "read"  # a text track taken out of the video
    OCR = "ocr"  # a picture track read as text, with the OCR fixes
    # The reference's cues that open in silence moved to their speech; a step of the reference only, after its read and
    # its sync to the audio.
    STARTS = "starts"
    # The reference as worked against, taken as a subtitle of its own: the first step of a kept reference.
    KEEP = "keep"
    # The sound read as speech, which a sync against the audio needs. Not a step of `FinishedSubtitle.steps`: only a
    # kind of work a plan can miss (`missing`), where the program that reads the sound is not there.
    AUDIO = "audio"
    # Not a step either: voices told from music and effects by Silero, which the starts step does where it is
    # installed, for the holes of a sync and its check on the speech.
    VOICE = "voice"
    # Not a step either: subtitle lines paired with the reference's by meaning, which the sync step does where the
    # model is installed, for the frame-rate stretch.
    MEANING = "meaning"
    # Not a step either: the words said in the video heard by the speech-to-text model, after the starts step, where
    # its bundle is installed; a re-split starts lines on them and a sync lays the lines of a hole without captions on
    # what is heard there. Named in the drawer as a phase of its own.
    WORDS = "words"
    # Not steps either: an AI server that answers, and the model a translation or re-split asks for installed on it.
    AI = "ai"
    MODEL = "model"
    TRANSLATE = "translate"
    CLEAN = "clean"
    SYNC = "sync"
    # The stretches the user shifted, moved in the sync's result; right after the sync, only in a file with any.
    SHIFT = "shift"
    RESPLIT = "resplit"
    # The ends of the lines too short, too fast or overlapping moved where there is room; the last step of a finished
    # subtitle.
    TIMING = "timing"
    # The lines the user marked on the finished subtitle translated again, each from the reference over its time; one
    # step per Send back, after the timing fixes.
    AGAIN = "again"
    # Not a step of `FinishedSubtitle.steps`: the wait for the user before the file's mux (`waits`), available like a
    # step once a view can approve.
    APPROVAL = "approval"


class Source(StrEnum):
    PAIRED = "paired"  # a subtitle file beside the video that the track plan adds
    EMBEDDED = "embedded"  # a text track of the video, replaced in the new file by its cleaned text
    TRANSLATION = "translation"  # made from the reference, for a wanted language the file lacks or for every one
    # A picture reference's text, read by OCR and moved to the speech; `track` is the picture track.
    REFERENCE = "reference"


class Cannot(StrEnum):
    """Why a finished subtitle the place asks for cannot be made in a file."""

    NO_REFERENCE = "no-reference"  # a translation needs a subtitle to translate from
    # Beside the video: a file of the name it would be written to lies there already, or another finished subtitle of
    # the file is written to it. Never overwritten.
    TARGET_EXISTS = "target-exists"


class NoStarts(StrEnum):
    """Why a text reference keeps its starts as they are where the place moves them to the speech."""

    FFMPEG = "ffmpeg"  # the audio is read with ffmpeg, which is missing
    NO_AUDIO = "no-audio"  # the video has no audio track to read


@dataclass(frozen=True, slots=True)
class Step:
    kind: StepKind
    # CLEAN: the rule sets that cover the subtitle's language, sorted. TRANSLATE: the sets that cover the reference's
    # language, which clean it before it is translated.
    sets: tuple[str, ...] = ()
    # The fingerprint of those sets' rules, so a result made with other rules is not reused after a rule changed.
    rules: str = ""
    engine: SyncEngine = SyncEngine.AS_IT_IS  # SYNC
    # SYNC: the engine's own settings set on the place. TRANSLATE: the window size and context, from Settings. RESPLIT
    # with AI: the window size. CLEAN: the cleanup changes the user declined in this file (`DECLINES`). TIMING: the
    # place's timing values that are set. SHIFT: the shifts (`SHIFTS`).
    settings: tuple[tuple[str, str], ...] = ()
    # TRANSLATE, RESPLIT with AI: the model, the one chosen in Settings where the place chose none, so a result made by
    # another model is not reused. Empty where no model is known: none is chosen, or no server answers.
    model: str = ""
    # TRANSLATE: the names the model keeps as they are, the title first.
    names: tuple[str, ...] = ()
    way: Lines = Lines.AS_THEY_ARE  # RESPLIT: by timing or with AI

    @property
    def uses_ai(self) -> bool:
        return self.kind in (StepKind.TRANSLATE, StepKind.AGAIN) or (
            self.kind is StepKind.RESPLIT and self.way is Lines.WITH_AI
        )


@dataclass(frozen=True, slots=True)
class AiModels:
    """The AI models the plans may use."""

    default: str = ""  # chosen in Settings, for a place that chooses none
    installed: tuple[str, ...] = ()
    window: int = DEFAULT_WINDOW  # the cues a translation asks the model for at a time
    context: int = DEFAULT_CONTEXT  # the cues before and after a window sent along to read it in its scene


@dataclass(frozen=True, slots=True)
class ReferenceTrack:
    """What a file's sync, re-split and translation work against."""

    track: Track | None  # None: the audio; for a paired file, the track it stands in as
    # The place chose a group this file has no track of, so Automatic found this one; the Reference row and Preview name
    # such files.
    fallback: bool = False
    paired: SubtitleFile | None = None  # a text subtitle file beside the video, read as it lies
    # The place's cleanup sets that cover its language, run right after it is read, so the sync of a paired file, the
    # starts step, the syncs and re-split see it as clean as the subtitle synced against it; None where no set covers
    # it. The set that takes out sung lines is left off, and where the place keeps sound descriptions so is the set
    # that takes them out.
    clean: Step | None = None
    # For a paired file where the place syncs: the sync that moves it onto the audio before anything works against it.
    sync: Step | None = None
    # For a text reference: the move of its starts to the speech, after the read and the sync; None where the place
    # keeps them as they are or they cannot be moved here (`no_starts`). For the audio: only the speech map is read,
    # which the syncs are checked against; nothing moves.
    starts: Step | None = None
    no_starts: NoStarts | None = None
    # The place chose a group of audio tracks to read the speech from that this file has none of, so Automatic's is
    # read; the Reference row names such files.
    audio_fallback: bool = False
    # The starts step also reads the voice map, which the syncs' holes and their check on the speech read in place of
    # the energy map, on any track.
    voice: bool = False
    # The words said in the video are heard after the starts step, for a text reference whose starts move.
    words: bool = False

    @property
    def step(self) -> Step | None:
        """How the reference is read out of the video before the work that needs it; none for the audio, and none for
        a paired file, which needs no program to read."""
        if self.track is None or self.paired is not None:
            return None
        return Step(StepKind.OCR if self.track.codec == PGS else StepKind.READ)


@dataclass(frozen=True, slots=True)
class FinishedSubtitle:
    source: Source
    language: Language | None
    steps: tuple[Step, ...]
    format: str  # the extension of the result, without the dot: srt, ass, ssa or vtt
    paired: SubtitleFile | None = None  # PAIRED
    track: Track | None = None  # EMBEDDED, REFERENCE
    # The file's mux waits until the user approves it.
    waits: bool = False
    cannot: tuple[Cannot, ...] = ()
    # The kinds of work it needs that this version cannot do, in the order they run; such a subtitle is left out.
    missing: tuple[StepKind, ...] = ()
    # Where the subtitle stage writes it beside the video; None for one that goes into the new file through Mux.
    target: Path | None = None
    # TRANSLATION: the file has a subtitle in its language already, which stays as it is next to this one.
    existing: bool = False
    # The track name it gets in the new file; empty leaves it unnamed.
    name: str = ""
    # The user's edits laid over the steps' last result, as they were when the plan was made.
    edits: tuple[Edit, ...] = ()
    # Beside the video: `target` is a file the app wrote earlier, which the edited subtitle takes the place of.
    overwrites: bool = False

    @property
    def replaces(self) -> bool:
        """Written in place of its paired file, which goes to the Recycle Bin once the new one is checked."""
        return self.paired is not None and self.target == self.paired.path

    @property
    def uses_reference(self) -> bool:
        kinds = (StepKind.KEEP, StepKind.TRANSLATE, StepKind.SYNC, StepKind.RESPLIT)
        return any(step.kind in kinds for step in self.steps)


@dataclass(frozen=True, slots=True)
class SubtitlePlan:
    video: Path
    # The ones that can be made, in the order they go into the new file after its own tracks.
    finished: tuple[FinishedSubtitle, ...] = ()
    reference: ReferenceTrack | None = None  # when a finished subtitle works against it
    # Asked for by the place, but impossible in this file; each says why.
    cannot: tuple[FinishedSubtitle, ...] = ()
    # Asked for by the place, but needing work that is not available (`missing`), so left out of this run: the file's
    # other changes go on without it, as they do without a missing program.
    left_out: tuple[FinishedSubtitle, ...] = ()
    # Text subtitle files beside the video that the track plan does not add: the place's subtitle work cannot reach
    # them until Tracks adds them.
    not_added: tuple[SubtitleFile, ...] = ()
    # Beside the video as new files: the ones whose new file the scan found beside the video, named with the place's
    # new-file text, so an earlier run wrote it and nothing is planned for them; so too a translation made whatever
    # subtitles exist, whose file named with the AI text lies beside the video, or whose named track the video holds
    # (`target` None).
    written_earlier: tuple[FinishedSubtitle, ...] = ()
    # The place's timing values, whether its Timing row fixes or not: the quality report's limits and the gap the line
    # actions keep come from them.
    timing: Timing = field(default_factory=Timing)
    frame_rate: float | None = None  # the video's, frames a second, where the scan read it

    @property
    def waits(self) -> bool:
        return any(finished.waits for finished in self.finished)

    @property
    def into_video(self) -> tuple[FinishedSubtitle, ...]:
        """The finished subtitles that go into the new file, so the video needs one for them."""
        return tuple(finished for finished in self.finished if finished.target is None)

    @property
    def written(self) -> tuple[Path, ...]:
        """The files the subtitle stage writes beside the video."""
        return tuple(finished.target for finished in self.finished if finished.target is not None)


# Whether the kept result of a finished subtitle's steps, in the plan it is part of, reads as the file at the path.
type KeptAs = Callable[[SubtitlePlan, FinishedSubtitle, Path], bool]
# The lines of one Send back, each as the steps before it made it.
type Round = tuple[Anchor, ...]
# The user's work on a finished subtitle of a video: its edits, its declined cleanup changes, the lines sent back to
# be translated again, by round, and the stretches of its sync shifted.
type EditsOf = Callable[
    [Path, FinishedSubtitle], tuple[tuple[Edit, ...], frozenset[Decline], tuple[Round, ...], tuple[Shift, ...]]
]

# The clean step's setting that holds the declined cleanup changes of one file.
DECLINES = "declines"
# The again step's setting that holds the lines it translates again.
AGAIN_LINES = "lines"
# The shift step's setting that holds the shifts it lays.
SHIFTS = "shifts"


def declined_step(step: Step, declines: Collection[Decline]) -> Step:
    """The clean step that keeps the declined lines as they were. No declines leave the step as it is, so the results
    made before stay reused; any make a step of their own, so this file's clean and the steps after it run again."""
    settings = tuple(s for s in step.settings if s[0] != DECLINES)
    if found := sorted(set(declines)):
        settings += ((DECLINES, json.dumps([[d.rule, d.text] for d in found], ensure_ascii=False)),)
    return replace(step, settings=settings)


def declines_of(step: Step) -> frozenset[Decline]:
    value = dict(step.settings).get(DECLINES)
    try:
        return frozenset(Decline(rule, text) for rule, text in json.loads(value)) if value else frozenset()
    except (TypeError, ValueError):
        return frozenset()


def again_step(translate: Step, lines: Round) -> Step:
    """The step that translates `lines` again with what the translation used: its model, names, rules and window."""
    found = json.dumps([[a.start, a.end, a.text] for a in lines], ensure_ascii=False)
    return replace(translate, kind=StepKind.AGAIN, settings=(*translate.settings, (AGAIN_LINES, found)))


def again_lines(step: Step) -> Round:
    value = dict(step.settings).get(AGAIN_LINES)
    try:
        return tuple(Anchor(float(s), float(e), str(t)) for s, e, t in json.loads(value)) if value else ()
    except (TypeError, ValueError):
        return ()


def with_shifts(finished: FinishedSubtitle, shifts: Sequence[Shift]) -> FinishedSubtitle:
    """The finished subtitle with `shifts` laid by a step right after its sync, in place of the ones it had. The sync
    stays as it is, so its kept result is reused, and the steps after it run again."""
    steps = tuple(step for step in finished.steps if step.kind is not StepKind.SHIFT)
    at = next((n + 1 for n, step in enumerate(steps) if step.kind is StepKind.SYNC), None)
    if shifts and at is not None:
        found = json.dumps([[s.start, s.end, s.by, s.pairs, s.runs] for s in shifts])
        steps = (*steps[:at], Step(StepKind.SHIFT, settings=((SHIFTS, found),)), *steps[at:])
    return replace(finished, steps=steps) if steps != finished.steps else finished


def shifts_of(step: Step) -> tuple[Shift, ...]:
    value = dict(step.settings).get(SHIFTS)
    try:
        return tuple(
            Shift(float(start), float(end), float(by), bool(pairs), tuple(tuple(map(float, run)) for run in runs))
            for start, end, by, pairs, runs in (json.loads(value) if value else ())
        )
    except (TypeError, ValueError):
        return ()


def asks_approval(source: Source, approval: Approval) -> bool:
    """Whether a finished subtitle from `source` waits for the user where the place asks for `approval`."""
    return approval is Approval.EVERY or (approval is Approval.TRANSLATIONS and source is Source.TRANSLATION)


def with_edits(
    finished: FinishedSubtitle,
    edits: tuple[Edit, ...],
    declines: Collection[Decline],
    rounds: Sequence[Round] = (),
    shifts: Sequence[Shift] = (),
) -> FinishedSubtitle:
    """The finished subtitle with the user's work: the edits laid over it, the declines in its clean step, its shifts
    after its sync and one again step per round sent back, last. A subtitle that is not a translation has nothing to
    translate again."""
    steps = tuple(
        declined_step(s, declines) if s.kind is StepKind.CLEAN else s
        for s in finished.steps
        if s.kind is not StepKind.AGAIN
    )
    translate = next((s for s in steps if s.kind is StepKind.TRANSLATE), None)
    if translate is not None:
        steps += tuple(again_step(translate, lines) for lines in rounds if lines)
    return with_shifts(replace(finished, edits=edits, steps=steps), shifts)


def plan_subtitles(
    item: MediaItem,
    options: SubtitlesOptions,
    tracks: TracksOptions,
    *,
    prefer: str = DEFAULT_REFERENCE_LANGUAGE,
    available: Collection[StepKind] = frozenset(StepKind),
    rule_sets: Mapping[str, RuleSet] | None = None,
    ocr_languages: Collection[str] | None = None,
    syncs: Mapping[SyncEngine, bool] | None = None,
    ai: AiModels | None = None,
    kept_as: KeptAs | None = None,
    edits_of: EditsOf | None = None,
    own_earlier: KeptAs | None = None,
    again: KeptAs | None = None,
) -> SubtitlePlan:
    """The finished subtitles the place's options ask for in this file. Into the video, the paired files are the ones
    the track plan adds, so a run that leaves the track choices out leaves their subtitle work out too; beside the
    video, every text file paired with the video is worked on, but for the ones an earlier run named with the new-file
    text. A new file the scan already paired with the video was written by an earlier run, so its original plans no work
    (`written_earlier`), where `kept_as` finds its kept result reads as that file or one of its numbered copies; where
    it does not, the work is planned again under the next free number (`Show_cleaned (2).tr.srt`). None takes every
    such file as the earlier result. Any other target that names a file the scan paired with the video, other than the
    one it replaces, or another subtitle's target, cannot be written. The plan reads nothing from disk but through
    `kept_as`, so Apply checks again before it writes. `prefer` is the language Automatic looks for first in the
    reference. `available` are the kinds of work that can run: a finished subtitle that needs another one is left out.
    `rule_sets` are the cleanup sets that exist, by name: a subtitle is cleaned with the chosen sets whose rules cover
    its language. `ocr_languages` are the Tesseract models installed, so a picture reference in a language with none
    cannot be read; None leaves that unchecked. `syncs` are the sync engines that can run, each with whether it can work
    against the audio; a sync with another engine, or against the audio with one that cannot, is left out. None leaves
    that unchecked. `ai` gives a place that chooses no model the Settings one, and the work of a model that is not
    installed is left out; None leaves both as the place has them. `edits_of` gives each finished subtitle the user's
    edits and declines, and `kept_as` then compares the result with the edits laid over it; a new file beside the video
    that no file holds yet takes the place of its earlier file, or else of the first of that file's numbered copies,
    that `own_earlier` finds is still the app's own, by any steps and edits; where none is, it takes the next free
    number. `again` finds the files beside the video the app wrote and is asked to write again: none counts as written,
    and each is replaced."""
    rule_sets = rule_sets or {}
    video = item.file.path
    timing = Timing.of(options.timing_values)
    if options == _NOTHING:
        return SubtitlePlan(video, timing=timing)
    track_plan = plan_tracks(item, tracks)
    if isinstance(track_plan, PlanRefused):
        return SubtitlePlan(video, timing=timing)
    # Last on every finished subtitle, so it fixes what the steps before it made.
    fixes = (
        (Step(StepKind.TIMING, settings=timing.settings()),)
        if options.timing is TimingFix.FIX and timing.fixes_something
        else ()
    )
    beside = options.output is not Output.VIDEO
    # Compared without case, as Windows names files.
    scanned = {str(subtitle.path).casefold() for subtitle in item.subtitles}
    if beside and again is not None:
        item = _without_marked(item, options, again, tracks.flags_from_names)
    chosen = options.rule_sets()
    # Keeping the reference's sound descriptions changes what each step that works against it sees.
    sounds = ((SOUNDS, KEEP),) if options.reference_settings.get(SOUNDS) == KEEP else ()

    def sync_step(audio: bool) -> Step:
        """The sync against the audio or against a subtitle, by the engine Best fit takes for it where chosen."""
        engine = best_fit(audio, syncs) if options.sync is SyncEngine.BEST_FIT else options.sync
        return Step(StepKind.SYNC, engine=engine, settings=tuple(sorted((*options.engine_settings(engine), *sounds))))

    sync = (sync_step(False),) if options.sync is not SyncEngine.AS_IT_IS else ()
    model = options.model or (ai.default if ai is not None else "")
    windows = ai or AiModels()
    windowing = (("context", str(windows.context)), ("window", str(windows.window)))
    resplit: tuple[Step, ...] = ()
    # The place's gap and limits the line ends keep to, where they are set; the overlap fix is the timing step's own.
    limits = tuple(setting for setting in timing.settings() if setting[0] != OVERLAPS_KEY)
    resplit_timing = (*options.timing_settings(), *limits)
    # Against the audio there are no lines to re-split onto: the Lines row steps aside and its value waits, so the sync
    # still runs rather than the whole subtitle being left out; so too where the file has no subtitle to work against.
    audio = choose_reference(item, options, prefer, tracks.flags_from_names).track is None
    lines = Lines.AS_THEY_ARE if audio else options.lines
    if sync and lines is Lines.WITH_AI:
        window = options.lines_settings.get("ai.window") or windowing[1][1]
        settings = tuple(sorted((*resplit_timing, *sounds, ("window", window))))
        resplit = (Step(StepKind.RESPLIT, settings=settings, model=model, way=Lines.WITH_AI),)
    elif sync and lines is Lines.BY_TIMING:
        # No model, so a model chosen elsewhere does not run it again.
        resplit = (Step(StepKind.RESPLIT, settings=tuple(sorted((*resplit_timing, *sounds))), way=Lines.BY_TIMING),)
    every = options.approval is Approval.EVERY

    found: list[FinishedSubtitle] = []

    def add_paired(paired: SubtitleFile) -> None:
        # A translation an earlier run wrote beside the video is a result, never a source to work on again; so is a
        # numbered new file, whatever the Output.
        if is_result(paired.path.name, options.ai_file_text) or (
            is_result(paired.path.name, options.new_file_text) and numbered_of(paired.path, video) is not None
        ):
            return
        format_ = FORMATS.get(paired.path.suffix.casefold())
        # A picture file beside the video has no text to clean, sync or re-split.
        if format_ is not None and (steps := _clean(chosen, rule_sets, paired.language) + sync + resplit + fixes):
            found.append(FinishedSubtitle(Source.PAIRED, paired.language, steps, format_, paired, waits=every))

    for kept in track_plan.kept:
        if kept.external is not None:
            if not beside:
                add_paired(kept.external)
        elif (
            _text(kept.track)
            and (clean := _clean(chosen, rule_sets, kept.track.language))
            and _wanted(kept.track, options)
        ):
            # An embedded track is timed to its own video, so it is cleaned and never synced.
            steps = (Step(StepKind.READ), *clean, *fixes)
            found.append(
                FinishedSubtitle(
                    Source.EMBEDDED,
                    kept.track.language,
                    steps,
                    track_format(kept.track),
                    track=kept.track,
                    waits=every,
                )
            )
    if beside:
        for paired in item.subtitles:
            if options.output is not Output.NEW_FILE or not is_result(paired.path.name, options.new_file_text):
                add_paired(paired)
    # A translation takes the reference's timing, so it is not synced either.
    always = options.translate is Translate.ALWAYS
    never = options.translate is Translate.NEVER
    translated = [tag for tag in options.wanted() if not never and (always or not _present(item, tag))]
    keep = options.reference_settings.get(TEXT) == KEEP
    chosen_reference = translated or sync or keep
    reference = choose_reference(item, options, prefer, tracks.flags_from_names) if chosen_reference else None
    if reference is not None and reference.track is not None:
        worked = tuple(name for name in chosen if name != LYRICS_SET and not (sounds and name == SDH_SET))
        reference = replace(reference, clean=next(iter(_clean(worked, rule_sets, reference.track.language)), None))
    if (
        keep
        and reference is not None
        and (kept_reference := _kept(item, reference, chosen, rule_sets, every, tracks.flags_from_names, fixes))
    ):
        found.append(kept_reference)
    earlier: list[FinishedSubtitle] = []
    for tag in translated:
        # The reference's own language is never translated from itself.
        if always and reference is not None and reference.track is not None and _fits(tag, reference.track):
            continue
        if (language := Language.parse(tag)) is not None:
            # The reference is cleaned for its own language before it is translated, the translation for its own.
            source = reference.track.language if reference is not None and reference.track is not None else None
            names, rules = _covering(chosen, rule_sets, source)
            translate = Step(
                StepKind.TRANSLATE, names, rules, settings=windowing, model=model, names=glossary(item, options)
            )
            steps = (translate, *_clean(chosen, rule_sets, language), *fixes)
            waits = asks_approval(Source.TRANSLATION, options.approval)
            name = options.ai_track_name.strip() if always else ""
            translation = FinishedSubtitle(
                Source.TRANSLATION,
                language,
                steps,
                "srt",
                waits=waits,
                existing=always and _present(item, tag),
                name=name,
            )
            if (
                always
                and not beside
                and any(_fits(tag, t) for t in item.file.subtitle_tracks if is_ai_track(t, options))
            ):
                earlier.append(translation)
            else:
                found.append(translation)

    ready, cannot, left_out = [], [], []
    taken = set(scanned)
    if reference is not None and reference.paired is not None:
        to_audio = sync_step(True) if sync else None
        if to_audio and StepKind.SYNC in available and (syncs is None or syncs.get(to_audio.engine, False)):
            reference = replace(reference, sync=to_audio)
        found = [left for f in found if (left := _not_against_itself(f, reference)) is not None]
    if reference is not None and reference.track is not None:
        reference = _with_starts(reference, item, track_plan.kept, options, available, tracks.flags_from_names)
    elif reference is not None and sync:
        reference = _with_starts(reference, item, track_plan.kept, options, available, tracks.flags_from_names, False)
        # Planned against a subtitle before the reference was known; Best fit takes another engine for the audio.
        audio_sync = sync_step(True)
        found = [replace(f, steps=tuple(audio_sync if s.kind is StepKind.SYNC else s for s in f.steps)) for f in found]
    for finished in found:
        if edits_of is not None:
            finished = with_edits(finished, *edits_of(video, finished))
        reasons = _reasons(finished, reference)
        if beside:
            finished = replace(finished, target=_target(finished, video, options, tracks.flags_from_names))
            key = str(finished.target).casefold()
            # Named with the new-file text after its own paired file, or with the AI text after the video, so it is the
            # result of an earlier run.
            named = options.output is Output.NEW_FILE and finished.paired is not None
            result = key in scanned and (named or (always and finished.source is Source.TRANSLATION))
            if again is not None and again(SubtitlePlan(video), finished, finished.target):
                finished = replace(finished, overwrites=True)
                result = False
            elif result and named and kept_as is not None:
                # The reference as it stands here, not as the plan ends: the kept result was made with it.
                # shortcut: where no subtitle of the plan uses the reference in the end, a subtitle that does not use
                # it is looked up under another key than Apply's and planned again; Apply then finds the copy and
                # writes nothing.
                made = SubtitlePlan(video, reference=reference)
                there = (finished.target, *numbered_copies(finished.target, (s.path for s in item.subtitles), video))
                # A numbered copy to be written again, where the plain name is the user's.
                marked = next((p for p in there[1:] if again is not None and again(made, finished, p)), None)
                same = None if marked else next((p for p in there if kept_as(made, finished, p)), None)
                if same is not None:
                    finished = replace(finished, target=same)
                else:
                    own = marked or next(
                        (p for p in there if own_earlier is not None and own_earlier(made, finished, p)), None
                    )
                    names = (finished.target.with_name(numbered_name(finished.target.name, n)) for n in count(2))
                    target = own or next(p for p in names if str(p).casefold() not in taken)
                    finished = replace(finished, target=target, overwrites=own is not None)
                    key = str(target).casefold()
                    result = False
            if result:
                earlier.append(finished)
                taken.add(key)
                continue
            if key in taken and not finished.replaces and not finished.overwrites:
                reasons += (Cannot.TARGET_EXISTS,)
            taken.add(key)
        if reasons:
            cannot.append(replace(finished, cannot=reasons))
        elif missing := _missing(finished, reference, available, ocr_languages, syncs, ai):
            left_out.append(replace(finished, missing=missing))
        else:
            ready.append(finished)
    # Kept while a subtitle written earlier was made against it, so its kept result is found under the key Apply used
    # (Review, Lines and the quality counts read it) and an edit of it plans the same steps.
    if not any(finished.uses_reference for finished in (*ready, *earlier)):
        reference = None
    added = {kept.external.path for kept in track_plan.kept if kept.external is not None}
    # Beside the video the work reaches every paired file, so none waits for Tracks to add it.
    not_added = (
        ()
        if beside
        else tuple(s for s in item.subtitles if s.path not in added and s.path.suffix.casefold() in FORMATS)
    )
    rate = next((track.video.frame_rate for track in item.file.video_tracks if track.video is not None), None)
    return SubtitlePlan(
        video, tuple(ready), reference, tuple(cannot), tuple(left_out), not_added, tuple(earlier), timing, rate
    )


_NOTHING = SubtitlesOptions()


def best_fit(audio: bool, syncs: Mapping[SyncEngine, bool] | None = None) -> SyncEngine:
    """The engine Best fit takes for a sync against the audio or against a subtitle: the one that fits, else the first
    of `syncs` (the engines that can run, each with whether it can work against the audio) that can, in the order they
    fit. The one that fits where none can or `syncs` is unchecked."""
    order = _FITS[audio]
    if syncs is None:
        return order[0]
    return next((engine for engine in order if engine in syncs and (syncs[engine] or not audio)), order[0])


def checks_speech(reference: ReferenceTrack | None) -> bool:
    """Whether the syncs against `reference` are checked against the speech: where its speech map is read, by Silero
    on any track, or by its energy from a track with a centre channel. Mixed down from stereo, music and laughter pass
    for speech by their energy often enough that a right sync lies off it in several stretches."""
    starts = reference.starts if reference is not None else None
    if starts is None or reference is None:
        return False
    return reference.voice or int(dict(starts.settings).get(CHANNELS) or 0) >= CENTRE_FROM


def reads_speech(reference: ReferenceTrack | None) -> bool:
    """Whether the starts step runs: to move a text reference's starts, or, for the audio as the reference, to read the
    map its syncs are checked against, which is not done where nothing would check them."""
    if reference is None or reference.starts is None:
        return False
    return reference.track is not None or reference.paired is not None or checks_speech(reference)


def reads_words(step: Step) -> bool:
    """Whether `step` is a re-split that starts its lines on the words heard in the video, which the place's Heard
    words setting says unless it turns them off."""
    return step.kind is StepKind.RESPLIT and dict(step.settings).get(HEARD) != HEARD_OFF


def reads_captions(reference: ReferenceTrack | None) -> bool:
    """Whether the syncs against `reference` look for burned-in captions: where a text reference is checked on the
    speech, so its holes are known."""
    return (
        reference is not None and reference.track is not None and reads_speech(reference) and checks_speech(reference)
    )


def _covering(
    chosen: tuple[str, ...], rule_sets: Mapping[str, RuleSet], language: Language | None
) -> tuple[tuple[str, ...], str]:
    """The chosen sets that exist and work on `language`, and the fingerprint of their rules. A set that was deleted
    or whose file is broken is left out, and so is a set whose rules are all for other languages."""
    names = tuple(name for name in chosen if (found := rule_sets.get(name)) is not None and found.covers(language))
    return names, "+".join(f"{name}:{rule_sets[name].fingerprint}" for name in names)


def _clean(chosen: tuple[str, ...], rule_sets: Mapping[str, RuleSet], language: Language | None) -> tuple[Step, ...]:
    names, rules = _covering(chosen, rule_sets, language)
    return (Step(StepKind.CLEAN, names, rules),) if names else ()


def _kept(
    item: MediaItem,
    reference: ReferenceTrack,
    chosen: tuple[str, ...],
    rule_sets: Mapping[str, RuleSet],
    waits: bool,
    flags_from_names: bool = True,
    fixes: tuple[Step, ...] = (),
) -> FinishedSubtitle | None:
    """The picture reference's text as a subtitle of its own, cleaned like any; None for a text reference, which is text
    already, and where the file holds a text subtitle like the one it would make (its language, not forced, hearing
    impaired alike), which is what a second run would otherwise add again."""
    track = reference.track
    if track is None or reference.paired is not None or track.codec != PGS:
        return None
    wanted = kept_flags(track, flags_from_names).hearing_impaired

    def like(text: Track) -> bool:
        flags = flags_with_name(text) if flags_from_names else text.flags
        language = text.language.alpha3 if text.language is not None else None
        same = language == (track.language.alpha3 if track.language is not None else None)
        return _text(text) and same and not flags.forced and flags.hearing_impaired == wanted

    files = (stand_in(subtitle, index) for index, subtitle in enumerate(item.subtitles))
    if any(like(t) for t in (*item.file.subtitle_tracks, *files)):
        return None
    steps = (Step(StepKind.KEEP), *_clean(chosen, rule_sets, track.language), *fixes)
    return FinishedSubtitle(Source.REFERENCE, track.language, steps, "srt", track=track, waits=waits)


def kept_flags(track: Track, flags_from_names: bool = True) -> TrackFlags:
    """The flags of a kept reference: default and forced off, hearing impaired as the picture track has it, from its
    name too where the place reads flags from names."""
    flags = flags_with_name(track) if flags_from_names else track.flags
    return TrackFlags(hearing_impaired=flags.hearing_impaired)


def _not_against_itself(finished: FinishedSubtitle, reference: ReferenceTrack) -> FinishedSubtitle | None:
    """The reference file is never re-split onto itself. Its sync moves it onto the reference synced to the audio; where
    the engine cannot work against the audio there is none, and it is left in its own time. None where nothing is
    left."""
    if finished.paired is None or reference.paired is None or finished.paired.path != reference.paired.path:
        return finished
    dropped = (StepKind.RESPLIT,) if reference.sync is not None else (StepKind.SYNC, StepKind.RESPLIT)
    steps = tuple(step for step in finished.steps if step.kind not in dropped)
    return replace(finished, steps=steps) if steps else None


def _with_starts(
    reference: ReferenceTrack,
    item: MediaItem,
    kept: Sequence[PlannedTrack],
    options: SubtitlesOptions,
    available: Collection[StepKind],
    flags_from_names: bool = True,
    move: bool = True,
) -> ReferenceTrack:
    """The text reference with its starts moved to the speech of one audio track, unless the place keeps them; where
    the video has no audio or ffmpeg is missing, with the reason they stay. Without `move`, for the audio as the
    reference, only the speech map is read, whatever the place says of the starts, and nothing is said where it cannot
    be: syncing against the audio needs the same audio and ffmpeg."""
    settings = options.reference_settings
    if move and settings.get(STARTS) == AS_THEY_ARE:
        return reference
    language = reference.track.language if reference.track is not None else None
    chosen, fallback = speech_track(item, kept, language, options.speech_audio, flags_from_names)
    reference = replace(reference, audio_fallback=fallback)
    audio = item.file.audio_tracks
    if chosen is None:
        return replace(reference, no_starts=NoStarts.NO_AUDIO) if move else reference
    if StepKind.STARTS not in available:
        return replace(reference, no_starts=NoStarts.FFMPEG) if move else reference
    channels = chosen.audio.channels if chosen.audio is not None and chosen.audio.channels else 0
    own = (AUDIO, str(audio.index(chosen))), (CHANNELS, str(channels))
    longest = ((LONGEST_MOVE, value),) if move and (value := settings.get(LONGEST_MOVE)) else ()
    sounds = ((SOUNDS, KEEP),) if move and settings.get(SOUNDS) == KEEP else ()
    starts = Step(StepKind.STARTS, settings=(*own, *longest, *sounds))
    return replace(
        reference, starts=starts, voice=StepKind.VOICE in available, words=move and StepKind.WORDS in available
    )


def speech_track(
    item: MediaItem,
    kept: Sequence[PlannedTrack],
    language: Language | None,
    chosen: TrackMatch,
    flags_from_names: bool = True,
) -> tuple[Track | None, bool]:
    """The audio track the speech is read from, and whether the place chose a group this file has none of. The chosen
    group's first track; else Automatic's, among the tracks that are not commentary: in the order the new file keeps
    them, a track in `language` that is lossy with a centre channel, then any in `language`, then any kept one, then
    any of the video's; with no `language` (the audio as the reference), every kept track is in it. A lossless or
    object-based track reads as well but takes far longer to decode."""
    spoken = [track for track in item.file.audio_tracks if not flags_with_name(track).commentary]
    if chosen != TrackMatch():
        found = next((t for t in item.file.audio_tracks if matches(chosen, t, flags_from_name=flags_from_names)), None)
        if found is not None:
            return found, False
    kept_audio = [k.track for k in kept if k.external is None and k.track in spoken]
    in_language = [track for track in kept_audio if language is None or _same_language(track.language, language)]
    light = [track for track in in_language if _light(track)]
    return next(iter((*light, *in_language, *kept_audio, *spoken)), None), chosen != TrackMatch()


# The lossy codecs, which decode in a fraction of a lossless track's time.
# shortcut: DTS is left out, since Matroska names DTS-HD MA as DTS too; tell its core apart once a track carries its
# profile.
_LOSSY = ("A_AC3", "A_EAC3", "A_AAC", "A_OPUS", "A_VORBIS", "A_MPEG/L3")


def _light(track: Track) -> bool:
    audio = track.audio
    return (
        track.codec.upper().startswith(_LOSSY)
        and audio is not None
        and (audio.channels or 0) >= CENTRE_FROM
        and audio.object_audio is ObjectAudio.NONE
    )


def _same_language(one: Language | None, other: Language | None) -> bool:
    return one is not None and other is not None and one.alpha3 == other.alpha3


def _target(finished: FinishedSubtitle, video: Path, options: SubtitlesOptions, flags_from_names: bool = True) -> Path:
    """Where a finished subtitle is written beside the video: in place of its paired file, beside it named with the
    new-file text, or, for one with no file of its own, named by its language."""
    if finished.paired is None:
        flags = finished.track.flags if finished.track is not None else None
        if finished.source is Source.REFERENCE and finished.track is not None:
            flags = kept_flags(finished.track, flags_from_names)
        forced, sdh = (flags.forced, flags.hearing_impaired) if flags is not None else (False, False)
        always = finished.source is Source.TRANSLATION and options.translate is Translate.ALWAYS
        stem = video.stem + options.ai_file_text if always else video.stem
        return video.with_name(language_name(stem, finished.language, finished.format, forced=forced, sdh=sdh))
    path = finished.paired.path
    if options.output is Output.REPLACE:
        return path
    return path.with_name(new_file_name(path.name, options.new_file_text))


def _without_marked(
    item: MediaItem, options: SubtitlesOptions, again: KeptAs, flags_from_names: bool = True
) -> MediaItem:
    """The file without the marked subtitles the app made of no file beside the video, its translations and kept
    references, so each is planned as before it was written: once there, it is what says there is nothing to make."""
    video = item.file.path
    made: list[FinishedSubtitle] = []
    if options.translate is not Translate.NEVER:
        languages = (Language.parse(tag) for tag in options.wanted())
        made += [FinishedSubtitle(Source.TRANSLATION, language, (), "srt") for language in languages if language]
    if options.reference_settings.get(TEXT) == KEEP:
        pictures = (track for track in item.file.subtitle_tracks if track.codec == PGS)
        made += [FinishedSubtitle(Source.REFERENCE, t.language, (), "srt", track=t) for t in pictures]
    targets = [(finished, _target(finished, video, options, flags_from_names)) for finished in made]
    marked = {str(path).casefold() for finished, path in targets if again(SubtitlePlan(video), finished, path)}
    return replace(item, subtitles=tuple(s for s in item.subtitles if str(s.path).casefold() not in marked))


def _reasons(finished: FinishedSubtitle, reference: ReferenceTrack | None) -> tuple[Cannot, ...]:
    no_text = reference is None or reference.track is None
    kinds = {step.kind for step in finished.steps}
    reasons = []
    if StepKind.TRANSLATE in kinds and no_text:
        reasons.append(Cannot.NO_REFERENCE)
    return tuple(reasons)


def _missing(
    finished: FinishedSubtitle,
    reference: ReferenceTrack | None,
    available: Collection[StepKind],
    ocr_languages: Collection[str] | None,
    syncs: Mapping[SyncEngine, bool] | None,
    ai: AiModels | None,
) -> tuple[StepKind, ...]:
    """The kinds of work the finished subtitle needs that are not available: its steps, the reading of the reference
    it works against, and the wait for approval. Reading a picture reference is not available either where Tesseract
    has no model for its language, and syncing is not where the engine it asks for cannot run or cannot work against
    the audio the reference is. AI work needs a server that answers and its model installed there."""
    needed = {step.kind for step in finished.steps}
    lacking: set[StepKind] = set()
    if finished.uses_reference and reference is not None and (read := reference.step) is not None:
        needed.add(read.kind)
        if (
            read.kind is StepKind.OCR
            and ocr_languages is not None
            and reference.track is not None
            and tesseract_code(reference.track.language) not in ocr_languages
        ):
            lacking.add(StepKind.OCR)
    for step in finished.steps if syncs is not None else ():
        if step.kind is not StepKind.SYNC:
            continue
        if step.engine not in syncs:  # type: ignore[operator]
            lacking.add(StepKind.SYNC)
        elif reference is not None and reference.track is None and not syncs[step.engine]:  # type: ignore[index]
            needed.add(StepKind.AUDIO)
            lacking.add(StepKind.AUDIO)
    for step in finished.steps:
        if step.uses_ai:
            needed.add(StepKind.AI)
            if ai is not None and step.model not in ai.installed:
                needed.add(StepKind.MODEL)
                lacking.add(StepKind.MODEL)
    if finished.waits:
        needed.add(StepKind.APPROVAL)
    return tuple(kind for kind in StepKind if kind in needed and (kind not in available or kind in lacking))


def glossary(item: MediaItem, options: SubtitlesOptions) -> tuple[str, ...]:
    """The names a translation of the file keeps as they are: the show's or movie's title unless the place takes it
    out, then the place's kept names, each once whatever its case."""
    identity = item.identity
    title = identity.title if isinstance(identity, Movie) else identity.show
    titles = () if options.names.get(title) is Wanted.NOT_HERE else (title,)
    found: dict[str, str] = {}
    for name in (*titles, *options.kept_names()):
        if name.strip():
            found.setdefault(name.strip().casefold(), name.strip())
    return tuple(found.values())


def choose_reference(
    item: MediaItem,
    options: SubtitlesOptions,
    prefer: str = DEFAULT_REFERENCE_LANGUAGE,
    flags_from_names: bool = True,
) -> ReferenceTrack:
    """What a file's sync, re-split and translation work against: the place's choice where the file has a track or
    paired file of that group, else Automatic's. Automatic takes a text track in the `prefer` language, then a paired
    text file in it, then a picture track in it; then any text track, then any picture track. A paired file in another
    language is never Automatic's, and neither is a forced track or file, whose few lines would pull a whole subtitle
    onto them: where there is no other, the reference is the audio. The flags a track's name implies count as set when
    `flags_from_names`, as in the groups of the Tracks tab."""
    chosen = options.reference
    if chosen.kind is ReferenceKind.AUDIO:
        return ReferenceTrack(None)
    # A translation an earlier run made is never translated from again.
    subtitles = [t for t in item.file.subtitle_tracks if not is_ai_track(t, options)]
    files = reference_files(item, options)
    # A stand-in's id is negative, so it never meets an embedded track's.
    by_id = {track.id: paired for paired, track in files}
    stand_ins = [track for _, track in files]

    def found(track: Track | None, fallback: bool = False) -> ReferenceTrack:
        return ReferenceTrack(track, fallback, by_id.get(track.id) if track is not None else None)

    if chosen.kind is ReferenceKind.TRACK and (
        chosen_track := next(
            (t for t in (*subtitles, *stand_ins) if matches(chosen.track, t, flags_from_name=flags_from_names)), None
        )
    ):
        return found(chosen_track)
    preferred = TrackMatch(kind=KindTest.SUBTITLE, languages=[prefer])

    def fits(track: Track) -> bool:
        return matches(preferred, track, flags_from_name=flags_from_names)

    def whole(track: Track) -> bool:
        return not (flags_with_name(track) if flags_from_names else track.flags).forced

    picture = [t for t in subtitles if t.codec == PGS and whole(t)]
    text = [t for t in subtitles if _text(t) and whole(t)]
    in_language = [t for t in (*text, *filter(whole, stand_ins), *picture) if fits(t)]
    track = next(iter((*in_language, *text, *picture)), None)
    return found(track, fallback=chosen.kind is ReferenceKind.TRACK)


def reference_files(item: MediaItem, options: SubtitlesOptions) -> list[tuple[SubtitleFile, Track]]:
    """The paired files that can be the reference, each with the track it stands in as: the text files beside the
    video, but for one the app wrote (named with the new-file or AI text)."""
    return [
        (paired, stand_in(paired, index))
        for index, paired in enumerate(item.subtitles)
        if paired.path.suffix.casefold() in FORMATS
        and not is_result(paired.path.name, options.new_file_text)
        and not is_result(paired.path.name, options.ai_file_text)
    ]


def is_ai_track(track: Track, options: SubtitlesOptions) -> bool:
    """Whether the track is a translation an earlier run put into the video, named with the AI track name.

    shortcut: known by its name only, so a track renamed since (by Names or by hand) is translated again and can be the
    reference; mark the track itself once the mux can write a tag of its own."""
    name = options.ai_track_name.strip().casefold()
    return track.kind is TrackKind.SUBTITLE and bool(name) and track.name.strip().casefold() == name


def _text(track: Track) -> bool:
    return track.kind is TrackKind.SUBTITLE and track.subtitle is not None and track.subtitle.text_based


def track_format(track: Track) -> str:
    """The extension a text track has outside the video: what mkvextract writes it as."""
    return _TEXT_FORMATS.get(track.codec.upper(), "srt")


def _wanted(track: Track, options: SubtitlesOptions) -> bool:
    return any(_fits(tag, track) for tag in options.wanted())


def _present(item: MediaItem, tag: str) -> bool:
    """Whether any subtitle of the file is in the language: a track of any kind, or a paired file, added or not."""
    files = (stand_in(subtitle, index) for index, subtitle in enumerate(item.subtitles))
    return any(_fits(tag, track) for track in (*item.file.subtitle_tracks, *files))


def _fits(tag: str, track: Track) -> bool:
    return matches(TrackMatch(kind=KindTest.SUBTITLE, languages=[tag]), track)
