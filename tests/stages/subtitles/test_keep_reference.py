"""A picture reference's text kept as a subtitle of its own: only a picture one, only where no text subtitle of the
file is in its language, cleaned like any, and named and flagged by the picture track."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from tests.stages.subtitles.test_plan import CLEAN_HI, cleaning, episode, pgs, plan_subtitles

from showrunner.core.language import Language
from showrunner.core.media import SubtitleFile
from showrunner.core.track import TrackFlags
from showrunner.stages.subtitles import (
    Output,
    Reference,
    ReferenceKind,
    Source,
    Step,
    StepKind,
    SubtitlesOptions,
)
from showrunner.stages.subtitles.plan import kept_flags
from showrunner.stages.tracks import KindTest, TrackMatch, TracksOptions

KEEP = SubtitlesOptions(reference_settings={"text": "keep"})


def test_a_picture_reference_is_kept_after_its_read_and_its_starts(b: SimpleNamespace) -> None:
    item = episode(b, pgs(2), paired=())
    plan = plan_subtitles(item, KEEP, TracksOptions())
    (kept,) = plan.finished
    assert (kept.source, kept.language, kept.steps, kept.format) == (
        Source.REFERENCE,
        Language("eng"),
        (Step(StepKind.KEEP),),
        "srt",
    )
    assert kept.track == pgs(2)
    assert kept.target is None
    assert plan.reference is not None
    assert plan.reference.step == Step(StepKind.OCR)
    assert plan.reference.starts is not None
    # Empty keeps nothing.
    assert plan_subtitles(item, SubtitlesOptions(), TracksOptions()).finished == ()


def test_the_kept_reference_is_cleaned_with_the_sets_for_its_language(b: SimpleNamespace) -> None:
    options = replace(CLEAN_HI, reference_settings={"text": "keep"})
    (kept,) = plan_subtitles(episode(b, pgs(2), paired=()), options, TracksOptions()).finished
    assert kept.steps == (Step(StepKind.KEEP), cleaning("Hearing impaired"))


def test_a_text_reference_or_text_like_the_kept_one_keeps_nothing(b: SimpleNamespace) -> None:
    english = SubtitleFile(Path("Show Name - S01E01.en.srt"), Language("eng"))
    for item in (
        episode(b, b.subtitle(2), paired=()),  # the reference is text already
        episode(b, pgs(2), b.subtitle(3), paired=()),  # a text track in its language
        episode(b, pgs(2), paired=(english,)),  # a text file beside the video in its language
    ):
        assert plan_subtitles(item, KEEP, TracksOptions()).finished == ()
    # A place that chose the picture group keeps nothing where the file holds text in its language, as after a keep.
    picture = TrackMatch(kind=KindTest.SUBTITLE, codecs=["S_HDMV/PGS"])
    chosen = replace(KEEP, reference=Reference(ReferenceKind.TRACK, picture))
    assert plan_subtitles(episode(b, pgs(2), b.subtitle(3), paired=()), chosen, TracksOptions()).finished == ()
    # Text in another language, forced text or text for another audience does not stand in for it.
    other = episode(b, pgs(2), b.subtitle(3, language="tur"), paired=())
    assert [f.source for f in plan_subtitles(other, KEEP, TracksOptions()).finished] == [Source.REFERENCE]
    sdh = replace(pgs(2), flags=TrackFlags(hearing_impaired=True))
    for item in (
        episode(b, pgs(2), b.subtitle(3, forced=True), paired=()),
        episode(b, sdh, b.subtitle(3), paired=()),
        episode(b, pgs(2), b.subtitle(3, hearing_impaired=True), paired=()),
    ):
        assert [f.source for f in plan_subtitles(item, chosen, TracksOptions()).finished] == [Source.REFERENCE]
    # Hearing impaired alike, from a file's name too, does.
    sdh_file = SubtitleFile(Path("Show Name - S01E01.en.sdh.srt"), Language("eng"), sdh=True)
    assert plan_subtitles(episode(b, sdh, paired=(sdh_file,)), chosen, TracksOptions()).finished == ()
    # A picture track with no language is kept once: text with no language then stands in for it.
    unknown = replace(pgs(2), language=None)
    assert len(plan_subtitles(episode(b, unknown, paired=()), KEEP, TracksOptions()).finished) == 1
    after = episode(b, unknown, b.subtitle(3, language=None), paired=())
    assert plan_subtitles(after, chosen, TracksOptions()).finished == ()


def test_beside_the_video_it_is_named_by_language_and_hearing_impaired_never_forced(b: SimpleNamespace) -> None:
    stem = "Show Name - S01E01"
    # Chosen by the place, as Automatic never takes a forced track.
    chosen = Reference(ReferenceKind.TRACK, TrackMatch(kind=KindTest.SUBTITLE))
    for output in (Output.REPLACE, Output.NEW_FILE):
        options = replace(KEEP, output=output, reference=chosen)
        for flags, name in ((TrackFlags(), f"{stem}.en.srt"), (TrackFlags(True, True, True), f"{stem}.en.sdh.srt")):
            item = episode(b, replace(pgs(2), flags=flags), paired=())
            (kept,) = plan_subtitles(item, options, TracksOptions()).finished
            assert kept.target is not None
            assert kept.target.name == name.replace(stem, item.file.path.stem)


def test_its_flags_are_off_but_hearing_impaired_from_the_track_or_its_name() -> None:
    assert kept_flags(replace(pgs(2), flags=TrackFlags(True, True, True))) == TrackFlags(hearing_impaired=True)
    named = replace(pgs(2), name="English SDH")
    assert kept_flags(named) == TrackFlags(hearing_impaired=True)
    assert kept_flags(named, flags_from_names=False) == TrackFlags()


def test_it_is_left_out_where_the_keep_or_the_read_cannot_run(b: SimpleNamespace) -> None:
    item = episode(b, pgs(2), paired=())
    without = frozenset(StepKind) - {StepKind.KEEP}
    plan = plan_subtitles(item, KEEP, TracksOptions(), available=without)
    assert [f.missing for f in plan.left_out] == [(StepKind.KEEP,)]
    plan = plan_subtitles(item, KEEP, TracksOptions(), ocr_languages={"tur"})
    assert [f.missing for f in plan.left_out] == [(StepKind.OCR,)]
    assert plan.reference is None
