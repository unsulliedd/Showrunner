"""What the Preview place draws, as plain lists and dicts for QML: the run's changes grouped by kind, each kind ticked
or not for this run, and one card per file with what changes in it.

Two plans come in. `run` is planned with the unticked kinds emptied, as Apply will run it; `full` with every kind in,
so an unticked kind can still show what it would do. Files out of the run are in both plans and only out of the counts
here and of the job (`create_job(left_out_files=...)`): the excluded ones, saved with the workspace, and the unticked
ones, skipped this time only.
"""

from __future__ import annotations

import html
from collections import Counter
from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from showrunner.app.ai import AI
from showrunner.app.ai.models import app_model
from showrunner.app.batches.batch import Media
from showrunner.app.jobs.blocked import StageBlock, blocked_stages
from showrunner.app.jobs.counts import file_parts, ruled_flags
from showrunner.app.jobs.groups import ChangeGroup
from showrunner.app.jobs.preview import FileOutcome, FilePreview
from showrunner.app.jobs.results import ResultStore
from showrunner.app.profiles.profile import Profile
from showrunner.app.settings.app_settings import AppSettings, load_settings
from showrunner.app.storage.paths import results_dir
from showrunner.core.language import Language
from showrunner.core.media import Episode, MediaItem
from showrunner.core.naming.names import channel_layout, codec_display
from showrunner.core.track import ObjectAudio, Track, TrackFlags, TrackKind, flags_with_name
from showrunner.stages.metadata import MetadataPlan
from showrunner.stages.metadata.plan import FLAG_FIELDS
from showrunner.stages.mux.options import MuxOptions
from showrunner.stages.subtitles import (
    FinishedSubtitle,
    Lines,
    ReferenceTrack,
    Source,
    Step,
    StepKind,
    SubtitlePlan,
    checks_speech,
    reads_words,
)
from showrunner.stages.subtitles.anchors import Anchors
from showrunner.stages.subtitles.beside import numbered_of, reads_as_original, written_before
from showrunner.stages.subtitles.plan import PGS
from showrunner.stages.subtitles.quality import QualityReport
from showrunner.stages.subtitles.resplit_ai import ResplitReport
from showrunner.stages.subtitles.starts import StartsReport
from showrunner.stages.subtitles.sync import MEANING_FAILED, MEANING_UNCOVERED, SyncReport
from showrunner.stages.subtitles.translate import TranslateReport
from showrunner.stages.tracks import NO_LANGUAGE, TrackPlan, TracksOptions, is_paired
from showrunner.tools.mkvtoolnix.propedit import Property
from showrunner.ui.i18n.catalog import tr, tr_plural
from showrunner.ui.quick.names import blocked_lines
from showrunner.ui.quick.server import model_title
from showrunner.ui.quick.tracks import (
    KINDS,
    BatchView,
    Seen,
    code,
    item_number,
    item_title,
    language_kind,
    new_names,
    new_title,
    seen,
)

# The flags that tell tracks of a language apart, in the order they are named.
_WHAT = ("commentary", "hearing_impaired", "visual_impaired", "forced")
# The phases whose work needs a program (and its data), or an AI server and its model, that may be missing, so the
# words say which.
NEEDS = ("reference", "read", "ocr", "audio", "ai", "model", "no_model")
# The kinds of change of each group, in the order its card lists them.
LINES: dict[ChangeGroup, tuple[str, ...]] = {
    ChangeGroup.TRACKS: ("new_file", "order", "flags"),
    ChangeGroup.NAMES: ("titles", "names", "languages", "implied"),
    ChangeGroup.SUBTITLES: ("subtitles", "subtitle_file"),
}
GROUP_ICONS = {ChangeGroup.TRACKS: "audio", ChangeGroup.NAMES: "names", ChangeGroup.SUBTITLES: "subs"}
_SINGLE = ("new_file", "order", "subtitle_file")  # kinds of change a file has at most one of
FILTERS = ("all", "look")
# A file's state in Preview: in the run, in it but needing a look, unticked (skipped this time), or excluded.
OUT_STATES = ("out", "excluded", "waiting")
# What no stage of this version changes, listed under "Stays as it is".
STAYS = ("chapters", "attachments", "artwork")
_LOOK = (FileOutcome.REFUSED, FileOutcome.NEEDS_REMUX, FileOutcome.UNWRITTEN, FileOutcome.MISSING)


@dataclass(frozen=True, slots=True)
class PreviewInput:
    items: Sequence[MediaItem]
    media: Media
    tracks: TracksOptions
    mux: MuxOptions
    run: Sequence[FilePreview]  # empty until the run plan for the batch's files arrived
    full: Sequence[FilePreview]
    groups_out: Set[ChangeGroup] = frozenset()
    files_out: Set[Path] = frozenset()  # left out of this run alone
    excluded: Set[Path] = frozenset()  # out of every run until included again
    # Held by a job until approved on the Review screen: out of every run, so no second job takes them.
    waiting: Set[Path] = frozenset()
    blocks: dict[str, StageBlock] = field(default_factory=dict)
    # Each file's own options, which differ from the open place's where it or a place between them chose otherwise.
    profiles: Mapping[Path, Profile] = field(default_factory=dict)
    mkvtoolnix_missing: bool = False
    filter: str = "all"
    failures: Mapping[str, str] = field(default_factory=dict)  # why a file's tracks could not be read, by path
    unsure: Set[Path] = frozenset()  # the scan found more than one subtitle file that fits
    # By group, how many places inside the open place hold a tick of their own that is not the open place's.
    held_inside: Mapping[ChangeGroup, int] = field(default_factory=dict)


def parts(file: FilePreview | None) -> dict[str, int]:
    """A file's changes by kind: the new file, its track order and the flags the rules move (Tracks and new files),
    then titles, track names, languages and the flags a name implies (Names and flags), then the finished
    subtitles and the new file only they ask for (Subtitles). They add up to `count_changes`."""
    if file is None:
        return dict.fromkeys((key for keys in LINES.values() for key in keys), 0)
    return dict(file_parts(file))


def _group_count(found: dict[str, int], group: ChangeGroup) -> int:
    return sum(found[key] for key in LINES[group])


def _by_path(files: Sequence[FilePreview]) -> dict[Path, FilePreview]:
    return {f.item.file.path: f for f in files}


def _writing(given: PreviewInput, run: dict[Path, FilePreview]) -> tuple[list[MediaItem], list[MediaItem]]:
    """The files in the run, and of those the ones Apply writes: a file whose plans write nothing (MKVToolNix
    missing) is a look, not a run."""
    out = given.files_out | given.excluded | given.waiting
    included = [i for i in given.items if i.file.path not in out]
    return included, [i for i in included if (f := run.get(i.file.path)) is not None and f.writes]


def totals(given: PreviewInput) -> tuple[int, int]:
    """The changes Apply writes and the files they are in, without building Preview's cards."""
    run = _by_path(given.run)
    per_file = [sum(parts(run.get(i.file.path)).values()) for i in _writing(given, run)[1]]
    return sum(per_file), sum(n > 0 for n in per_file)


def skipped(given: PreviewInput, written: int) -> int:
    """The planned changes this run leaves out with its unticked kinds and files; they stay planned. `written` is
    what Apply writes, the first of `totals`."""
    if not given.run:
        return 0
    full = _by_path(given.full)
    planned = sum(
        sum(parts(f).values())
        for i in given.items
        if i.file.path not in given.excluded | given.waiting and (f := full.get(i.file.path)) is not None and f.writes
    )
    return max(planned - written, 0)


def preview_page(given: PreviewInput) -> dict[str, object]:
    run, full = _by_path(given.run), _by_path(given.full)
    included, writing = _writing(given, run)
    run_parts = {i.file.path: parts(run.get(i.file.path)) for i in given.items}
    full_parts = {i.file.path: parts(full.get(i.file.path)) for i in given.items}
    changes, files = totals(given)
    run_view = BatchView.build(given.items, given.tracks, given.run, given.failures)
    full_view = BatchView.build(given.items, given.tracks, given.full, given.failures)
    shown = _shown_groups(given, full_parts)
    rows = [_row(given, item, run_view, full_view, run_parts[item.file.path], shown) for item in given.items]
    counts = {"all": len(rows), "look": sum(r["state"] == "look" for r in rows)}
    stays = ([tr("preview.stays.file_names")] if not given.mux.suffix else []) + [
        tr(f"preview.stays.{k}") for k in STAYS
    ]
    if ChangeGroup.SUBTITLES not in shown:
        stays.insert(0, tr("preview.stays.subtitles"))
    return {
        "count": changes,
        "files": files,
        "title": _changes_in(changes, files) if changes else tr("preview.nothing"),
        "groups": [_group(given, group, included, writing, run_parts, full_parts) for group in shown],
        "stays": stays,
        "filters": [{"key": key, "label": tr(f"preview.filter.{key}"), "count": counts[key]} for key in FILTERS],
        "rows": _with_seasons(given.items, [r for r in rows if _shown(given.filter, str(r["state"]))]),
        "apply_text": _apply_text(given, full_parts, changes, files) if changes else tr("preview.apply_none"),
    }


def track_text(track: Track) -> str:
    """A subtitle track in words, by language, format and what it is: "English SubRip", "English PGS (SDH)"."""
    flags = flags_with_name(track)
    what = [tr(f"tracks.what.{flag}") for flag in _WHAT if getattr(flags, flag)]
    language = track.language.name if track.language is not None else tr("tracks.no_language")
    named = f"{language} {codec_display(track.codec, ObjectAudio.NONE)}"
    return f"{named} ({', '.join(what)})" if what else named


def audio_text(track: Track) -> str:
    """An audio track in words, by language, format, channels and what it is: "English TrueHD Atmos 7.1"."""
    flags = flags_with_name(track)
    what = [tr(f"tracks.what.{flag}") for flag in _WHAT if getattr(flags, flag)]
    language = track.language.name if track.language is not None else tr("tracks.no_language")
    audio = track.audio
    codec = codec_display(track.codec, audio.object_audio if audio is not None else ObjectAudio.NONE)
    named = " ".join(p for p in (language, codec, channel_layout(audio.channels if audio else None)) if p)
    return f"{named} ({', '.join(what)})" if what else named


def reference_text(reference: ReferenceTrack) -> str:
    """What a file works against: the track, read by OCR where it is a picture, a paired file, or the audio."""
    if reference.track is None:
        return tr("subtitles.reference.audio")
    text = group_text(reference.track)
    text = tr("subtitles.reference.ocr_of", track=text) if reference.track.codec == PGS else text
    return tr("subtitles.reference.at_speech", reference=text) if reference.starts is not None else text


def works_against(plan: SubtitlePlan, store: ResultStore | None = None) -> str:
    """The plan's reference in words, with what the move of its starts did once it ran, or why they stay as they are;
    empty for a plan with no reference."""
    if plan.reference is None:
        return ""
    found = [reference_text(plan.reference)]
    if (report := kept_starts(plan, store)) is not None:
        found.append(starts_found(report))
    if plan.reference.no_starts is not None:
        found.append(tr(f"subtitles.starts.needs.{plan.reference.no_starts.value}"))
    return f" {tr('status.separator')} ".join(found)


def starts_found(report: StartsReport) -> str:
    """ "moved 41 starts, by 0.40 s at the median", or that none was."""
    if not report.moved:
        return tr("subtitles.starts.found.none")
    return tr_plural("subtitles.starts.found.moved", report.moved, median=f"{report.median:.2f}")


def group_text(track: Track) -> str:
    """A reference group in words: the track, or the paired file a stand-in track is, said apart from a track."""
    text = track_text(track)
    return tr("subtitles.reference.file_of", track=text) if is_paired(track) else text


def clock(seconds: float) -> str:
    """ "1:58", "1:02:03"."""
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    return f"{hours}:{rest // 60:02d}:{rest % 60:02d}" if hours else f"{rest // 60}:{rest % 60:02d}"


# A stretch under this is the rounding of a frame rate, not a change worth saying.
_STRETCH_SHOWN = 0.0004
# Parts beyond this many are said by their range, and cuts by their count.
_PARTS_LISTED = 4


def sync_found(report: SyncReport, short: bool = False) -> str:
    """What a sync step found, in words: how far it moved the subtitle or that it was already in time, and any doubt.
    `short` is the form for a narrow column, which says a result in parts by their count only."""
    separator = f" {tr('status.separator')} "
    found = sync_moved(report, short)
    if report.shifted:
        found += separator + tr_plural("review.sync.shifts", report.shifted)
    if report.parts and short:
        return found + separator + tr("subtitles.sync.found.short.review") if report.needs_review else found
    if report.captioned:
        found += separator + tr_plural("subtitles.sync.found.captioned", report.captioned)
    if report.heard:
        found += separator + tr_plural("subtitles.sync.found.heard", report.heard)
    if report.placed > report.captioned + report.heard:
        found += separator + tr_plural("subtitles.sync.found.placed", report.placed - report.captioned - report.heard)
    if report.unchecked:
        spans = ", ".join(
            tr("subtitles.sync.found.span", start=clock(start), end=clock(end)) for start, end in report.unchecked
        )
        found += f" {tr('status.separator')} " + tr("subtitles.sync.found.unchecked", stretches=spans)
    if reason := sync_reason(report):
        found += separator + reason
    if report.needs_review and report.accepted:
        found += f" {tr('status.separator')} " + tr("subtitles.sync.found.accepted")
    return found


def sync_moved(report: SyncReport, short: bool = False) -> str:
    """How far a sync moved the subtitle, or that it was already in time."""
    if report.parts and short:
        return _parts(report, short=True)
    if report.in_sync:
        return tr("subtitles.sync.found.in_sync", shift=f"{report.shift:.2f}")
    if report.parts:
        return _parts(report)
    if abs(report.scale - 1.0) > _STRETCH_SHOWN:
        return tr("subtitles.sync.found.stretched", offset=f"{report.offset:+.2f}", scale=f"{report.scale:.4f}")
    return tr("subtitles.sync.found.moved", offset=f"{report.offset:+.2f}")


def sync_reason(report: SyncReport) -> str:
    """Why a sync needs review; empty where it does not."""
    separator = f" {tr('status.separator')} "
    unplaced = tr_plural("subtitles.sync.found.unplaced", report.unplaced) if report.unplaced else ""
    pairs = _off_pairs(report)
    if report.off_speech:
        found = tr("subtitles.sync.found.off_speech", stretches=_stretches(report.off_speech))
        return found + "".join(separator + reason for reason in (pairs, unplaced) if reason)
    if pairs or unplaced:
        reason = separator.join(reason for reason in (pairs, unplaced) if reason)
        return tr("subtitles.sync.found.review_because", reason=reason)
    if report.needs_review:
        return tr("subtitles.sync.found.review", score=f"{report.score:.2f}")
    return ""


def _stretches(stretches: Sequence[tuple[float, float, float]]) -> str:
    """ "13:25-15:10 by +1.2 s, 20:17-21:23 by -2.3 s"."""
    return ", ".join(
        tr("subtitles.sync.found.stretch", start=clock(start), end=clock(end), shift=f"{shift:+.1f}")
        for start, end, shift in stretches
    )


def _off_pairs(report: SyncReport) -> str:
    """Where the result lies off the meaning pairs, each place where there are few, else their count and the largest
    move; empty where it does not."""
    if not report.off_pairs:
        return ""
    if len(report.off_pairs) > _PARTS_LISTED:
        largest = max((shift for *_, shift in report.off_pairs), key=abs)
        return tr("subtitles.sync.found.pairs_many", count=len(report.off_pairs), shift=f"{largest:+.1f}")
    return tr("subtitles.sync.found.pairs", stretches=_stretches(report.off_pairs))


def doubt_note(report: SyncReport | None) -> str:
    """That the engine doubted its result and the meaning pairs agree with it, so it is not marked; empty otherwise."""
    if report is None or not report.doubt_set_aside:
        return ""
    engine = tr(f"subtitles.sync.{report.engine}")
    return tr("subtitles.sync.found.doubt_set_aside", engine=engine, score=f"{report.score:.2f}")


def _parts(report: SyncReport, short: bool = False) -> str:
    """ "moved in 3 parts: -0.90 s, +1.81 s from 11:23, +4.76 s from 14:35", with the stretch where there is one."""
    count = len(report.parts)
    stretched = abs(report.scale - 1.0) > _STRETCH_SHOWN
    scale = f"{report.scale:.4f}"
    if short:
        if stretched:
            return tr("subtitles.sync.found.short.parts_stretched", count=count, scale=scale)
        return tr("subtitles.sync.found.short.parts", count=count)
    if count > _PARTS_LISTED:
        levels = [level for _, _, level in report.parts]
        low, high = f"{min(levels):+.2f}", f"{max(levels):+.2f}"
        key = "subtitles.sync.found.parts_range_stretched" if stretched else "subtitles.sync.found.parts_range"
        return tr(key, count=count, scale=scale, low=low, high=high)
    said = ", ".join(
        tr("subtitles.sync.found.part_from", offset=f"{level:+.2f}", at=clock(start))
        if number
        else tr("subtitles.sync.found.part_first", offset=f"{level:+.2f}")
        for number, (start, _, level) in enumerate(report.parts)
    )
    key = "subtitles.sync.found.parts_stretched" if stretched else "subtitles.sync.found.parts"
    return tr(key, count=count, scale=scale, parts=said)


def _cuts(at: Sequence[float]) -> str:
    """ "2 cuts at 11:23 and 14:35", or the count alone where there are many."""
    if len(at) > _PARTS_LISTED:
        return tr("subtitles.sync.meaning.cuts_many", count=len(at))
    return tr_plural("subtitles.sync.meaning.cuts", len(at), at=_listed([clock(when) for when in at]))


def _listed(items: list[str]) -> str:
    """ "a", "a and b", "a, b and c"."""
    if len(items) < 2:
        return "".join(items)
    return tr("common.list_and", list=tr("common.list_separator").join(items[:-1]), last=items[-1])


def _rate(value: float) -> str:
    return f"{value:g}"


def meaning_found(report: SyncReport | None, anchors: Anchors | None, short: bool = False) -> tuple[str, str]:
    """What pairing lines by meaning gave a sync, in words, with its tone (`ink`, `faint` or `danger`); empty where
    it was not looked for. `short` is the form for a narrow column: the counts and whether the rate was corrected."""
    if report is None or not report.meaning:
        return "", ""
    kind, _, detail = report.meaning.partition(":")
    if short:
        return _meaning_short(kind, report, anchors)
    if kind == MEANING_UNCOVERED:
        language = Language.parse(detail)
        return tr("subtitles.sync.meaning.uncovered", language=language.name if language else detail), "faint"
    if kind == MEANING_FAILED:
        return tr("subtitles.sync.meaning.failed", reason=detail.splitlines()[0] if detail else ""), "danger"
    if anchors is None:
        return "", ""
    if not anchors.trusted:
        # Only the pairs that agree with their neighbours count towards trust, so they are the number said.
        return tr("subtitles.sync.meaning.untrusted", matched=anchors.steady, lines=anchors.lines), "faint"
    parts = [tr("subtitles.sync.meaning.matched", matched=anchors.matched, lines=anchors.lines)]
    if anchors.rates is not None and report.stretch != 1.0:
        parts.append(tr("subtitles.sync.meaning.rate", timed=_rate(anchors.rates[0]), video=_rate(anchors.rates[1])))
    if report.parts:
        parts.append(_cuts([start for start, _, _ in report.parts[1:]]))
    elif report.unused:
        key = "subtitles.sync.meaning.not_acted" if report.one_shift else "subtitles.sync.meaning.not_acted_speech"
        parts.append(tr(key, cuts=_cuts([start for start, _, _ in report.unused[1:]])))
    if anchors.alone:
        key = "subtitles.sync.meaning.alone_moved" if report.parts else "subtitles.sync.meaning.alone"
        parts.append(tr_plural(key, len(anchors.alone)))
    return f" {tr('status.separator')} ".join(parts), "ink"


def _meaning_short(kind: str, report: SyncReport, anchors: Anchors | None) -> tuple[str, str]:
    if kind == MEANING_UNCOVERED:
        return tr("subtitles.sync.meaning.short.uncovered"), "faint"
    if kind == MEANING_FAILED:
        return tr("subtitles.sync.meaning.short.failed"), "danger"
    if anchors is None:
        return "", ""
    if not anchors.trusted:
        return tr("subtitles.sync.meaning.short.untrusted"), "faint"
    parts = [tr("subtitles.sync.meaning.short.matched", matched=anchors.matched, lines=anchors.lines)]
    if anchors.rates is not None and report.stretch != 1.0:
        parts.append(tr("subtitles.sync.meaning.short.rate"))
    if report.parts:
        parts.append(tr_plural("subtitles.sync.meaning.short.cuts", len(report.parts) - 1))
    elif report.unused:
        parts.append(tr_plural("subtitles.sync.meaning.short.not_acted", len(report.unused) - 1))
    return f" {tr('status.separator')} ".join(parts), "ink"


def speech_unchecked(plan: SubtitlePlan) -> str:
    """Why the plan's syncs are not checked against the speech where its map is read from a track with no centre
    channel; empty otherwise."""
    reference = plan.reference
    if reference is None or reference.starts is None or checks_speech(reference):
        return ""
    return tr("subtitles.sync.found.no_centre")


# The program whose bundle checks the syncs on any track.
VOICE_PROGRAM = "silero"
# The program whose bundle hears the words a re-split starts lines on.
SPEECH_PROGRAM = "speech"


def with_get(text: str, spec_id: str) -> str:
    """`text` as styled text ending in a "Get it" link to the program `spec_id`, which the views open Settings >
    Programs on."""
    return f'{html.escape(text)} <a href="{spec_id}">{html.escape(tr("home.get"))}</a>'


def kept_sync(plan: SubtitlePlan, finished: FinishedSubtitle, store: ResultStore | None = None) -> SyncReport | None:
    """What the sync of the finished subtitle found when it last ran, from the results the data folder keeps; None
    before it has run. A file changed since shows the old report until the step runs again."""
    return (store or ResultStore(results_dir())).sync_report(plan, finished)


def kept_meaning(
    plan: SubtitlePlan, finished: FinishedSubtitle, store: ResultStore | None = None, short: bool = False
) -> tuple[str, str]:
    """What pairing by meaning gave the finished subtitle's last sync, in words (`short` for a narrow column), with
    its tone; empty where nothing."""
    store = store or ResultStore(results_dir())
    return meaning_found(store.sync_report(plan, finished), store.sync_anchors(plan, finished), short)


def sync_looks(plan: SubtitlePlan, store: ResultStore | None = None) -> list[int]:
    """The finished subtitles, by number, whose kept sync needs review and was not accepted."""
    store = store or ResultStore(results_dir())
    return [
        number
        for number, finished in enumerate(plan.finished)
        if (report := store.sync_report(plan, finished)) is not None and report.needs_look
    ]


def accept_sync(plan: SubtitlePlan, number: int, store: ResultStore | None = None) -> bool:
    """Take the kept sync of the plan's finished subtitle `number` as it is; False where there is none."""
    if not 0 <= number < len(plan.finished):
        return False
    return (store or ResultStore(results_dir())).accept_sync(plan, plan.finished[number])


def synced_file(plan: SubtitlePlan, number: int, store: ResultStore | None = None) -> Path | None:
    """The kept result of the sync of the plan's finished subtitle `number`; None where there is none."""
    if not 0 <= number < len(plan.finished):
        return None
    return (store or ResultStore(results_dir())).synced(plan, plan.finished[number])


def subtitle_work(file: FilePreview | None) -> SubtitlePlan | None:
    stage = file.plan_for("subtitles") if file is not None else None
    return stage.plan if stage is not None and isinstance(stage.plan, SubtitlePlan) else None


def kept_starts(plan: SubtitlePlan, store: ResultStore | None = None) -> StartsReport | None:
    """What the move of the reference's starts did when it last ran; None before, or where they are not moved."""
    return (store or ResultStore(results_dir())).starts_report(plan)


def kept_translation(
    plan: SubtitlePlan, finished: FinishedSubtitle, store: ResultStore | None = None
) -> TranslateReport | None:
    """What the translation of the finished subtitle did when it last ran, or has done so far while it runs; None
    before it has run."""
    return (store or ResultStore(results_dir())).translate_report(plan, finished)


def translation_found(report: TranslateReport) -> str:
    """What a translation did, in words: the model, and the windows that kept the reference's text, which make it need
    review. Empty while it runs."""
    if not report.finished:
        return ""
    found = tr("subtitles.translate.found.done", model=model_name(report.model))
    return f"{found} {tr('status.separator')} {review_text}" if (review_text := fell_back_text(report)) else found


def fell_back_text(report: TranslateReport) -> str:
    """ "needs review: windows 3, 9 of 14 kept the reference's text"; empty where no window fell back."""
    if not report.fell_back:
        return ""
    windows = tr("common.list_separator").join(str(number) for number in report.fell_back)
    fell_back = tr_plural("subtitles.translate.found.fell_back", len(report.fell_back), windows=windows)
    return tr("subtitles.translate.found.review", fell_back=fell_back, total=report.windows)


def kept_again(
    plan: SubtitlePlan, finished: FinishedSubtitle, store: ResultStore | None = None
) -> TranslateReport | None:
    """What the last round of lines sent back to be translated again did, or has done so far while it runs."""
    return (store or ResultStore(results_dir())).again_report(plan, finished)


def kept_resplit(
    plan: SubtitlePlan, finished: FinishedSubtitle, store: ResultStore | None = None
) -> ResplitReport | None:
    """What the re-split with AI of the finished subtitle did when it last ran, or has done so far while it runs; None
    before it has run, or for one re-split by timing."""
    return (store or ResultStore(results_dir())).resplit_report(plan, finished)


def words_missing(plan: SubtitlePlan, resplit: Step) -> bool:
    """Whether the re-split `resplit` of the plan goes without the heard words for want of the speech-to-text model:
    its place uses them and the text reference's starts move, but the words are not heard."""
    reference = plan.reference
    return (
        reads_words(resplit)
        and reference is not None
        and reference.starts is not None
        and (reference.track is not None or reference.paired is not None)
        and not reference.words
    )


def heard_note(plan: SubtitlePlan, finished: FinishedSubtitle, store: ResultStore | None = None) -> tuple[str, str]:
    """What the heard words did for the finished subtitle's re-split when it last ran, with its tone: the lines started
    on them (faint), or why they could not be heard (danger); empty before it ran, or where it read no words."""
    found = (store or ResultStore(results_dir())).heard_report(plan, finished)
    if found is None:
        return "", ""
    moved, failed = found
    if failed:
        return tr("subtitles.resplit.found.words_failed", reason=failed), "danger"
    if moved:
        return tr_plural("subtitles.resplit.found.heard", moved), "faint"
    return "", ""


def kept_quality(
    plan: SubtitlePlan, finished: FinishedSubtitle, store: ResultStore | None = None
) -> QualityReport | None:
    """The checks of the finished subtitle's result, once it ran; None before."""
    return (store or ResultStore(results_dir())).quality_report(plan, finished)


def quality_found(report: QualityReport) -> str:
    """ "3 cues too fast to read · 1 overlap"; empty where every cue passed."""
    found = (
        ("subtitles.quality.too_fast", report.too_fast),
        ("subtitles.quality.too_short", report.too_short),
        ("subtitles.quality.overlaps", report.overlaps),
    )
    return f" {tr('status.separator')} ".join(tr_plural(key, len(cues)) for key, cues in found if cues)


def flagged(report: QualityReport | None, settings: AppSettings) -> bool:
    """Whether the checks found a kind of problem the Settings switches count as needing a look."""
    return report is not None and bool(
        (settings.flag_too_fast and report.too_fast)
        or (settings.flag_too_short and report.too_short)
        or (settings.flag_overlaps and report.overlaps)
    )


def ai_flagged(translated: TranslateReport | None, split: ResplitReport | None, settings: AppSettings) -> bool:
    """Whether a window of the translation or the re-split with AI fell back, while that counts as needing a look."""
    return settings.flag_ai_fell_back and (
        (translated is not None and translated.needs_review)
        or (split is not None and split.finished and bool(split.by_timing))
    )


def quality_looks(plan: SubtitlePlan, store: ResultStore | None = None) -> bool:
    """Whether a finished subtitle of the plan needs a look by its quality report: a finding, or an AI window that fell
    back, of a kind the Settings switches count."""
    store = store or ResultStore(results_dir())
    settings = load_settings().value
    return any(
        flagged(store.quality_report(plan, finished), settings)
        or ai_flagged(store.translate_report(plan, finished), store.resplit_report(plan, finished), settings)
        for finished in plan.finished
    )


def resplit_step(finished: FinishedSubtitle) -> Step | None:
    return next((step for step in finished.steps if step.kind is StepKind.RESPLIT), None)


def resplit_found(step: Step, report: ResplitReport | None) -> str:
    """Which way the re-split went: by timing; or with the model, and the windows that went by timing, once it ran."""
    if step.way is not Lines.WITH_AI:
        return tr("subtitles.resplit.found.timing")
    found = tr("subtitles.resplit.found.ai", model=model_name(step.model))
    if report is None or not report.finished or not report.by_timing:
        return found
    if len(report.by_timing) == report.windows:
        went = tr("subtitles.resplit.found.all_timing", total=report.windows)
    else:
        windows = tr("common.list_separator").join(str(number) for number in report.by_timing)
        went = tr_plural(
            "subtitles.resplit.found.by_timing", len(report.by_timing), windows=windows, total=report.windows
        )
    return f"{found} {tr('status.separator')} {went}"


def translate_model(finished: FinishedSubtitle) -> str:
    """The model the finished subtitle is translated with; empty for one that is not translated."""
    return next((step.model for step in finished.steps if step.kind is StepKind.TRANSLATE), "")


def set_label(name: str) -> str:
    """The name a rule set is shown by: cleanit's own sets have a name of their own, a set of the user's is its name."""
    key = f"cleanup.set.{name}"
    shown = tr(key)
    return shown if shown != key else name


def cleanup_text(finished: FinishedSubtitle) -> str:
    """Which sets clean the finished subtitle, and for a translation the reference before it, saying so where none
    does; empty for a subtitle that is neither translated nor cleaned."""
    language = finished.language.name if finished.language is not None else tr("tracks.no_language")
    translate = next((step for step in finished.steps if step.kind is StepKind.TRANSLATE), None)
    clean = next((step for step in finished.steps if step.kind is StepKind.CLEAN), None)
    parts = []
    if translate is not None:
        sets = tr("common.list_separator").join(set_label(name) for name in translate.sets)
        parts.append(
            tr("preview.subtitle.clean_reference", sets=sets) if sets else tr("preview.subtitle.raw_reference")
        )
    if clean is not None:
        sets = tr("common.list_separator").join(set_label(name) for name in clean.sets)
        parts.append(tr("preview.subtitle.clean", language=language, sets=sets))
    elif translate is not None:
        parts.append(tr("preview.subtitle.not_cleaned", language=language))
    return f" {tr('status.separator')} ".join(parts)


def written_earlier(finished: FinishedSubtitle) -> str:
    """What an earlier run made of a finished subtitle: the file beside the video, or the named track in it."""
    if finished.target is not None:
        return tr("subtitles.written_earlier", file=finished.target.name)
    return tr("subtitles.written_earlier_track", name=finished.name)


def left_as_it_was(plan: SubtitlePlan, finished: FinishedSubtitle, store: ResultStore | None = None) -> bool:
    """Whether a new file beside the video was not written for the finished subtitle, since its kept result reads as the
    paired file it was made of (already in sync, nothing to clean). Known once the steps have run."""
    if finished.target is None or finished.replaces or finished.paired is None:
        return False
    result = (store or ResultStore(results_dir())).edited(plan, finished, finished.edits)
    return reads_as_original(result, finished.paired.path, finished.language)


def held_before(plan: SubtitlePlan, finished: FinishedSubtitle, store: ResultStore | None = None) -> Path | None:
    """The file beside the video that already holds a numbered new file's kept result, so nothing is written for it.
    Known once the steps have run."""
    if finished.target is None or finished.replaces:
        return None
    result = (store or ResultStore(results_dir())).edited(plan, finished, finished.edits)
    try:
        return written_before(result, finished.target, plan.video, finished.language) if result.is_file() else None
    except Exception:  # a result or folder that cannot be read holds nothing to compare
        return None


def taken_note(plan: SubtitlePlan, finished: FinishedSubtitle) -> str:
    """Why a new file is written under a number: the name it would have had is taken by an earlier run's file. Empty for
    one that takes the place of the app's own file, numbered or not."""
    if finished.target is None or finished.replaces or finished.overwrites:
        return ""
    if (numbered := numbered_of(finished.target, plan.video)) is None:
        return ""
    return tr("subtitles.list.numbered", taken=numbered[0].name, file=finished.target.name)


def missing_phases(finished: FinishedSubtitle) -> list[str]:
    """The phases of the work a left-out subtitle misses, its own steps first: "sync" says more than the reading of
    the reference it also needs. A reading that is not one of its steps is the reference's."""
    own = {step.kind for step in finished.steps}
    phases = [kind.value for kind in finished.missing if kind in own]
    phases += ["reference" if kind is StepKind.READ else kind.value for kind in finished.missing if kind not in own]
    # A model of no name is none chosen in Settings.
    return ["no_model" if phase == "model" and not ai_model(finished) else phase for phase in phases]


def ai_model(finished: FinishedSubtitle) -> str:
    """The model the finished subtitle's AI work asks for; empty for one with no AI work, or none chosen."""
    return next((step.model for step in finished.steps if step.uses_ai), "")


def backend_name() -> str:
    """The backend in use; while none answers and none is picked in Settings, every one, so a message about a stopped
    server does not name only the first."""
    status = AI.status()
    if status is None or status.running:
        return tr(f"dependency.{AI.backend.name}")
    *rest, last = [tr(f"dependency.{name}") for name in AI.to_start()]
    return tr("common.list_or", list=tr("common.list_separator").join(rest), last=last) if rest else last


def model_name(model: str) -> str:
    """A model as the window names it: a llama.cpp server names its model by the file's path, shown by its name, or by
    the app model's own name where the file is one the app brought. What the plans are keyed by stays the path."""
    if not model.lower().endswith(".gguf"):
        return model
    if (known := app_model(Path(model))) is not None:
        return model_title(known)
    return PureWindowsPath(model).name


def left_out(files: Sequence[FilePreview]) -> dict[tuple[str, str], int]:
    """How many finished subtitles the files' plans leave out for work this version cannot do, by the main phase each
    misses and, for a model that is not installed, by the model."""
    return dict(
        Counter(
            _left_out_by(finished)
            for file in files
            if (stage := file.plan_for("subtitles")) is not None and isinstance(stage.plan, SubtitlePlan)
            for finished in stage.plan.left_out
        )
    )


def _left_out_by(finished: FinishedSubtitle) -> tuple[str, str]:
    phase = missing_phases(finished)[0]
    return phase, ai_model(finished) if phase == "model" else ""


def unavailable_text(phase: str, count: int, model: str = "") -> str:
    """ "Sync is not available in this version yet, so 9 subtitles are left out." A phase that needs a program, the AI
    server or a model says which."""
    if phase in NEEDS:
        return tr_plural(f"preview.subtitles.needs.{phase}", count, backend=backend_name(), model=model_name(model))
    return tr_plural("preview.subtitles.unavailable", count, step=tr(f"jobs.phase.{phase}"))


def _shown_groups(given: PreviewInput, full_parts: dict[Path, dict[str, int]]) -> list[ChangeGroup]:
    """The groups Preview shows a card for: Subtitles only where it plans work, is unticked, is set otherwise in a
    place inside or is blocked, since a batch without subtitle settings has it under "Stays as it is" instead."""
    work = any(_group_count(full_parts[i.file.path], ChangeGroup.SUBTITLES) for i in given.items)
    held = given.held_inside.get(ChangeGroup.SUBTITLES, 0)
    blocked = bool(_blocked(given.blocks, given.mux, ChangeGroup.SUBTITLES))
    keep = work or held or blocked or ChangeGroup.SUBTITLES in given.groups_out or bool(left_out(given.full))
    return [group for group in ChangeGroup if keep or group is not ChangeGroup.SUBTITLES]


def _with_seasons(items: Sequence[MediaItem], rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Each row with `season`: the season's divider above the first row of each run of its episodes, empty elsewhere
    and where the batch holds one season or none."""
    seasons = {str(i.file.path): i.identity.season for i in items if isinstance(i.identity, Episode)}
    many = len({(i.identity.show, i.identity.season) for i in items if isinstance(i.identity, Episode)}) > 1
    last: int | None = None
    marked = []
    for row in rows:
        season = seasons.get(str(row["path"]))
        divider = many and season is not None and season != last
        marked.append({**row, "season": tr("library.season", number=season) if divider else ""})
        last = season
    return marked


def _apply_text(given: PreviewInput, full_parts: dict[Path, dict[str, int]], changes: int, files: int) -> str:
    """ "Apply 2 of 3 kinds to 33 files": the kinds that plan a change anywhere, and those of them still ticked."""
    planned = [
        group
        for group in ChangeGroup
        if any(_group_count(full_parts[i.file.path], group) for i in given.items if i.file.path not in given.excluded)
    ]
    ticked = sum(group not in given.groups_out for group in planned)
    return tr_plural("preview.apply", len(planned), ticked=ticked, files=tr_plural("top.files", files))


def _changes_in(changes: int, files: int) -> str:
    return tr("top.changes_in", changes=tr_plural("top.changes", changes), files=tr_plural("top.files", files))


def _shown(which: str, state: str) -> bool:
    return which in ("all", state)


def _group(
    given: PreviewInput,
    group: ChangeGroup,
    included: Sequence[MediaItem],
    writing: Sequence[MediaItem],
    run_parts: dict[Path, dict[str, int]],
    full_parts: dict[Path, dict[str, int]],
) -> dict[str, object]:
    """A kind's card: ticked, its lines count the run plan; unticked they count what it would do, struck. Its box
    says how many files it changes."""
    out = group in given.groups_out
    source, files = (full_parts, included) if out else (run_parts, writing)
    lines = [
        {"label": tr(f"preview.line.{key}"), "count": count}
        for key in LINES[group]
        if (count := sum(source[i.file.path][key] for i in files))
    ]
    changed = sum(_group_count(source[i.file.path], group) > 0 for i in files)
    title = tr(f"preview.group.{group.value}")
    problems = _problems(given, group)
    if out:
        note = tr(f"preview.left_out.{group.value}")
    elif not lines and not problems:
        note = tr(f"preview.nothing.{group.value}")
    else:
        note = ""
    card: dict[str, object] = {
        "key": group.value,
        "icon": GROUP_ICONS[group],
        "title": title,
        "label": tr("preview.group_files", title=title, files=tr_plural("top.files", changed)) if changed else title,
        "in_run": not out,
        # Marked as the views mark where a value comes from: places inside set this box otherwise.
        "mark": {"from": "", "over": tr_plural("preview.held_inside", held)}
        if (held := given.held_inside.get(group, 0))
        else {},
        "lines": lines,
        "note": note,
        "problems": problems,
        "program": given.mkvtoolnix_missing,
        # Some subtitles are left out because no AI server answers: the view offers the llama.cpp server's Start.
        "server": group is ChangeGroup.SUBTITLES and any(phase == "ai" for phase, _model in left_out(given.full)),
    }
    if group is ChangeGroup.TRACKS:
        card["original"] = given.mux.original.value
        card["original_text"] = _original(given.mux, given.mux.original.value)
        card["originals"] = [{"key": o, "label": _original(given.mux, o)} for o in ("recycle", "keep")]
    return card


def _original(mux: MuxOptions, original: str) -> str:
    return tr(f"preview.original.{original}", folder=mux.keep_folder)


def _problems(given: PreviewInput, group: ChangeGroup) -> list[str]:
    """Why a group plans nothing or less than asked, worded, with a missing program first. What blocks a stage only
    in files whose own options differ from the open place's follows, naming those files."""
    found = [tr(f"preview.program.{group.value}")] if given.mkvtoolnix_missing else []
    if group is ChangeGroup.SUBTITLES:
        found += [unavailable_text(phase, count, model) for (phase, model), count in left_out(given.full).items()]
    shown = _blocked(given.blocks, given.mux, group)
    found += shown
    by_options: dict[int, tuple[Profile, list[MediaItem]]] = {}
    for item in given.items:
        if (profile := given.profiles.get(item.file.path)) is not None:
            by_options.setdefault(id(profile), (profile, []))[1].append(item)
    for profile, items in by_options.values():
        lines = [
            line for line in _blocked(blocked_stages(profile), profile.for_stage("mux"), group) if line not in shown
        ]
        one = item_title(items[0]) or items[0].file.path.stem
        files = one if len(items) == 1 else tr_plural("preview.files", len(items))
        found += [tr("preview.blocked.in_files", files=files, problem=line) for line in lines]
    return found


def _blocked(blocks: Mapping[str, StageBlock], mux: MuxOptions, group: ChangeGroup) -> list[str]:
    found: list[str] = []
    if group is ChangeGroup.TRACKS:
        if block := blocks.get("tracks"):
            numbers = sorted({p.rule_index + 1 for p in block.rules})
            found.append(tr("preview.blocked.rules", rules=tr("common.list_separator").join(map(str, numbers))))
        if block := blocks.get("mux"):
            found += [tr(f"preview.blocked.{name.value}", folder=mux.keep_folder) for name in block.names]
    elif group is ChangeGroup.NAMES:
        found += blocked_lines(blocks.get("metadata"))
    elif (block := blocks.get("subtitles")) is not None:
        found += [
            tr(f"preview.blocked.{name}")
            for name in ("new_file_text", "ai_file_text", "ai_track_name")
            if getattr(block, name)
        ]
    return found


# File cards


def _row(
    given: PreviewInput,
    item: MediaItem,
    run_view: BatchView,
    full_view: BatchView,
    found: dict[str, int],
    groups: Sequence[ChangeGroup],
) -> dict[str, object]:
    path = item.file.path
    run_file, full_file = run_view.file(item), full_view.file(item)
    warning = (
        run_view.failure(item)
        or (run_view.warning(item) if run_file is not None else "")
        or (tr("library.tip.unsure") if path in given.unsure else "")
    )
    if path in given.excluded:
        state = "excluded"
    elif path in given.waiting:
        state = "waiting"
    elif path in given.files_out:
        state = "out"
    elif warning or (run_file is not None and (run_file.outcome in _LOOK or bool(sync_looks_of(run_file)))):
        state = "look"
    else:
        state = "in"
    # A waiting file's changes are its job's: Preview counts none of them.
    count = 0 if state == "waiting" else sum(found.values())
    every = parts(full_file)
    if state == "waiting":
        summary = tr("preview.file.waiting")
    elif count:
        summary = _summary(found)
    elif state != "excluded" and (planned := sum(every.values())):
        summary = tr_plural("top.skipped", planned)
    else:
        summary = tr("preview.file.nothing" if run_view.was_read(item) else "tracks.not_read")
    return {
        "path": str(path),
        "number": item_number(item),
        "title": item_title(item),
        "state": state,
        "count": count,
        "summary": summary,
        "warning": warning,
        # One mark per group: amber where the group changes this file in the run, faint where it would but is out.
        "marks": [
            {
                "key": group.value,
                "on": _group_count(found, group) > 0 and state not in OUT_STATES,
                "out": _group_count(every, group) > 0 and (group in given.groups_out or state in OUT_STATES),
            }
            for group in groups
        ],
        "detail": _detail(given, item, run_file, full_file),
    }


def _summary(found: dict[str, int]) -> str:
    """ "3 changes · new file, 2 flags"."""
    what = [
        tr(f"preview.part.{key}") if key in _SINGLE else tr_plural(f"preview.part.{key}", n)
        for key, n in found.items()
        if n
    ]
    total = tr_plural("preview.file.changes", sum(found.values()))
    return f"{total} {tr('status.separator')} {tr('common.list_separator').join(what)}"


def _pills(tracks: Sequence[Seen], kind: TrackKind, *, before: bool) -> list[dict[str, object]]:
    if before:
        return [
            {"code": code(s.track.language), "state": "kept", "added": False, **_flags(s, s.track.flags)}
            for s in tracks
            if s.track.kind is kind and s.external is None
        ]
    return [
        {"code": code(s.track.language), "state": s.state, "added": s.external is not None, **_flags(s, s.flags)}
        for s in tracks
        if s.track.kind is kind
    ]


def _flags(s: Seen, flags: TrackFlags) -> dict[str, bool]:
    kept = s.state != "dropped"
    return {"default": kept and flags.default, "forced": kept and flags.forced}


def _defaults(tracks: Sequence[Seen], *, before: bool) -> str:
    """ "English audio · no subtitles": the default track of each kind."""
    found = []
    # Video stays out: "no video" would read as a file without one, and the video line's pill shows its D already.
    for kind in (TrackKind.AUDIO, TrackKind.SUBTITLE):
        default = next(
            (
                s.track
                for s in tracks
                if s.track.kind is kind
                and (
                    s.external is None and s.track.flags.default if before else s.state != "dropped" and s.flags.default
                )
            ),
            None,
        )
        language = default.language.ietf if default is not None and default.language else NO_LANGUAGE
        found.append(language_kind(language, kind) if default is not None else tr(f"inspector.none_kind.{kind.value}"))
    return f" {tr('status.separator')} ".join(found)


def _detail(
    given: PreviewInput, item: MediaItem, run_file: FilePreview | None, full_file: FilePreview | None
) -> list[dict[str, object]]:
    """The expanded card: tracks before and after, the defaults, the file, the title and the track names. A row of a
    left-out group shows what the group would do, marked left out."""
    tracks_out = ChangeGroup.TRACKS in given.groups_out
    names_out = ChangeGroup.NAMES in given.groups_out
    after = seen(item, full_file if tracks_out else run_file)
    now = seen(item, None)
    rows: list[dict[str, object]] = []
    for kind in KINDS:
        before_pills = _pills(now, kind, before=True)
        after_pills = _pills(after, kind, before=False)
        if before_pills or after_pills:
            rows.append(_line(f"kind_{kind.value}", before_pills, after_pills, tracks_out, pills=True))
    before_defaults, after_defaults = _defaults(now, before=True), _defaults(after, before=False)
    if before_defaults != after_defaults:
        rows.append(_line("defaults", before_defaults, after_defaults, tracks_out))
    rows.append(
        _line(
            "file",
            item.file.path.name,
            _file_after(given, full_file if tracks_out else run_file),
            tracks_out,
            mono=True,
        )
    )
    named = full_file if names_out else run_file
    if title := new_title(named):
        rows.append(_line("title", item.file.title or tr("inspector.title_empty"), title, names_out, mono=True))
    renamed = new_names(named)
    if renamed:
        tracks = {t.id: t for t in item.file.tracks}
        before_names = [tracks[i].name for i in renamed if i in tracks]
        rows.append(_line("names", _joined(before_names), _joined(list(renamed.values())), names_out))
    rows += _edits(item, full_file if tracks_out else run_file, named, renamed, tracks_out, names_out)
    subtitles_out = ChangeGroup.SUBTITLES in given.groups_out
    rows += _subtitle_lines(full_file if subtitles_out else run_file, subtitles_out)
    return rows


def sync_looks_of(file: FilePreview | None) -> list[int]:
    """The finished subtitles of a file's plan, by number, whose kept sync needs a look."""
    work = subtitle_work(file)
    return sync_looks(work) if work is not None else []


def _subtitle_lines(file: FilePreview | None, out: bool) -> list[dict[str, object]]:
    """One sentence per finished subtitle: where it goes, naming the file it is written to beside the video. A sync
    that needs a look offers Accept and Open."""
    work = subtitle_work(file)
    rows = []
    for number, finished in enumerate(work.finished if work is not None else ()):
        language = finished.language.name if finished.language is not None else tr("tracks.no_language")
        if finished.source is Source.REFERENCE and finished.target is None:
            sentence = tr("preview.subtitle.kept_into_video", language=language)
        elif finished.source is Source.REFERENCE and finished.target is not None:
            sentence = tr("preview.subtitle.kept_beside", language=language, file=finished.target.name)
        elif finished.target is None and finished.existing:
            sentence = tr("preview.subtitle.into_video_next", language=language, name=finished.name)
        elif finished.target is None:
            sentence = tr("preview.subtitle.into_video", language=language)
        elif work is not None and left_as_it_was(work, finished):
            sentence = tr("preview.subtitle.unchanged", language=language)
        elif work is not None and (held := held_before(work, finished)) is not None:
            sentence = tr("preview.subtitle.held_before", language=language, file=held.name)
        elif work is not None and (note := taken_note(work, finished)):
            sentence = tr("preview.subtitle.numbered", language=language, note=note)
        else:
            key = "preview.subtitle.replaces" if finished.replaces else "preview.subtitle.beside"
            key = "preview.subtitle.beside_next" if finished.existing else key
            sentence = tr(key, language=language, file=finished.target.name)
        label = tr("preview.detail.subtitle_files") if number == 0 else ""
        rows.append({**_line("file", "", "", out), "label": label, "text": sentence})
    for number, finished in enumerate(work.finished if work is not None else ()):
        if work is not None and (model := translate_model(finished)):
            language = finished.language.name if finished.language is not None else tr("tracks.no_language")
            sentence = tr("preview.subtitle.translate", language=language, model=model_name(model))
            if (translated := kept_translation(work, finished)) is not None and (found := fell_back_text(translated)):
                sentence += f" {tr('status.separator')} {found}"
            rows.append({**_line("file", "", "", out), "label": tr("preview.detail.translate"), "text": sentence})
        if work is not None and (cleaning := cleanup_text(finished)):
            rows.append({**_line("file", "", "", out), "label": tr("preview.detail.cleanup"), "text": cleaning})
        sync = next((step for step in finished.steps if step.kind is StepKind.SYNC), None)
        if work is not None and sync is not None:
            language = finished.language.name if finished.language is not None else tr("tracks.no_language")
            sentence = tr("preview.subtitle.sync", language=language, engine=tr(f"subtitles.sync.{sync.engine.value}"))
            if (report := kept_sync(work, finished)) is not None:
                sentence += f" {tr('status.separator')} {sync_found(report)}"
            if unchecked := speech_unchecked(work):
                sentence += f" {tr('status.separator')} {unchecked}"
            look = report is not None and report.needs_look
            line = {**_line("file", "", "", out), "label": tr("preview.detail.sync"), "text": sentence}
            line["meaning"], line["meaningTone"] = kept_meaning(work, finished)
            line["doubt"] = doubt_note(report)
            if unchecked:
                line["rich"] = with_get(sentence, VOICE_PROGRAM)
            rows.append({**line, "accept": number if look else -1})
        if work is not None and (resplit := resplit_step(finished)) is not None:
            language = finished.language.name if finished.language is not None else tr("tracks.no_language")
            found = resplit_found(resplit, kept_resplit(work, finished))
            if missing := words_missing(work, resplit):
                found += f" {tr('status.separator')} {tr('subtitles.resplit.found.no_words')}"
            sentence = tr("preview.subtitle.resplit", language=language, found=found)
            line = {**_line("file", "", "", out), "label": tr("preview.detail.resplit"), "text": sentence}
            if missing:
                line["rich"] = with_get(sentence, SPEECH_PROGRAM)
            else:
                line["meaning"], line["meaningTone"] = heard_note(work, finished)
            rows.append(line)
        if work is not None and (quality := kept_quality(work, finished)) is not None and quality.problems:
            language = finished.language.name if finished.language is not None else tr("tracks.no_language")
            key = (
                "preview.subtitle.quality"
                if flagged(quality, load_settings().value)
                else "preview.subtitle.quality_info"
            )
            sentence = tr(key, language=language, found=quality_found(quality))
            rows.append({**_line("file", "", "", out), "label": tr("preview.detail.quality"), "text": sentence})
    for finished in work.written_earlier if work is not None else ():
        label = tr("preview.detail.subtitle_files") if not rows else ""
        sentence = written_earlier(finished)
        rows.append({**_line("file", "", "", out), "label": label, "text": sentence, "muted": True})
    if work is not None and work.reference is not None:
        text = tr("preview.subtitle.reference", reference=works_against(work))
        if work.reference.fallback:
            text += " " + tr("subtitles.reference.fallback_short")
        rows.append({**_line("file", "", "", out), "label": tr("preview.detail.reference"), "text": text})
    return rows


def _edits(
    item: MediaItem,
    tracks_file: FilePreview | None,
    named: FilePreview | None,
    renamed: dict[int, str],
    tracks_out: bool,
    names_out: bool,
) -> list[dict[str, object]]:
    """One sentence per flag or language a plan changes, by track: the flags the track rules move, then what
    Metadata writes (the flags a name implies, languages). The pills show a track by its language and its default and
    forced marks only, so these say what the rows cannot."""
    stage = tracks_file.plan_for("tracks") if tracks_file is not None else None
    plan = stage.plan if stage is not None and isinstance(stage.plan, TrackPlan) else None
    found: list[tuple[str, str, bool]] = []  # kind, sentence, left out
    for kept in plan.kept if plan is not None else ():
        for change in kept.flag_changes:
            found.append(("flag", _flag_sentence(change.flag.value, change.value, kept.track, ""), tracks_out))
    stage = named.plan_for("metadata") if named is not None else None
    if stage is not None and isinstance(stage.plan, MetadataPlan):
        own = named.plan_for("tracks") if named is not None else None
        ruled = ruled_flags(own.plan if own is not None and isinstance(own.plan, TrackPlan) else None)
        tracks = {t.id: t for t in item.file.tracks}
        for change in stage.plan.changes:
            track = tracks.get(change.track_id) if change.track_id is not None else None
            if track is None:
                continue
            name = renamed.get(track.id, "")
            if change.prop in FLAG_FIELDS and (change.prop, track.id) not in ruled:
                sentence = _flag_sentence(FLAG_FIELDS[change.prop], bool(change.new), track, name)
                found.append(("flag", sentence, names_out))
            elif change.prop is Property.LANGUAGE:
                language = Language.parse(str(change.new)) if change.new else None
                sentence = tr(
                    "preview.edit.language",
                    language=language.name if language is not None else tr("tracks.no_language"),
                    track=_track_label(track, name),
                )
                found.append(("language", sentence, names_out))
    shown: set[str] = set()
    rows = []
    for kind, sentence, out in found:
        label = "" if kind in shown else tr(f"preview.detail.{kind}")
        shown.add(kind)
        rows.append({**_line("file", "", "", out), "label": label, "text": sentence})
    return rows


def _flag_sentence(flag: str, on: bool, track: Track, name: str) -> str:
    return tr(
        "preview.edit.flag_on" if on else "preview.edit.flag_off",
        flag=tr(f"preview.flag.{flag}"),
        track=_track_label(track, name),
    )


def _track_label(track: Track, name: str) -> str:
    """The name the track has, else the one it gets; without either, "English audio"."""
    language = track.language.ietf if track.language else NO_LANGUAGE
    return track.name or name or language_kind(language, track.kind)


def _joined(names: list[str]) -> str:
    return tr("common.list_separator").join(name or tr("preview.unnamed") for name in names)


def _line(
    key: str, before: object, after: object, out: bool, *, pills: bool = False, mono: bool = False
) -> dict[str, object]:
    return {
        "label": tr(f"preview.detail.{key}"),
        "before": before,
        "after": after,
        "out": out,
        "pills": pills,
        "mono": mono,
        "text": "",  # a sentence in place of before and after
        "muted": False,  # a sentence about what an earlier run did, drawn faint
        "accept": -1,  # a sync line that needs a look: the number of its finished subtitle, for Accept and Open
    }


def _file_after(given: PreviewInput, file: FilePreview | None) -> str:
    stage = file.plan_for("tracks") if file is not None else None
    plan = stage.plan if stage is not None else None
    if file is not None and file.outcome is FileOutcome.NEEDS_REMUX:
        return tr("inspector.new_file.cannot")
    # A new file for its tracks or for the subtitles that go into it.
    if file is not None and (
        (isinstance(plan, TrackPlan) and plan.needs_remux) or any(p.needs_remux for p in file.writes)
    ):
        profile = given.profiles.get(file.item.file.path)
        mux = profile.for_stage("mux") if profile is not None else given.mux
        return tr(f"preview.file_after.{mux.original.value}", folder=mux.keep_folder)
    # Subtitles written beside the video leave the video itself as it is.
    if file is not None and any(p.stage != "subtitles" for p in file.writes):
        return tr("preview.file_after.in_place")
    return tr("preview.file_after.stays")
