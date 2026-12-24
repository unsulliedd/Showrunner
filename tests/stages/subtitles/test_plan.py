from __future__ import annotations

from dataclasses import replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from showrunner.core.language import Language
from showrunner.core.media import MediaItem, Movie, SubtitleFile
from showrunner.core.track import SubtitleProperties, Track, TrackFlags, TrackKind
from showrunner.stages.subtitles import (
    AiModels,
    Approval,
    Cannot,
    FinishedSubtitle,
    Lines,
    Output,
    Reference,
    ReferenceKind,
    RuleSetUse,
    Source,
    Step,
    StepKind,
    SubtitlePlan,
    SubtitlesOptions,
    SyncEngine,
    TimingFix,
    Translate,
    Wanted,
    choose_reference,
)
from showrunner.stages.subtitles import plan_subtitles as _plan
from showrunner.stages.subtitles.edits import Anchor
from showrunner.stages.subtitles.plan import glossary
from showrunner.stages.subtitles.shifts import Shift
from showrunner.stages.tracks import (
    FlagTest,
    KindTest,
    PairedFile,
    SourceTest,
    TrackMatch,
    TrackRule,
    TracksOptions,
    Verdict,
)
from showrunner.tools.cleanit import LYRICS_SET, SDH_SET, RuleDef, RuleSet

TURKISH = SubtitleFile(Path("Show Name - S01E01.tr.srt"), Language("tur"))
CLEAN = {"Hearing impaired": RuleSetUse.USED, "Lyrics": RuleSetUse.USED}


def _set(name: str, *languages: str) -> RuleSet:
    return RuleSet(name, (RuleDef(name=f"{name} rule", patterns=("x",), languages=languages),))


SETS = {name: _set(name) for name in ("Hearing impaired", "Lyrics", "Ads")}


def plan_subtitles(*args: Any, **kwargs: Any) -> SubtitlePlan:
    """The plan with the three sets above existing, which work on every language."""
    return _plan(*args, **{"rule_sets": SETS} | kwargs)


def cleaning(*names: str, sets: dict[str, RuleSet] = SETS) -> Step:
    """The step that cleans with the sets, made from the sets as the plan reads them."""
    return Step(StepKind.CLEAN, names, "+".join(f"{n}:{sets[n].fingerprint}" for n in names))


# What a translate step is planned with where Settings keeps the window defaults.
WINDOWING = (("context", "5"), ("window", "40"))

ADD_TURKISH = TracksOptions(add_paired=[PairedFile.of(TURKISH)])


def pgs(track_id: int, language: str = "eng") -> Track:
    return Track(
        track_id,
        TrackKind.SUBTITLE,
        "S_HDMV/PGS",
        Language.parse(language),
        subtitle=SubtitleProperties(text_based=False),
    )


def episode(b: SimpleNamespace, *subtitles: Track, paired: tuple[SubtitleFile, ...] = (TURKISH,)) -> MediaItem:
    return b.item(b.video(0), b.audio(1), *subtitles, subtitles=paired)


def test_options_that_ask_for_nothing_plan_nothing(b: SimpleNamespace) -> None:
    item = episode(b, b.subtitle(2))
    assert plan_subtitles(item, SubtitlesOptions(), ADD_TURKISH).finished == ()
    # A paired file the track plan adds is muxed as it is until the place asks for work on it.
    assert plan_subtitles(item, SubtitlesOptions(approval=Approval.EVERY), ADD_TURKISH).finished == ()


def test_a_paired_file_the_tracks_add_is_cleaned_synced_and_resplit(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(
        cleanup={"Lyrics": RuleSetUse.USED, "Hearing impaired": RuleSetUse.USED, "Ads": RuleSetUse.PAUSED},
        sync=SyncEngine.ALASS,
        sync_settings={"alass.split_penalty": "7", "ffsubsync.max_offset": "60", "alass.splits": ""},
        lines=Lines.WITH_AI,
        model="Sample 9B Instruct",
    )
    plan = plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH)
    (finished,) = plan.finished
    assert (finished.source, finished.paired, finished.format, finished.waits) == (Source.PAIRED, TURKISH, "srt", False)
    assert finished.steps == (
        cleaning("Hearing impaired", "Lyrics"),  # sorted, paused sets left out
        Step(StepKind.SYNC, engine=SyncEngine.ALASS, settings=(("split_penalty", "7"),)),
        Step(StepKind.RESPLIT, settings=(("window", "40"),), model="Sample 9B Instruct", way=Lines.WITH_AI),
    )
    # Sync and re-split work against the English text track.
    assert plan.reference is not None
    assert plan.reference.track == b.subtitle(2)


def test_a_paired_file_the_tracks_do_not_add_gets_no_work(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(cleanup=CLEAN, sync=SyncEngine.FFSUBSYNC)
    plan = plan_subtitles(episode(b, b.subtitle(2)), options, TracksOptions())
    assert plan.finished == ()
    assert plan.not_added == (TURKISH,)  # named, so the views can say why nothing happens
    # Nor does one the rules drop after adding it.
    drop = TrackRule(match=TrackMatch(kind=KindTest.SUBTITLE, languages=["tr"]), verdict=Verdict.DROP)
    dropped = replace(ADD_TURKISH, rules=[drop])
    assert plan_subtitles(episode(b, b.subtitle(2)), options, dropped).finished == ()
    assert plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH).not_added == ()


def test_resplit_runs_only_after_a_sync(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(cleanup=CLEAN, lines=Lines.BY_TIMING)
    (finished,) = plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH).finished
    assert [s.kind for s in finished.steps] == [StepKind.CLEAN]


def test_kept_sound_descriptions_go_into_every_step_against_the_reference(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(sync=SyncEngine.ALASS, lines=Lines.BY_TIMING)
    plan = plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH)
    # Left out, the default: no step names them, so plans made before keep their shape.
    assert all(step.settings == () for step in plan.finished[0].steps)
    keep = replace(options, reference_settings={"sounds": "keep"})
    plan = plan_subtitles(episode(b, b.subtitle(2)), keep, ADD_TURKISH)
    assert [step.settings for step in plan.finished[0].steps] == [(("sounds", "keep"),)] * 2
    assert plan.reference is not None
    assert plan.reference.starts is not None
    assert ("sounds", "keep") in plan.reference.starts.settings


def test_the_lines_settings_go_into_the_resplit_step(b: SimpleNamespace) -> None:
    lines_settings = {"timing.longest_line": "37", "timing.punctuation": "", "ai.window": "12"}
    options = SubtitlesOptions(sync=SyncEngine.ALASS, lines=Lines.BY_TIMING, lines_settings=lines_settings)
    (finished,) = plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH, ai=AiModels()).finished
    # Only the timing's set values: an empty one is the default, the AI way's is not the timing's.
    assert finished.steps[-1].settings == (("timing.longest_line", "37"),)
    with_ai = replace(options, lines=Lines.WITH_AI)
    (finished,) = plan_subtitles(episode(b, b.subtitle(2)), replace(with_ai, model="m"), ADD_TURKISH).finished
    assert finished.steps[-1].settings == (("timing.longest_line", "37"), ("window", "12"))


def test_resplit_by_timing_needs_no_model_and_no_server(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(sync=SyncEngine.ALASS, lines=Lines.BY_TIMING, model="other:3b")
    no_server = frozenset(StepKind) - {StepKind.AI}
    plan = plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH, available=no_server, ai=AiModels())
    (finished,) = plan.finished
    # No model in the step, so a model chosen in Settings or on the place does not run it again.
    assert finished.steps[-1] == Step(StepKind.RESPLIT, way=Lines.BY_TIMING)
    # With AI is left out without a server, as a translation is.
    with_ai = replace(options, lines=Lines.WITH_AI)
    (left,) = plan_subtitles(episode(b, b.subtitle(2)), with_ai, ADD_TURKISH, available=no_server).left_out
    assert left.missing == (StepKind.AI,)


def test_a_missing_wanted_language_is_translated_and_waits_when_asked(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(
        languages={"de": Wanted.WANTED, "tr": Wanted.WANTED, "fr": Wanted.NOT_HERE},
        cleanup=CLEAN,
        approval=Approval.TRANSLATIONS,
    )
    plan = plan_subtitles(episode(b, pgs(2)), options, TracksOptions())
    # Turkish lies beside the video, so only German is missing; French is not wanted here.
    (german,) = plan.finished
    assert (german.source, german.language, german.waits, german.format) == (
        Source.TRANSLATION,
        Language("deu"),
        True,
        "srt",
    )
    assert german.steps == (
        replace(
            cleaning("Hearing impaired", "Lyrics"), kind=StepKind.TRANSLATE, settings=WINDOWING, names=("Show Name",)
        ),
        cleaning("Hearing impaired", "Lyrics"),
    )
    # The only subtitle is a picture one, read by OCR.
    assert plan.reference is not None
    assert plan.reference.step == Step(StepKind.OCR)


def test_translate_never_translates_nothing_but_still_works_the_paired_file(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(
        languages={"de": Wanted.WANTED},
        translate=Translate.NEVER,
        cleanup=CLEAN,
        sync=SyncEngine.ALASS,
        lines=Lines.BY_TIMING,
    )
    plan = plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH)
    (finished,) = plan.finished
    assert finished.source is Source.PAIRED
    assert [s.kind for s in finished.steps] == [StepKind.CLEAN, StepKind.SYNC, StepKind.RESPLIT]
    # German is missing, yet nothing is translated, nor said to be impossible.
    assert plan.cannot == ()


def test_a_translation_without_a_subtitle_to_translate_from_cannot_be_made(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(languages={"de": Wanted.WANTED})
    plan = plan_subtitles(episode(b), options, TracksOptions())
    assert plan.finished == ()
    assert [(c.language, c.cannot) for c in plan.cannot] == [(Language("deu"), (Cannot.NO_REFERENCE,))]
    assert plan.reference is None
    audio = replace(options, reference=Reference(ReferenceKind.AUDIO))
    assert plan_subtitles(episode(b, b.subtitle(2)), audio, TracksOptions()).cannot[0].cannot == (Cannot.NO_REFERENCE,)


def test_an_embedded_text_track_in_a_wanted_language_is_cleaned(b: SimpleNamespace) -> None:
    ass = replace(b.subtitle(3, language="tur"), codec="S_TEXT/ASS")
    options = SubtitlesOptions(languages={"tr": Wanted.WANTED}, cleanup=CLEAN, approval=Approval.EVERY)
    plan = plan_subtitles(episode(b, b.subtitle(2), ass, paired=()), options, TracksOptions())
    (turkish,) = plan.finished
    assert (turkish.source, turkish.track, turkish.format, turkish.waits) == (Source.EMBEDDED, ass, "ass", True)
    assert [s.kind for s in turkish.steps] == [StepKind.READ, StepKind.CLEAN]
    # Cleaning reads the track itself; nothing works against a reference.
    assert plan.reference is None
    # Without a rule set nothing is asked of it.
    assert plan_subtitles(episode(b, ass, paired=()), replace(options, cleanup={}), TracksOptions()).finished == ()


def test_automatic_prefers_the_reference_language_then_text_over_pictures(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(languages={"de": Wanted.WANTED})
    spanish, english_pgs = b.subtitle(2, language="spa"), pgs(3, "eng")
    item = episode(b, spanish, english_pgs, paired=())
    assert plan_subtitles(item, options, TracksOptions()).reference.track == english_pgs
    assert plan_subtitles(item, options, TracksOptions(), prefer="fr").reference.track == spanish


def test_automatic_never_takes_a_forced_track(b: SimpleNamespace) -> None:
    signs, full = b.subtitle(2, forced=True), b.subtitle(3, language="spa")
    item = episode(b, signs, full, paired=())
    # Not even a forced one in the reference language before a full one in another.
    assert choose_reference(item, SubtitlesOptions()).track == full


def test_a_forced_flag_from_the_name_counts_where_names_imply_flags(b: SimpleNamespace) -> None:
    signs, full = b.subtitle(2, "Forced"), b.subtitle(3)
    item = episode(b, signs, full, paired=())
    assert choose_reference(item, SubtitlesOptions(), flags_from_names=True).track == full
    assert choose_reference(item, SubtitlesOptions(), flags_from_names=False).track == signs


def test_a_forced_paired_file_is_not_automatics(b: SimpleNamespace) -> None:
    signs = SubtitleFile(Path("Show Name - S01E01.en.forced.srt"), Language("eng"), forced=True)
    full = b.subtitle(2, language="spa")
    assert choose_reference(episode(b, full, paired=(signs,)), SubtitlesOptions()).track == full
    assert choose_reference(episode(b, paired=(signs,)), SubtitlesOptions()).track is None


def test_with_only_forced_subtitles_the_reference_is_the_audio(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC)
    item = episode(b, b.subtitle(2, forced=True), replace(pgs(3), flags=TrackFlags(forced=True)))
    plan = plan_subtitles(item, options, ADD_TURKISH, syncs={SyncEngine.FFSUBSYNC: False})
    assert plan.reference is None
    # As for a file with no subtitle track: the sync is against the audio, which this engine cannot do.
    assert [f.missing for f in plan.left_out] == [(StepKind.AUDIO,)]
    plan = plan_subtitles(item, options, ADD_TURKISH)
    assert plan.reference is not None
    assert plan.reference.track is None
    # The audio has no lines to re-split onto, so Split lines steps aside: the rest of the work still runs.
    fixing = replace(options, cleanup=CLEAN, timing=TimingFix.FIX, timing_values={"shortest": "1.2"})
    for lines in (Lines.BY_TIMING, Lines.WITH_AI):
        split = plan_subtitles(item, replace(fixing, lines=lines), ADD_TURKISH)
        assert split.cannot == ()
        (finished,) = split.finished
        assert [step.kind for step in finished.steps] == [StepKind.CLEAN, StepKind.SYNC, StepKind.TIMING]
    # A translation has no text to work from, so it is still refused.
    wanted = plan_subtitles(item, replace(options, languages={"de": Wanted.WANTED}), ADD_TURKISH)
    assert [(f.source, f.cannot) for f in wanted.cannot] == [(Source.TRANSLATION, (Cannot.NO_REFERENCE,))]
    # A file with no subtitle track at all is planned the same way.
    bare = plan_subtitles(episode(b), replace(fixing, lines=Lines.BY_TIMING), ADD_TURKISH)
    assert bare.cannot == ()
    (finished,) = bare.finished
    assert [step.kind for step in finished.steps] == [StepKind.CLEAN, StepKind.SYNC, StepKind.TIMING]


def test_a_forced_track_the_place_chooses_is_the_reference(b: SimpleNamespace) -> None:
    signs = b.subtitle(2, forced=True)
    chosen = Reference(ReferenceKind.TRACK, TrackMatch(kind=KindTest.SUBTITLE, forced=FlagTest.SET))
    found = choose_reference(episode(b, signs, b.subtitle(3), paired=()), SubtitlesOptions(reference=chosen))
    assert (found.track, found.fallback) == (signs, False)


def test_a_chosen_reference_group_falls_back_to_automatic_where_a_file_lacks_it(b: SimpleNamespace) -> None:
    chosen = Reference(ReferenceKind.TRACK, TrackMatch(kind=KindTest.SUBTITLE, languages=["fr"]))
    options = SubtitlesOptions(languages={"de": Wanted.WANTED}, reference=chosen)
    french = b.subtitle(4, language="fre")
    with_french = plan_subtitles(episode(b, b.subtitle(2), french, paired=()), options, TracksOptions()).reference
    assert (with_french.track, with_french.fallback) == (french, False)
    without = plan_subtitles(episode(b, b.subtitle(2), paired=()), options, TracksOptions()).reference
    assert (without.track, without.fallback) == (b.subtitle(2), True)


def test_a_subtitle_needing_work_that_cannot_run_is_left_out(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(cleanup=CLEAN, sync=SyncEngine.ALASS, languages={"de": Wanted.WANTED})
    item = episode(b, b.subtitle(2))
    can_clean = (StepKind.READ, StepKind.CLEAN)
    plan = plan_subtitles(item, options, ADD_TURKISH, available=can_clean)
    assert plan.finished == ()
    assert [(f.source, f.missing) for f in plan.left_out] == [
        (Source.PAIRED, (StepKind.SYNC,)),
        # No AI server is among the kinds that can run either.
        (Source.TRANSLATION, (StepKind.AI, StepKind.TRANSLATE)),
    ]
    # Nothing ready works against the reference, so none is read.
    assert plan.reference is None
    # The reading of the reference is work too: without it the sync is left out even with its engine.
    no_read = plan_subtitles(item, options, ADD_TURKISH, available=(StepKind.CLEAN, StepKind.SYNC))
    assert no_read.left_out[0].missing == (StepKind.READ,)
    # Cleaning alone needs no reference, so it is planned.
    cleaned = plan_subtitles(
        item, replace(options, sync=SyncEngine.AS_IT_IS, languages={}), ADD_TURKISH, available=can_clean
    )
    assert [f.source for f in cleaned.finished] == [Source.PAIRED]


def test_a_wait_for_approval_is_work_that_must_be_available(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(cleanup=CLEAN, approval=Approval.EVERY)
    without = (StepKind.CLEAN,)
    plan = plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH, available=without)
    assert [f.missing for f in plan.left_out] == [(StepKind.APPROVAL,)]
    plan = plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH, available=(*without, StepKind.APPROVAL))
    assert plan.waits


def test_a_set_cleans_only_the_languages_its_rules_are_for(b: SimpleNamespace) -> None:
    sets = SETS | {"Turkish only": _set("Turkish only", "tr"), "English only": _set("English only", "en-US")}
    options = SubtitlesOptions(cleanup=dict.fromkeys(("Lyrics", "Turkish only", "English only"), RuleSetUse.USED))
    (finished,) = _plan(episode(b, b.subtitle(2)), options, ADD_TURKISH, rule_sets=sets).finished
    # Turkish is cleaned by the set for every language and by the one for Turkish; a region does not matter.
    assert finished.steps == (cleaning("Lyrics", "Turkish only", sets=sets),)
    english = SubtitleFile(Path("Show Name - S01E01.en.srt"), Language("eng"))
    both = TracksOptions(add_paired=[PairedFile.of(english)])
    (finished,) = _plan(episode(b, paired=(english,)), options, both, rule_sets=sets).finished
    assert finished.steps == (cleaning("English only", "Lyrics", sets=sets),)


def test_the_reference_is_cleaned_with_the_sets_for_its_language_but_never_of_its_lyrics(b: SimpleNamespace) -> None:
    sets = {name: _set(name) for name in (SDH_SET, LYRICS_SET, "Ads")} | {"Turkish only": _set("Turkish only", "tr")}
    options = SubtitlesOptions(cleanup=dict.fromkeys(sets, RuleSetUse.USED), sync=SyncEngine.ALASS)
    plan = _plan(episode(b, b.subtitle(2)), options, ADD_TURKISH, rule_sets=sets)
    assert plan.reference is not None
    # The English reference: the set for Turkish does not cover it, and the sung lines stay for a song's lines.
    assert plan.reference.clean == cleaning("Ads", SDH_SET, sets=sets)
    # Where the place keeps sound descriptions, the set that takes them out stays off the reference too.
    keep = replace(options, reference_settings={"sounds": "keep"})
    plan = _plan(episode(b, b.subtitle(2)), keep, ADD_TURKISH, rule_sets=sets)
    assert plan.reference is not None
    assert plan.reference.clean == cleaning("Ads", sets=sets)
    # No set left to clean it with.
    only = replace(options, cleanup={LYRICS_SET: RuleSetUse.USED})
    plan = _plan(episode(b, b.subtitle(2)), only, ADD_TURKISH, rule_sets=sets)
    assert plan.reference is not None
    assert plan.reference.clean is None


def test_a_set_that_does_not_exist_cleans_nothing(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(cleanup={"Deleted": RuleSetUse.USED})
    assert plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH).finished == ()
    # A subtitle of no known language gets the sets whose rules have no language only.
    nameless = SubtitleFile(Path("Show Name - S01E01.srt"), None)
    sets = SETS | {"Turkish only": _set("Turkish only", "tr")}
    options = SubtitlesOptions(cleanup={"Lyrics": RuleSetUse.USED, "Turkish only": RuleSetUse.USED})
    plan = _plan(
        episode(b, paired=(nameless,)), options, TracksOptions(add_paired=[PairedFile.of(nameless)]), rule_sets=sets
    )
    assert [f.steps for f in plan.finished] == [(cleaning("Lyrics", sets=sets),)]


def test_a_rule_that_changes_changes_the_step(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(cleanup=CLEAN)
    edited = SETS | {"Lyrics": RuleSet("Lyrics", (RuleDef(name="Lyrics rule", patterns=("y",)),))}
    before = _plan(episode(b, b.subtitle(2)), options, ADD_TURKISH, rule_sets=SETS).finished[0].steps
    after = _plan(episode(b, b.subtitle(2)), options, ADD_TURKISH, rule_sets=edited).finished[0].steps
    assert before != after
    paused = SETS | {"Lyrics": RuleSet("Lyrics", (RuleDef(name="Lyrics rule", patterns=("x",), paused=True),))}
    # A set whose rules are all paused has nothing to clean with.
    assert (
        _plan(
            episode(b, b.subtitle(2)),
            SubtitlesOptions(cleanup={"Lyrics": RuleSetUse.USED}),
            ADD_TURKISH,
            rule_sets=paused,
        ).finished
        == ()
    )


# Beside the video

CLEAN_HI = SubtitlesOptions(cleanup={"Hearing impaired": RuleSetUse.USED})


def beside(output: Output, base: SubtitlesOptions = CLEAN_HI) -> SubtitlesOptions:
    return replace(base, output=output)


def test_into_the_video_has_no_target(b: SimpleNamespace) -> None:
    plan = plan_subtitles(episode(b), CLEAN_HI, ADD_TURKISH)
    (finished,) = plan.finished
    assert finished.target is None
    assert plan.into_video == plan.finished
    assert plan.written == ()


def test_beside_reaches_a_paired_file_tracks_does_not_add(b: SimpleNamespace) -> None:
    item = episode(b)
    assert plan_subtitles(item, CLEAN_HI, TracksOptions()).finished == ()
    plan = plan_subtitles(item, beside(Output.REPLACE), TracksOptions())
    (finished,) = plan.finished
    assert finished.source is Source.PAIRED
    assert finished.target == TURKISH.path
    assert finished.replaces
    assert plan.into_video == ()
    assert plan.not_added == ()


def test_a_new_file_is_named_with_the_text(b: SimpleNamespace) -> None:
    options = beside(Output.NEW_FILE)
    (finished,) = plan_subtitles(episode(b), options, ADD_TURKISH).finished
    assert finished.target == Path("Show Name - S01E01_cleaned.tr.srt")
    assert not finished.replaces


def test_a_rerun_after_a_new_file_run_plans_nothing_and_flags_nothing(b: SimpleNamespace) -> None:
    done = SubtitleFile(Path("Show Name - S01E01_cleaned.tr.srt"), Language("tur"))
    plan = plan_subtitles(episode(b, paired=(TURKISH, done)), beside(Output.NEW_FILE), TracksOptions())
    assert (plan.finished, plan.cannot, plan.left_out) == ((), (), ())
    (earlier,) = plan.written_earlier
    assert (earlier.paired, earlier.target) == (TURKISH, done.path)


def test_a_result_named_in_another_case_is_written_earlier_too(b: SimpleNamespace) -> None:
    upper = SubtitleFile(Path("Show Name - S01E01_CLEANED.tr.srt"), Language("tur"))
    plan = plan_subtitles(episode(b, paired=(TURKISH, upper)), beside(Output.NEW_FILE), TracksOptions())
    assert (plan.finished, plan.cannot) == ((), ())
    assert [f.paired for f in plan.written_earlier] == [TURKISH]


def test_a_foreign_file_in_the_way_of_a_new_file_is_still_a_problem(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(languages={"de": Wanted.WANTED}, output=Output.NEW_FILE)
    item = episode(b, b.subtitle(2), paired=())
    there = SubtitleFile(item.file.path.with_name(f"{item.file.path.stem}.de.srt"), None)
    plan = plan_subtitles(episode(b, b.subtitle(2), paired=(there,)), options, TracksOptions())
    assert plan.written_earlier == ()
    assert [c.cannot for c in plan.cannot] == [(Cannot.TARGET_EXISTS,)]


def test_a_translation_is_written_by_its_language(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(languages={"de": Wanted.WANTED}, output=Output.NEW_FILE)
    item = episode(b, b.subtitle(2), paired=())
    (finished,) = plan_subtitles(item, options, TracksOptions()).finished
    assert finished.source is Source.TRANSLATION
    assert finished.target == item.file.path.with_name(f"{item.file.path.stem}.de.srt")


def test_a_translation_over_a_file_that_lies_there_is_a_problem(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(languages={"de": Wanted.WANTED}, output=Output.REPLACE)
    item = episode(b, b.subtitle(2), paired=())
    there = SubtitleFile(item.file.path.with_name(f"{item.file.path.stem}.de.srt"), None)
    # The scan found the file without a language, so German counts as absent.
    plan = plan_subtitles(episode(b, b.subtitle(2), paired=(there,)), options, TracksOptions())
    assert plan.finished == ()
    assert [c.cannot for c in plan.cannot] == [(Cannot.TARGET_EXISTS,)]


def test_a_cleaned_embedded_track_is_written_beside_by_its_language(b: SimpleNamespace) -> None:
    options = replace(CLEAN_HI, languages={"en": Wanted.WANTED}, output=Output.REPLACE)
    item = episode(b, b.subtitle(2), paired=())
    plan = plan_subtitles(item, options, TracksOptions())
    (finished,) = plan.finished
    assert finished.source is Source.EMBEDDED
    assert finished.target == item.file.path.with_name(f"{item.file.path.stem}.en.srt")
    assert plan.into_video == ()


def test_two_embedded_tracks_of_one_language_get_two_names(b: SimpleNamespace) -> None:
    options = replace(CLEAN_HI, languages={"en": Wanted.WANTED}, output=Output.NEW_FILE)
    item = episode(b, b.subtitle(2), b.subtitle(3, hearing_impaired=True), paired=())
    plan = plan_subtitles(item, options, TracksOptions())
    stem = item.file.path.stem
    assert [f.target.name for f in plan.finished if f.target] == [f"{stem}.en.srt", f"{stem}.en.sdh.srt"]
    assert plan.cannot == ()


def test_a_picture_reference_needs_a_tesseract_model_for_its_language(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(languages={"de": Wanted.WANTED})
    item = episode(b, pgs(2, "eng"), paired=())
    # Models are not asked about, or the language has one: the subtitle is planned.
    for models in (None, {"eng", "tur"}):
        assert [f.source for f in plan_subtitles(item, options, TracksOptions(), ocr_languages=models).finished] == [
            Source.TRANSLATION
        ]
    plan = plan_subtitles(item, options, TracksOptions(), ocr_languages={"tur"})
    assert plan.finished == ()
    assert [(f.source, f.missing) for f in plan.left_out] == [(Source.TRANSLATION, (StepKind.OCR,))]
    # A text reference is read without Tesseract.
    text = episode(b, b.subtitle(2), paired=())
    assert plan_subtitles(text, options, TracksOptions(), ocr_languages=set()).left_out == ()


def test_a_chosen_group_is_matched_with_the_flags_the_place_reads_from_names(b: SimpleNamespace) -> None:
    from showrunner.app.batches.choices import TrackSignature

    named = replace(b.subtitle(2), name="SDH")  # named for the flag it does not carry
    item = episode(b, named, paired=())
    signature = TrackSignature.of(named, flags_from_names=False)
    options = SubtitlesOptions(reference=Reference(ReferenceKind.TRACK, signature.match()))
    assert choose_reference(item, options, flags_from_names=False).fallback is False
    # Read with the flag from the name, the track is another group: the choice finds none and Automatic steps in.
    assert choose_reference(item, options, flags_from_names=True).fallback is True


def test_a_sync_needs_an_engine_that_can_run_and_for_the_audio_one_that_can_listen(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC)
    text = episode(b, b.subtitle(2))
    audio = episode(b)  # no subtitle track: the reference is the sound
    # Not asked about: planned either way.
    assert [f.missing for f in plan_subtitles(text, options, ADD_TURKISH).finished] == [()]
    assert [f.missing for f in plan_subtitles(audio, options, ADD_TURKISH).finished] == [()]
    # The engine runs against a subtitle but cannot listen: only the audio is left out, and it says what it lacks.
    plan = plan_subtitles(text, options, ADD_TURKISH, syncs={SyncEngine.FFSUBSYNC: False})
    assert plan.finished != ()
    assert plan.left_out == ()
    plan = plan_subtitles(audio, options, ADD_TURKISH, syncs={SyncEngine.FFSUBSYNC: False})
    assert plan.finished == ()
    assert [f.missing for f in plan.left_out] == [(StepKind.AUDIO,)]
    assert plan_subtitles(audio, options, ADD_TURKISH, syncs={SyncEngine.FFSUBSYNC: True}).left_out == ()
    # Another engine than the one the place chose, or none: left out, whatever the reference.
    for syncs in ({SyncEngine.ALASS: True}, {}):
        plan = plan_subtitles(text, options, ADD_TURKISH, syncs=syncs)
        assert [f.missing for f in plan.left_out] == [(StepKind.SYNC,)]


def test_against_the_audio_a_waiting_re_split_leaves_the_sync_to_run(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(
        sync=SyncEngine.FFSUBSYNC, lines=Lines.BY_TIMING, reference=Reference(ReferenceKind.AUDIO)
    )
    plan = plan_subtitles(episode(b, b.subtitle(2)), options, ADD_TURKISH)
    assert [[step.kind for step in f.steps] for f in plan.finished] == [[StepKind.SYNC]]
    assert plan.cannot == ()


GERMAN = SubtitlesOptions(languages={"de": Wanted.WANTED})
INSTALLED = AiModels("sample:9b", ("other:3b", "sample:9b"))


def _translate_of(finished: FinishedSubtitle) -> Step:
    return next(s for s in finished.steps if s.kind is StepKind.TRANSLATE)


def test_a_place_that_chooses_no_model_translates_with_the_settings_one(b: SimpleNamespace) -> None:
    plan = plan_subtitles(episode(b, b.subtitle(2)), GERMAN, TracksOptions(), ai=INSTALLED)
    # Named in the step, so a translation made by another model is not reused after Settings changed.
    assert _translate_of(plan.finished[0]).model == "sample:9b"
    own = replace(GERMAN, model="other:3b", lines=Lines.WITH_AI, sync=SyncEngine.FFSUBSYNC)
    plan = plan_subtitles(episode(b, b.subtitle(2)), own, ADD_TURKISH, ai=INSTALLED)
    assert {s.model for f in plan.finished for s in f.steps if s.uses_ai} == {"other:3b"}


def test_ai_work_without_a_server_or_its_model_is_left_out_and_says_which(b: SimpleNamespace) -> None:
    item = episode(b, b.subtitle(2))
    every = frozenset(StepKind) - {StepKind.AI}
    (no_server,) = plan_subtitles(item, GERMAN, TracksOptions(), available=every).left_out
    assert no_server.missing == (StepKind.AI,)
    gone = replace(GERMAN, model="gone:7b")
    (no_model,) = plan_subtitles(item, gone, TracksOptions(), ai=INSTALLED).left_out
    assert no_model.missing == (StepKind.MODEL,)
    (none_chosen,) = plan_subtitles(item, GERMAN, TracksOptions(), ai=AiModels("", INSTALLED.installed)).left_out
    assert (none_chosen.missing, _translate_of(none_chosen).model) == ((StepKind.MODEL,), "")
    # Unchecked, as a plan made without the server's models is.
    assert plan_subtitles(item, gone, TracksOptions()).finished != ()


def test_a_translation_keeps_the_title_and_the_place_s_kept_names(b: SimpleNamespace) -> None:
    options = replace(
        GERMAN, names={"Town Square": Wanted.WANTED, "show name": Wanted.WANTED, "Old Mill": Wanted.NOT_HERE}
    )
    plan = plan_subtitles(episode(b, b.subtitle(2)), options, TracksOptions())
    # The title first, each name once whatever its case; a name taken back here is not kept.
    assert _translate_of(plan.finished[0]).names == ("Show Name", "Town Square")


def test_a_movie_keeps_its_own_title(b: SimpleNamespace) -> None:
    item = replace(episode(b, b.subtitle(2)), identity=Movie("Movie Name", 2020))
    assert glossary(item, SubtitlesOptions()) == ("Movie Name",)
    # A place may take the title out: it is then translated like any other word.
    off = SubtitlesOptions(names={"Movie Name": Wanted.NOT_HERE, "Town Square": Wanted.WANTED})
    assert glossary(item, off) == ("Town Square",)


ENGLISH = SubtitleFile(Path("Show Name - S01E01.en.srt"), Language("eng"))
GERMAN_WANTED = SubtitlesOptions(languages={"de": Wanted.WANTED})


def test_automatic_takes_a_text_track_then_a_paired_file_then_a_picture(b: SimpleNamespace) -> None:
    text, picture = b.subtitle(2), pgs(3)
    reference = plan_subtitles(episode(b, text, picture, paired=(ENGLISH,)), GERMAN_WANTED, TracksOptions()).reference
    assert (reference.track, reference.paired) == (text, None)
    # A video with only a picture track works against the English file beside it, with no OCR.
    reference = plan_subtitles(episode(b, picture, paired=(TURKISH, ENGLISH)), GERMAN_WANTED, TracksOptions()).reference
    assert reference.paired == ENGLISH
    assert reference.track.language == ENGLISH.language
    assert reference.step is None
    # An English file comes before a text track in another language.
    spanish = b.subtitle(2, language="spa")
    reference = plan_subtitles(episode(b, spanish, paired=(ENGLISH,)), GERMAN_WANTED, TracksOptions()).reference
    assert reference.paired == ENGLISH


def test_a_paired_file_in_another_language_is_never_automatic_s(b: SimpleNamespace) -> None:
    spanish_pgs = pgs(3, "spa")
    reference = plan_subtitles(episode(b, spanish_pgs), GERMAN_WANTED, TracksOptions()).reference
    assert (reference.track, reference.paired) == (spanish_pgs, None)
    assert plan_subtitles(episode(b), GERMAN_WANTED, TracksOptions()).cannot[0].cannot == (Cannot.NO_REFERENCE,)


def test_a_file_the_app_wrote_is_never_the_reference(b: SimpleNamespace) -> None:
    written = (
        SubtitleFile(Path("Show Name - S01E01_cleaned.en.srt"), Language("eng")),
        SubtitleFile(Path("Show Name - S01E01_ai.en.srt"), Language("eng")),
    )
    picture = pgs(3)
    reference = plan_subtitles(episode(b, picture, paired=written), GERMAN_WANTED, TracksOptions()).reference
    assert (reference.track, reference.paired) == (picture, None)
    chosen = Reference(ReferenceKind.TRACK, TrackMatch(kind=KindTest.SUBTITLE, source=SourceTest.PAIRED))
    options = replace(GERMAN_WANTED, reference=chosen)
    assert plan_subtitles(episode(b, picture, paired=written), options, TracksOptions()).reference.fallback


def test_a_chosen_paired_file_is_matched_in_every_episode_by_what_it_is(b: SimpleNamespace) -> None:
    sdh = TrackMatch(kind=KindTest.SUBTITLE, languages=["en"], hearing_impaired=FlagTest.SET, source=SourceTest.PAIRED)
    options = replace(GERMAN_WANTED, reference=Reference(ReferenceKind.TRACK, sdh))
    text = b.subtitle(2)
    for number in (1, 2):
        paired = SubtitleFile(Path(f"Show Name - S01E0{number}.en.sdh.srt"), Language("eng"), sdh=True)
        reference = plan_subtitles(episode(b, text, paired=(ENGLISH, paired)), options, TracksOptions()).reference
        assert (reference.paired, reference.fallback) == (paired, False)
    # An episode with only the plain file falls back to Automatic, which takes the text track.
    reference = plan_subtitles(episode(b, text, paired=(ENGLISH,)), options, TracksOptions()).reference
    assert (reference.track, reference.paired, reference.fallback) == (text, None, True)


def test_a_reference_file_is_synced_to_the_audio_first_and_never_re_split_onto_itself(b: SimpleNamespace) -> None:
    options = SubtitlesOptions(cleanup=CLEAN, sync=SyncEngine.ALASS, lines=Lines.BY_TIMING)
    tracks = TracksOptions(add_paired=[PairedFile.of(TURKISH), PairedFile.of(ENGLISH)])
    item = episode(b, pgs(3), paired=(TURKISH, ENGLISH))
    plan = plan_subtitles(item, options, tracks, syncs={SyncEngine.ALASS: True})
    assert plan.reference.paired == ENGLISH
    assert plan.reference.sync == Step(StepKind.SYNC, engine=SyncEngine.ALASS, settings=options.engine_settings())
    steps = {finished.paired: [step.kind for step in finished.steps] for finished in plan.finished}
    # Its own sync moves it onto the synced reference; other files are re-split onto it.
    assert steps == {
        TURKISH: [StepKind.CLEAN, StepKind.SYNC, StepKind.RESPLIT],
        ENGLISH: [StepKind.CLEAN, StepKind.SYNC],
    }
    # An engine that cannot work against the audio leaves the reference file in its own time, never read by OCR.
    plan = plan_subtitles(item, options, tracks, syncs={SyncEngine.ALASS: False})
    assert (plan.reference.paired, plan.reference.sync) == (ENGLISH, None)
    steps = {finished.paired: [step.kind for step in finished.steps] for finished in plan.finished}
    assert steps[ENGLISH] == [StepKind.CLEAN]


def test_the_timing_step_is_last_on_every_finished_subtitle_and_only_where_the_row_fixes(b: SimpleNamespace) -> None:
    item = episode(b, b.subtitle(2))
    options = SubtitlesOptions(
        sync=SyncEngine.ALASS,
        lines=Lines.BY_TIMING,
        timing=TimingFix.FIX,
        timing_values={"shortest": "1.2", "gap": "0.1", "overlaps": "cut"},
    )
    plan = plan_subtitles(item, options, ADD_TURKISH)
    assert plan.finished[0].steps[-2].kind is StepKind.RESPLIT
    assert plan.finished[0].steps[-1] == Step(
        StepKind.TIMING, settings=(("gap", "0.1"), ("overlaps", "cut"), ("shortest", "1.2"))
    )
    # As it is plans no step, but the values still set the report's limits and the gap.
    plan = plan_subtitles(item, replace(options, timing=TimingFix.AS_IT_IS), ADD_TURKISH)
    assert all(s.kind is not StepKind.TIMING for f in plan.finished for s in f.steps)
    assert plan.timing.limits == (1.2, 25.0)
    assert plan.timing.kept == 0.1
    # The re-split's line ends keep to the gap and limits either way; the overlap fix is the timing step's.
    assert plan.finished[0].steps[-1].settings == (("gap", "0.1"), ("shortest", "1.2"))
    # Fix where there is room with every field empty asks for nothing.
    assert plan_subtitles(item, SubtitlesOptions(timing=TimingFix.FIX), ADD_TURKISH).finished == ()


def test_a_translation_is_never_synced_so_no_shift_moves_its_marked_and_sent_back_lines(b: SimpleNamespace) -> None:
    shift = Shift(100.0, 200.0, 1.2, False, ((110.0,),))
    sent = (Anchor(110.0, 112.0, "Line"),)
    tracks = TracksOptions(add_paired=[PairedFile.of(TURKISH), PairedFile.of(ENGLISH)])
    items = [
        episode(b, b.subtitle(2)),
        episode(b, b.subtitle(2), paired=()),
        episode(b, paired=(TURKISH, ENGLISH)),
        episode(b, pgs(3), paired=(ENGLISH,)),
    ]
    seen = set()
    for item, sync, lines, output, translate, kind in product(
        items, SyncEngine, Lines, Output, Translate, (ReferenceKind.AUTOMATIC, ReferenceKind.AUDIO)
    ):
        options = SubtitlesOptions(
            languages={"tr": Wanted.WANTED, "de": Wanted.WANTED},
            translate=translate,
            reference=Reference(kind),
            cleanup=CLEAN,
            sync=sync,
            lines=lines,
            timing=TimingFix.FIX,
            timing_values={"shortest": "1.2"},
            model="Sample 9B Instruct",
            output=output,
        )
        for finished in plan_subtitles(item, options, tracks, edits_of=lambda *_: ((), (), (sent,), (shift,))).finished:
            kinds = {step.kind for step in finished.steps}
            assert not (kinds & {StepKind.TRANSLATE, StepKind.AGAIN} and kinds & {StepKind.SYNC, StepKind.SHIFT})
            seen |= kinds
    assert seen >= {StepKind.AGAIN, StepKind.SHIFT}
