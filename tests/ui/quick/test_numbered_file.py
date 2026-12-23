"""What the views say about a new file written under a number, since an earlier run's file holds its name."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from showrunner.core.language import Language
from showrunner.core.media import MediaFile, MediaItem, SubtitleFile
from showrunner.core.track import Track, TrackKind, VideoProperties
from showrunner.stages.subtitles import Output, SubtitlesOptions, SyncEngine, plan_subtitles
from showrunner.stages.tracks import TracksOptions
from showrunner.ui.quick import jobs, preview

from .test_sync_text import _Preview


def numbered_plan():
    video = Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080))
    paired = SubtitleFile(Path("a.tr.srt"), Language("tur"))
    earlier = SubtitleFile(Path("a_cleaned.tr.srt"), Language("tur"))
    item = MediaItem(None, MediaFile(Path("a.mkv"), "matroska", tracks=(video,)), (paired, earlier))  # type: ignore[arg-type]
    options = SubtitlesOptions(sync=SyncEngine.FFSUBSYNC, output=Output.NEW_FILE)
    # The kept result differs from the earlier file, so the work is planned again.
    return plan_subtitles(
        item, options, TracksOptions(), syncs={SyncEngine.FFSUBSYNC: True}, kept_as=lambda plan, finished, path: False
    )


def test_the_file_list_and_review_say_the_name_is_taken_and_which_number_is_written() -> None:
    plan = numbered_plan()
    (finished,) = plan.finished
    assert preview.taken_note(plan, finished) == "a_cleaned.tr.srt exists: written as a_cleaned (2).tr.srt"
    sentences = [r["text"] for r in preview._subtitle_lines(_Preview(plan), False) if r["label"] == "Subtitle files"]
    assert sentences == ["Turkish: a_cleaned.tr.srt exists: written as a_cleaned (2).tr.srt."]


def test_the_apps_numbered_copy_is_shown_replaced_as_its_plain_file_is() -> None:
    plan = numbered_plan()
    plan = replace(plan, finished=tuple(replace(finished, overwrites=True) for finished in plan.finished))
    assert preview.taken_note(plan, plan.finished[0]) == ""
    sentences = [r["text"] for r in preview._subtitle_lines(_Preview(plan), False) if r["label"] == "Subtitle files"]
    assert sentences == ["Turkish: written beside the video as a_cleaned (2).tr.srt."]


def test_jobs_and_review_say_nothing_was_written_where_an_earlier_file_holds_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = numbered_plan()
    monkeypatch.setattr(jobs, "held_before", lambda work, finished: Path("a_cleaned.tr.srt"))
    assert jobs.beside_text(plan) == [
        "a_cleaned (2).tr.srt not written: a_cleaned.tr.srt already holds the same subtitle."
    ]
    monkeypatch.setattr(preview, "held_before", lambda work, finished: Path("a_cleaned.tr.srt"))
    sentences = [r["text"] for r in preview._subtitle_lines(_Preview(plan), False) if r["label"] == "Subtitle files"]
    assert sentences == ["Turkish: a_cleaned.tr.srt already holds this result, so no file is written beside the video."]
