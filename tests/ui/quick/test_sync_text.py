"""What the views say about a sync: what it found, in words, and what a left-out sync lacks."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication
from pytestqt.qtbot import QtBot

from showrunner.app.jobs.stages import Stage, SubtitlesStage
from showrunner.app.library.library import Library
from showrunner.core.language import Language
from showrunner.core.media import MediaFile, MediaItem, SubtitleFile
from showrunner.core.track import AudioProperties, SubtitleProperties, Track, TrackKind, VideoProperties
from showrunner.stages.subtitles import Output, StepKind, SubtitlePlan, SubtitlesOptions, SyncEngine, plan_subtitles
from showrunner.stages.subtitles.sync import SyncReport
from showrunner.stages.tracks import PairedFile, TracksOptions
from showrunner.ui.quick import jobs, preview, subtitles
from showrunner.ui.quick.preview import missing_phases, sync_found
from showrunner.ui.quick.window import WindowController
from showrunner.ui.quick.workspace import Statuses

from .conftest import program_statuses, with_engines
from .test_choices import open_season, settle
from .test_subtitles_place import row


def report(**changes: Any) -> SyncReport:
    found = {
        "engine": "ffsubsync",
        "offset": -2.4,
        "scale": 1.0,
        "score": 0.4,
        "shift": 2.4,
        "in_sync": False,
        "needs_review": False,
    }
    return SyncReport(**(found | changes))


def test_what_a_sync_found_is_told_in_words() -> None:
    assert sync_found(report()) == "moved -2.40 s"
    assert sync_found(report(offset=0.5, scale=1.001, shift=1.8)) == "moved +0.50 s and stretched by 1.0010"
    assert sync_found(report(offset=0.1, shift=0.1, in_sync=True)) == "already in sync (0.10 s), kept as it is"
    assert sync_found(report(needs_review=True, score=0.05)) == "moved -2.40 s · needs review: score 0.05"
    off = report(needs_review=True, off_speech=((720.0, 840.0, 2.5), (840.0, 960.0, -1.5)))
    assert (
        sync_found(off)
        == "moved -2.40 s · needs review: off the speech at 12:00-14:00 by +2.5 s, 14:00-16:00 by -1.5 s"
    )
    holes = report(placed=20, unchecked=((600.0, 720.0), (840.0, 960.0)), needs_review=True, accepted=True)
    assert sync_found(holes) == (
        "moved -2.40 s · 20 lines placed by the speech · not checked on the speech at 10:00-12:00, 14:00-16:00"
        " · needs review: score 0.40 · accepted"
    )
    assert sync_found(report(placed=1)) == "moved -2.40 s · 1 line placed by the speech"
    # The lines laid on burned-in captions are said apart, before those still placed by the speech.
    assert sync_found(report(placed=20, captioned=19)) == (
        "moved -2.40 s · 19 lines placed on burned-in captions · 1 line placed by the speech"
    )
    assert sync_found(report(placed=3, captioned=3)) == "moved -2.40 s · 3 lines placed on burned-in captions"
    # Those laid on the words heard in a hole without captions come between the two.
    assert sync_found(report(placed=20, captioned=12, heard=7)) == (
        "moved -2.40 s · 12 lines placed on burned-in captions · 7 lines placed on the words heard there"
        " · 1 line placed by the speech"
    )


def test_a_sync_off_its_meaning_pairs_says_where_and_a_doubt_the_pairs_set_aside_is_noted() -> None:
    from showrunner.ui.quick.preview import doubt_note

    pairs = report(needs_review=True, off_pairs=((549.0, 596.0, 1.36), (814.0, 853.0, -2.07)))
    assert sync_found(pairs) == (
        "moved -2.40 s · needs review: off the meaning pairs at 9:09-9:56 by +1.4 s, 13:34-14:13 by -2.1 s"
    )
    both = replace(pairs, off_speech=((900.0, 1020.0, 1.3),))
    assert sync_found(both) == (
        "moved -2.40 s · needs review: off the speech at 15:00-17:00 by +1.3 s · off the meaning pairs at "
        "9:09-9:56 by +1.4 s, 13:34-14:13 by -2.1 s"
    )
    many = report(needs_review=True, off_pairs=tuple((k * 60.0, k * 60.0 + 50, -1.5 * k) for k in range(1, 13)))
    assert sync_found(many) == "moved -2.40 s · needs review: off the meaning pairs in 12 places, by up to -18.0 s"
    # The pairs agree where the engine doubted: not marked, and the score said apart, as a note, in the long form only.
    set_aside = report(engine="lapse", score=0.54, doubt_set_aside=True)
    assert sync_found(set_aside) == "moved -2.40 s"
    assert doubt_note(set_aside) == "lapse doubted it (score 0.54); the meaning pairs agree"
    assert doubt_note(report()) == doubt_note(None) == ""


def test_a_sync_moved_in_parts_says_each_part_and_the_file_list_their_count() -> None:
    three = ((35.0, 683.0, -0.9), (683.4, 875.0, 1.81), (875.5, 1300.0, 4.76))
    parts = report(parts=three, placed=18, scale=1.0)
    assert sync_found(parts) == (
        "moved in 3 parts: -0.90 s, +1.81 s from 11:23, +4.76 s from 14:35 · 18 lines placed by the speech"
    )
    assert sync_found(parts, short=True) == "moved in 3 parts"
    stretched = report(parts=three, scale=25 / 23.976)
    assert sync_found(stretched).startswith("moved in 3 parts and stretched by 1.0427: -0.90 s, +1.81 s from 11:23")
    assert sync_found(stretched, short=True) == "moved in 3 parts and stretched by 1.0427"
    many = report(parts=tuple((k * 100.0, k * 100.0 + 90, k - 9.49) for k in range(15)), scale=25 / 23.976)
    assert sync_found(many) == "moved in 15 parts and stretched by 1.0427, -9.49 to +4.51 s"
    # The words of a result in parts that needs review, long and short; the engine's score does not judge it.
    off = replace(
        parts, needs_review=True, placed=0, unplaced=3, off_speech=((805.0, 910.0, 1.2), (1200.0, 1300.0, -1.5))
    )
    assert sync_found(off) == (
        "moved in 3 parts: -0.90 s, +1.81 s from 11:23, +4.76 s from 14:35 · needs review: off the speech at "
        "13:25-15:10 by +1.2 s, 20:00-21:40 by -1.5 s · 3 lines have no place in the video"
    )
    assert sync_found(replace(off, off_speech=())).endswith("needs review: 3 lines have no place in the video")
    assert sync_found(off, short=True) == "moved in 3 parts · needs review"


def test_a_sync_against_the_audio_without_its_program_lacks_the_audio_and_another_engine_lacks_itself() -> None:
    video = Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080))
    paired = SubtitleFile(Path("a.tr.srt"), Language("tur"))
    item = MediaItem(None, MediaFile(Path("a.mkv"), "matroska", tracks=(video,)), (paired,))  # type: ignore[arg-type]
    tracks = TracksOptions(add_paired=[PairedFile.of(paired)])
    for engine, kind in ((SyncEngine.FFSUBSYNC, StepKind.AUDIO), (SyncEngine.ALASS, StepKind.SYNC)):
        plan = plan_subtitles(item, SubtitlesOptions(sync=engine), tracks, syncs={SyncEngine.FFSUBSYNC: False})
        (finished,) = plan.left_out
        assert finished.missing == (kind,)
        assert missing_phases(finished) == [kind.value]


def test_the_file_list_says_what_the_last_sync_found(
    engines: WindowController, library: Library, qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = engines
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "ffsubsync")
    settle(controller, qtbot)
    (plan,) = controller.subtitles["files"][0]["plan"]
    assert (plan["steps"].split(" → ")[0], plan["found"], plan["review"]) == ("sync with ffsubsync", "", False)
    monkeypatch.setattr(subtitles, "kept_sync", lambda work, finished: report(needs_review=True))
    controller.set_subtitle_choice("sync", "ffsubsync")
    controller.set_setting("ffsubsync.unsure_below", "0.9")  # a change, so the place is built again
    settle(controller, qtbot)
    (plan,) = controller.subtitles["files"][0]["plan"]
    assert (plan["found"], plan["review"]) == ("moved -2.40 s · needs review: score 0.40", True)
    assert row(controller, "sync")["note"] == ""


def test_jobs_and_review_say_no_file_was_written_for_a_subtitle_that_came_out_as_it_went_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    video = Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080))
    paired = SubtitleFile(Path("a.tr.srt"), Language("tur"))
    item = MediaItem(None, MediaFile(Path("a.mkv"), "matroska", tracks=(video,)), (paired,))  # type: ignore[arg-type]
    options = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC, output=Output.NEW_FILE)
    plan = plan_subtitles(item, options, TracksOptions(), syncs={SyncEngine.FFSUBSYNC: True})
    assert [line.endswith("a_cleaned.tr.srt.") for line in jobs.beside_text(plan)] == [True]
    monkeypatch.setattr(jobs, "left_as_it_was", lambda work, finished: True)
    assert jobs.beside_text(plan) == ["a_cleaned.tr.srt not written: the subtitle came out as it went in."]
    monkeypatch.setattr(preview, "left_as_it_was", lambda work, finished: True)
    sentences = [r["text"] for r in preview._subtitle_lines(_Preview(plan), False) if r["label"] == "Subtitle files"]
    assert sentences == ["Turkish: came out as it went in, so no file is written beside the video."]


class _Preview:
    """Stands in for a file's preview: only the subtitle plan is asked of it."""

    def __init__(self, plan: SubtitlePlan) -> None:
        self._plan = plan

    def plan_for(self, stage: str) -> Any:
        return SimpleNamespace(plan=self._plan)


def _ffsubsync_only(statuses: Statuses) -> Sequence[Stage]:
    """The pipeline of `with_engines`, where the subtitle plans know only ffsubsync to run."""
    only = ((SyncEngine.FFSUBSYNC, False),)
    return tuple(replace(s, syncs=only) if isinstance(s, SubtitlesStage) else s for s in with_engines(statuses))


def test_best_fit_is_never_greyed_and_the_file_list_names_the_engine_that_runs(
    qapp: QApplication, library: Library, qtbot: QtBot
) -> None:
    controller = WindowController(statuses=program_statuses, make_pipeline=_ffsubsync_only)
    open_season(controller, library, qtbot)
    controller.set_subtitle_choice("output", "new-file")
    controller.set_subtitle_choice("sync", "best-fit")
    settle(controller, qtbot)
    choices = {choice["key"]: choice for choice in row(controller, "sync")["choices"]}
    assert choices["best-fit"].get("enabled", True)
    assert choices["alass"]["enabled"] is False  # not installed here
    assert row(controller, "sync")["settings"] == []
    (plan,) = controller.subtitles["files"][0]["plan"]
    assert plan["steps"].split(" → ")[0] == "sync with ffsubsync (alass not found)"
    controller.set_subtitle_choice("sync", "ffsubsync")  # chosen, not a fallback
    settle(controller, qtbot)
    (plan,) = controller.subtitles["files"][0]["plan"]
    assert plan["steps"].split(" → ")[0] == "sync with ffsubsync"
    controller.deleteLater()


def test_a_sync_whose_speech_has_no_centre_channel_says_it_is_not_checked_where_silero_is_missing() -> None:
    paired = SubtitleFile(Path("a.tr.srt"), Language("tur"))
    tracks = TracksOptions(add_paired=[PairedFile.of(paired)])

    def plan(channels: int, voice: bool = False) -> SubtitlePlan:
        audio = Track(1, TrackKind.AUDIO, "A_AAC", Language("eng"), audio=AudioProperties(channels))
        english = Track(2, TrackKind.SUBTITLE, "S_TEXT/UTF8", Language("eng"), subtitle=SubtitleProperties())
        video = Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080))
        file = MediaFile(Path("a.mkv"), "matroska", tracks=(video, audio, english))
        available = set(StepKind) if voice else set(StepKind) - {StepKind.VOICE}
        options = SubtitlesOptions(sync=SyncEngine.ALASS)
        return plan_subtitles(MediaItem(None, file, (paired,)), options, tracks, available=available)  # type: ignore[arg-type]

    unchecked = (
        "not checked against the speech: its audio has no centre channel and Silero voice detection is not installed"
    )
    assert preview.speech_unchecked(plan(2)) == unchecked
    assert preview.speech_unchecked(plan(6)) == ""
    assert preview.speech_unchecked(plan(2, voice=True)) == ""


def test_get_it_ends_the_line_as_a_link_and_the_line_stays_plain_text() -> None:
    rich = preview.with_get("1 < 2 & off", "silero")
    assert rich == '1 &lt; 2 &amp; off <a href="silero">Get it</a>'


def test_what_pairing_by_meaning_gave_the_sync_is_told_in_words() -> None:
    from showrunner.stages.subtitles.anchors import Anchors, Piece
    from showrunner.ui.quick.preview import meaning_found

    pieces = (Piece(0, 199, -0.6), Piece(200, 349, 1.7), Piece(350, 492, 3.7))
    found = Anchors(493, 485, 426, (), tuple(range(28)), (25.0, 23.976), pieces, True, "digest")
    made = report(meaning="made", stretch=25 / 23.976)
    # The cuts are said where the sync acted on them, from its parts.
    acted = replace(made, parts=((0.0, 751.0, -0.6), (751.4, 1080.0, 1.7), (1082.0, 2800.0, 3.7)))
    assert meaning_found(acted, found) == (
        "Matched by meaning: 485 of 493 lines · frame rate corrected (25 to 23.976 fps) · 2 cuts at 12:31 and "
        "18:02 · 28 lines matched nothing, moved with the lines around them",
        "ink",
    )
    many = replace(made, parts=tuple((k * 100.0, k * 100.0 + 90, 0.0) for k in range(15)))
    assert "· 14 cuts ·" in meaning_found(many, found)[0]
    # Not acted on: the cuts of the parts the sync kept apart, with why; where the steps were too small to be cuts,
    # there are no such parts and nothing is said.
    unused = ((0.0, 751.0, -0.6), (751.4, 1080.0, 1.7), (1082.0, 2800.0, 3.7))
    assert meaning_found(replace(made, one_shift=True, unused=unused), found) == (
        "Matched by meaning: 485 of 493 lines · frame rate corrected (25 to 23.976 fps) · 2 cuts at 12:31 and "
        "18:02, not acted on: the sync is set to one shift · 28 lines matched nothing, left where the sync put them",
        "ink",
    )
    assert meaning_found(replace(made, unused=unused), found)[0] == (
        "Matched by meaning: 485 of 493 lines · frame rate corrected (25 to 23.976 fps) · 2 cuts at 12:31 and "
        "18:02, not acted on: the engine's result lies better on the speech · 28 lines matched nothing, left where "
        "the sync put them"
    )
    assert meaning_found(replace(made, one_shift=True), found)[0] == (
        "Matched by meaning: 485 of 493 lines · frame rate corrected (25 to 23.976 fps) · 28 lines matched nothing, "
        "left where the sync put them"
    )
    assert meaning_found(replace(made, unused=unused), found, short=True)[0] == (
        "Matched by meaning: 485 of 493 · frame rate corrected · 2 cuts, not acted on"
    )
    # The rate is said only where it was applied.
    assert meaning_found(report(meaning="made"), replace(found, alone=())) == (
        "Matched by meaning: 485 of 493 lines",
        "ink",
    )
    few = replace(found, steady=112, trusted=False)
    assert meaning_found(made, few) == ("Matched by meaning: only 112 of 493 lines, too few to use", "faint")
    assert meaning_found(report(meaning="uncovered:haw"), None) == (
        "Not matched by meaning: the model does not support Hawaiian",
        "faint",
    )
    assert meaning_found(report(meaning="failed:out of memory"), None) == (
        "Not matched by meaning: the model could not be opened (out of memory). It tries again on the next run.",
        "danger",
    )
    assert meaning_found(report(), None) == ("", "")
    # The file list's narrow column says the counts alone.
    assert meaning_found(acted, found, short=True) == (
        "Matched by meaning: 485 of 493 · frame rate corrected · 2 cuts",
        "ink",
    )
    assert meaning_found(made, found, short=True) == ("Matched by meaning: 485 of 493 · frame rate corrected", "ink")
    assert meaning_found(made, few, short=True) == ("Matched by meaning: too few", "faint")
    assert meaning_found(report(meaning="uncovered:haw"), None, short=True)[0] == (
        "Not matched by meaning: language not supported"
    )
    assert meaning_found(report(meaning="failed:out of memory"), None, short=True) == (
        "Not matched by meaning: model not opened",
        "danger",
    )
