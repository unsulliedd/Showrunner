"""Work again from scratch: the results of a place go and the app's own subtitles are written again by the next Apply;
the user's files, and the results of files outside the place, stay."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from showrunner.app.jobs import results as results_module
from showrunner.app.jobs.fresh import Forgotten, Found, find, forget, holding
from showrunner.app.jobs.hashing import stamp
from showrunner.app.jobs.stages import PlanState, SubtitlesStage
from showrunner.app.jobs.store import QueuedJob, QueueMark, StepState
from showrunner.app.profiles.profile import Profile
from showrunner.app.review.actions import save_new_file
from showrunner.core.cue import read_cues
from showrunner.core.language import Language
from showrunner.core.media import MediaItem, SubtitleFile
from showrunner.stages.subtitles import Output, RuleSetUse, StepKind, SubtitlesOptions, SyncEngine, Translate, Wanted

from .test_subtitles import beside, setup, texts  # noqa: F401
from .test_written import (
    CLEANED,
    EDIT,
    NEW_FILE,
    NUMBERED,
    PICTURE,
    TEXT,
    THIRD,
    Again,
    Setup,
    change,
    done,  # noqa: F401
    numbered,  # noqa: F401
)


def look(
    stage: SubtitlesStage, item: MediaItem, profile: Profile = NEW_FILE, others: Sequence[MediaItem] = ()
) -> Found:
    return find([item], {item.file.path: profile}, [stage], others, threading.Event())


def scratch(done: Setup, edits: tuple[Any, ...] = (), others: Sequence[MediaItem] = ()) -> Forgotten:  # noqa: F811
    stage = done.stage(edits)
    return forget([stage], look(stage, done.scanned, others=others))


def folders(done: Setup) -> list[Path]:  # noqa: F811
    return sorted(done.results.root.iterdir()) if done.results.root.is_dir() else []


def copy_of(item: MediaItem, folder: Path) -> MediaItem:
    """The video and its subtitles copied to another folder, times included."""
    folder.mkdir()

    def copied(path: Path) -> Path:
        return Path(shutil.copy2(path, folder / path.name))

    subtitles = tuple(replace(s, path=copied(s.path)) for s in item.subtitles)
    return replace(item, file=replace(item.file, path=copied(item.file.path)), subtitles=subtitles)


# What the next Apply does


def test_everything_is_made_and_written_again(done: Setup) -> None:  # noqa: F811
    stage = done.stage()
    found = look(stage, done.scanned)
    assert (found.files, len(found.written), found.anything) == (1, 1, True)
    assert found.size == sum(p.stat().st_size for p in done.results.root.rglob("*") if p.is_file())
    assert folders(done) != []  # finding changes nothing
    assert done.plan().finished == ()
    before, ran = done.written.read_bytes(), done.engines.ran[StepKind.CLEAN]
    assert forget([stage], found) == Forgotten(found.size, 0, 1)
    assert (folders(done), done.written.read_bytes()) == ([], before)
    (finished,) = done.plan().finished
    assert (finished.target, finished.overwrites) == (done.written, True)
    done.engines.ran.clear()
    assert done.apply(done.scanned).ok
    assert done.engines.ran[StepKind.CLEAN] == ran
    assert done.plan().finished == ()


def test_the_old_subtitle_goes_to_the_recycle_bin_when_the_new_one_is_written(done: Setup) -> None:  # noqa: F811
    scratch(done)
    clean = done.engines.__call__

    def otherwise(work: Any, cancel: Any) -> None:
        clean(work, cancel)
        if work.step.kind is StepKind.CLEAN:
            change(work.output, "better")

    stage = replace(done.stage(), runners=dict.fromkeys(done.stage().runners, otherwise))
    assert not done.bin.exists()
    assert stage.apply(stage.plan(done.scanned, NEW_FILE), None).ok
    assert (texts(done.written), texts(done.bin / CLEANED)) == (["better"], ["MERHABA"])


def test_nothing_is_kept_for_a_file_never_worked_on_nor_a_second_time(done: Setup) -> None:  # noqa: F811
    scratch(done)
    again = look(done.stage(), done.scanned)
    assert (again.anything, again.folders, len(again.written)) == (False, frozenset(), 1)
    untouched = replace(done.item, subtitles=())
    assert look(done.stage(), untouched) == Found()


def test_a_cancelled_look_finds_nothing(done: Setup) -> None:  # noqa: F811
    stop = threading.Event()
    stop.set()
    assert find([done.scanned], {done.scanned.file.path: NEW_FILE}, [done.stage()], (), stop) == Found()


def test_a_stop_between_marking_and_dropping_is_harmless(done: Setup, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    def stopped(*_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(type(done.results), "drop", stopped)
    with pytest.raises(KeyboardInterrupt):
        scratch(done)
    assert len(done.plan().finished) == 1
    assert done.apply(done.scanned).ok  # from the results still kept, so the same text
    assert (texts(done.written), done.bin.exists(), done.plan().finished) == (["MERHABA"], False, ())


def test_the_results_of_earlier_settings_go_too(done: Setup) -> None:  # noqa: F811
    left = {folder for folder in folders(done)}
    now = replace(done.stage(), cleanup=type(done.stage().cleanup)())  # the plan names other folders now
    assert left <= look(now, done.scanned).folders


def test_a_file_written_before_the_record_existed_is_entered_and_marked(done: Setup) -> None:  # noqa: F811
    done.forget()
    assert scratch(done).marked == 1
    assert [f.target for f in done.plan().finished] == [done.written]


@pytest.mark.parametrize("translate", [Translate.WHEN_MISSING, Translate.ALWAYS])
def test_a_translation_is_made_again(tmp_path: Path, translate: Translate) -> None:
    options = SubtitlesOptions(
        languages={"tr": Wanted.WANTED},
        output=Output.NEW_FILE,
        translate=translate,
        cleanup={"Hearing impaired": RuleSetUse.USED},
    )
    given = Again(tmp_path, TEXT, options)
    plan = given.plan()
    (target,) = plan.plan.written
    assert given.stage.apply(plan, None).ok
    item = replace(given.item, subtitles=(SubtitleFile(target, Language("tur")),))
    assert forget([given.stage], look(given.stage, item, given.profile)).marked == 1
    assert list(given.results.root.iterdir()) == []
    given.text = "second"
    assert given.stage.apply(given.stage.plan(item, given.profile), None).ok
    assert (texts(target), texts(tmp_path / "bin" / target.name)) == (["second"], ["first"])


def test_a_translation_that_cannot_be_made_now_is_not_marked(tmp_path: Path) -> None:
    options = SubtitlesOptions(languages={"tr": Wanted.WANTED}, output=Output.NEW_FILE)
    given = Again(tmp_path, TEXT, options)
    plan = given.plan()
    (target,) = plan.plan.written
    assert given.stage.apply(plan, None).ok
    item = replace(given.item, subtitles=(SubtitleFile(target, Language("tur")),))
    unable = replace(given.stage, ai=None)
    found = look(unable, item, given.profile)
    assert (found.written, bool(found.folders)) == ((), True)
    forget([unable], found)
    assert unable.plan(item, given.profile).state is PlanState.UNCHANGED


def test_a_kept_reference_is_read_again(tmp_path: Path) -> None:
    given = Again(tmp_path, PICTURE, SubtitlesOptions(reference_settings={"text": "keep"}, output=Output.REPLACE))
    assert given.stage.apply(given.plan(), None).ok
    path = tmp_path / "Show Name - S01E01.en.srt"
    item = replace(given.item, subtitles=(SubtitleFile(path, Language("eng")),))
    assert forget([given.stage], look(given.stage, item, given.profile)).marked == 1
    given.text = "second"
    assert given.stage.apply(given.stage.plan(item, given.profile), None).ok
    assert texts(path) == ["second"]


# The user's files


def test_a_subtitle_of_the_users_is_never_marked(done: Setup) -> None:  # noqa: F811
    change(done.written, "by hand")
    original = done.item.subtitles[0].path.read_bytes()
    assert scratch(done).marked == 0
    assert done.apply(done.scanned).ok
    assert texts(done.written) == ["by hand"]
    assert done.item.subtitles[0].path.read_bytes() == original


def test_one_changed_between_the_question_and_the_answer_is_not_marked(done: Setup) -> None:  # noqa: F811
    stage = done.stage()
    found = look(stage, done.scanned)
    change(done.written, "by hand")
    assert forget([stage], found).marked == 0


@pytest.mark.parametrize("copied", [False, True])
def test_a_numbered_copy_of_the_users_is_never_marked(done: Setup, tmp_path: Path, copied: bool) -> None:  # noqa: F811
    copy = tmp_path / NUMBERED
    if copied:
        shutil.copy2(done.written, copy)
    else:
        plan = done.stage().plan(done.item, NEW_FILE).plan
        assert save_new_file(done.results, plan, plan.finished[0], ()) == copy
    change(done.written, "by hand")
    done.scan()
    before = copy.read_bytes()
    assert scratch(done).marked == 0
    assert done.apply(done.scanned).ok
    assert (texts(done.written), copy.read_bytes()) == (["by hand"], before)
    assert not done.bin.exists()


def test_a_subtitle_made_of_another_one_is_never_marked(done: Setup) -> None:  # noqa: F811
    done.results.written.add(done.written, stamp(done.written), "another-subtitle/result.srt")
    assert scratch(done).marked == 0


def test_a_users_subtitle_cleaned_in_place_is_not_marked(done: Setup, tmp_path: Path) -> None:  # noqa: F811
    profile = beside(Output.REPLACE)
    stage = done.stage()
    assert stage.apply(stage.plan(done.item, profile), None).ok
    found = look(stage, done.item, profile)
    assert (found.written, bool(found.folders)) == ((), True)


def test_the_apps_numbered_copy_is_written_again_beside_the_users_plain_file(
    numbered: Setup,  # noqa: F811
    tmp_path: Path,
) -> None:
    copy = tmp_path / NUMBERED
    assert numbered.plan((EDIT,)).finished == ()
    assert scratch(numbered, (EDIT,)).marked == 1
    (finished,) = numbered.plan((EDIT,)).finished
    assert (finished.target, finished.overwrites) == (copy, True)
    assert numbered.apply(numbered.scanned, (EDIT,)).ok
    assert (texts(numbered.written), texts(copy)) == (["by hand"], ["Merhaba!"])
    assert not (tmp_path / THIRD).exists()
    assert numbered.plan((EDIT,)).finished == ()


def test_a_marked_copy_is_written_again_where_the_plain_file_reads_as_the_result(
    numbered: Setup,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The results stay (a stop before the drop), so the user's plain file would count as the work done."""
    numbered.results.written.mark_again([tmp_path / NUMBERED])
    change(numbered.written, "Merhaba!")
    (finished,) = numbered.plan((EDIT,)).finished
    assert (finished.target, finished.overwrites) == (tmp_path / NUMBERED, True)
    assert numbered.apply(numbered.scanned, (EDIT,)).ok
    assert numbered.plan((EDIT,)).finished == ()


# A mark with nothing to write


def test_the_mark_goes_where_the_new_result_is_the_paired_original(done: Setup) -> None:  # noqa: F811
    scratch(done)

    def nothing_to_do(work: Any, cancel: Any) -> None:
        shutil.copyfile(work.source, work.output)

    stage = replace(done.stage(), runners=dict.fromkeys(done.stage().runners, nothing_to_do))
    assert stage.apply(stage.plan(done.scanned, NEW_FILE), None).ok
    assert texts(done.written) == ["MERHABA"]
    assert not done.bin.exists()
    entry = done.results.written.get(done.written)
    assert entry is not None
    assert not entry.again
    assert stage.plan(done.scanned, NEW_FILE).state is PlanState.UNCHANGED


# What changed since


def test_a_marked_file_whose_video_changed_since_is_written_again(done: Setup) -> None:  # noqa: F811
    scratch(done)
    done.item.file.path.write_bytes(b"another matroska")
    assert [f.target for f in done.plan().finished] == [done.written]
    assert done.apply(done.scanned).ok
    assert done.plan().finished == ()


def test_a_marked_file_is_written_again_with_the_options_as_they_are_then(done: Setup) -> None:  # noqa: F811
    scratch(done)
    options = NEW_FILE.for_stage("subtitles")
    profile = NEW_FILE.with_options("subtitles", replace(options, sync=SyncEngine.FFSUBSYNC))
    stage = done.stage()
    (finished,) = stage.plan(done.scanned, profile).plan.finished
    assert (finished.target, finished.overwrites) == (done.written, True)
    assert stage.apply(stage.plan(done.scanned, profile), None).ok
    assert [cue.start for cue in read_cues(done.written)] == [2.0]
    assert stage.plan(done.scanned, profile).plan.finished == ()


def test_a_mark_waits_while_the_output_goes_into_the_video(done: Setup) -> None:  # noqa: F811
    scratch(done)
    before = done.written.read_bytes()
    stage = done.stage()
    into = beside(Output.VIDEO)
    assert look(stage, done.scanned, into).written == ()
    assert stage.apply(stage.plan(done.scanned, into), None).ok
    assert done.written.read_bytes() == before
    assert [f.target for f in done.plan().finished] == [done.written]


# The results of others


def test_a_copy_of_the_files_outside_the_place_keeps_its_results(done: Setup, tmp_path: Path) -> None:  # noqa: F811
    twin = copy_of(done.item, tmp_path / "twin")
    before = set(folders(done))
    assert done.apply(twin).ok
    theirs = set(folders(done)) - before
    assert theirs
    assert look(done.stage(), done.scanned).folders >= theirs  # not known to be another file's
    scratch(done, others=[twin])
    assert set(folders(done)) == theirs
    twin_written = tmp_path / "twin" / CLEANED
    scanned = replace(twin, subtitles=(*twin.subtitles, SubtitleFile(twin_written, Language("tur"))))
    assert done.stage().plan(scanned, NEW_FILE).plan.finished == ()


def test_a_subtitle_paired_with_two_videos_keeps_the_others_results(done: Setup, tmp_path: Path) -> None:  # noqa: F811
    video = tmp_path / "Show Name - S01E02.mkv"
    video.write_bytes(b"another matroska")
    other = replace(done.item, file=replace(done.item.file, path=video))
    before = set(folders(done))
    assert done.apply(other).ok
    theirs = set(folders(done)) - before
    assert theirs
    scratch(done, others=[other])
    assert set(folders(done)) == theirs


# Deleting


def link(at: Path, to: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(at), str(to)], check=True, capture_output=True)


@pytest.mark.skipif(os.name != "nt", reason="a junction exists on Windows only")
def test_a_junction_is_never_followed(done: Setup, tmp_path: Path) -> None:  # noqa: F811
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "theirs.srt").write_text("theirs", encoding="utf-8")
    folder = folders(done)[0]
    link(folder / "inside", outside)
    link(done.results.root / "linked", outside)
    link(done.results.root / ".dropped", outside)
    scratch(done)
    assert [p.name for p in outside.iterdir()] == ["theirs.srt"]
    assert [p.name for p in folders(done)] == ["linked"]


@pytest.mark.skipif(os.name != "nt", reason="a junction exists on Windows only")
def test_a_results_folder_that_is_a_junction_is_left(done: Setup, tmp_path: Path) -> None:  # noqa: F811
    real = tmp_path / "real"
    done.results.root.rename(real)
    link(done.results.root, real)
    kept = sorted(real.rglob("*"))
    assert look(done.stage(), done.scanned).folders == frozenset()
    done.results.drop([done.results.root / path.name for path in real.iterdir()])
    assert sorted(real.rglob("*")) == kept


def test_only_a_folder_of_the_results_is_dropped(done: Setup, tmp_path: Path) -> None:  # noqa: F811
    done.results.drop([tmp_path, done.item.file.path, done.results.root])
    assert done.item.file.path.exists()
    assert folders(done) != []


@pytest.mark.skipif(os.name != "nt", reason="an open file blocks a move on Windows only")
def test_a_folder_in_use_stays_whole_and_is_counted(done: Setup, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(results_module, "_RETRY_SECONDS", 0)
    folder = folders(done)[0]
    kept = sorted(p.name for p in folder.iterdir())
    with next(folder.glob("*.srt")).open("rb"):
        gone = scratch(done)
    assert gone.in_use == 1
    assert folder in folders(done)
    assert sorted(p.name for p in folder.iterdir()) == kept
    assert scratch(done).in_use == 0
    assert folders(done) == []


def test_a_folder_that_goes_only_in_part_leaves_nothing_to_reuse(
    done: Setup,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unlink = Path.unlink

    def held(path: Path, *args: Any, **kwargs: Any) -> None:
        if path.suffix == ".srt" and done.results.root in path.parents:
            raise PermissionError("in use")
        unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", held)
    assert scratch(done).in_use > 0
    monkeypatch.undo()
    assert [p.name for p in folders(done)] == [".dropped"]
    done.engines.ran.clear()
    assert done.apply(done.scanned).ok
    assert done.engines.ran[StepKind.CLEAN] == 1
    assert ".dropped" not in {p.parent.name for p in look(done.stage(), done.scanned).folders}


# The queue


def queued(states: tuple[StepState, ...], paths: tuple[Path, ...], mark: QueueMark) -> QueuedJob:
    return QueuedJob(1, "Season 1", paths, mark, "", states)


@pytest.mark.parametrize(
    ("states", "mark", "running", "holds"),
    [
        ((StepState.PENDING,), QueueMark.QUEUED, None, True),
        ((StepState.PENDING,), QueueMark.QUEUED, 1, True),
        ((StepState.DONE, StepState.PENDING), QueueMark.QUEUED, None, True),
        ((StepState.HELD,), QueueMark.QUEUED, None, True),
        ((StepState.FAILED,), QueueMark.QUEUED, None, True),
        ((StepState.PENDING,), QueueMark.CANCELLED, None, True),
        ((StepState.DONE,), QueueMark.QUEUED, None, False),
        ((StepState.STALE,), QueueMark.QUEUED, None, False),
    ],
)
def test_an_unfinished_queue_item_holds_its_files(
    states: tuple[StepState, ...], mark: QueueMark, running: int | None, holds: bool
) -> None:
    first, second, third = Path("a.mkv"), Path("b.mkv"), Path("c.mkv")
    item = queued(states, (second, third), mark)
    assert holding([item], [first, second, third], running) == (second if holds else None)
    assert holding([item], [first], running) is None
