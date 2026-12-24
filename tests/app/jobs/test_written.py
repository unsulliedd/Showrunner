"""The record of the subtitles the app wrote: its own files are known once their kept results are gone, a file changed
since is the user's, and nothing that goes wrong with the record stops a run."""

from __future__ import annotations

import json
import os
import shutil
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from showrunner.app.jobs import written as written_module
from showrunner.app.jobs.hashing import stamp
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.stages import RUNNERS, CleanupSets, PlanState, SubtitlesStage
from showrunner.app.jobs.written import WrittenRecord, record_at
from showrunner.app.profiles.profile import Profile
from showrunner.app.review.actions import save, save_new_file
from showrunner.app.settings.app_settings import AppSettings
from showrunner.app.storage.paths import written_path
from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.core.media import Episode, MediaFile, MediaItem, SubtitleFile
from showrunner.core.track import SubtitleProperties, Track, TrackKind, VideoProperties
from showrunner.stages.subtitles import (
    AiModels,
    Output,
    RuleSetUse,
    StepKind,
    SubtitlePlan,
    SubtitlesOptions,
    Translate,
    Wanted,
)
from showrunner.stages.subtitles.beside import partial_path
from showrunner.stages.subtitles.edits import Anchor, Edit
from showrunner.stages.subtitles.work import StepWork

from .test_subtitles import CLEANUP, ENGINES, Bin, beside, setup, texts  # noqa: F401

CLEANED = "Show Name - S01E01_cleaned.tr.srt"
NUMBERED = "Show Name - S01E01_cleaned (2).tr.srt"
THIRD = "Show Name - S01E01_cleaned (3).tr.srt"
EDIT = Edit((Anchor(1.0, 2.0, "MERHABA"),), (Cue(1.0, 2.0, "Merhaba!"),))
OTHER = Edit((Anchor(1.0, 2.0, "MERHABA"),), (Cue(1.0, 2.0, "Selam!"),))
HAND = Edit((Anchor(1.0, 2.0, "MERHABA"),), (Cue(1.0, 2.0, "Ellerim!"),))
NEW_FILE = beside(Output.NEW_FILE)


class Setup:
    """An episode whose cleaned Turkish subtitle was written beside it, scanned again."""

    def __init__(self, given: tuple[Any, ...], tmp_path: Path) -> None:
        self.item, _, self.engines, self.results = given
        self.bin = tmp_path / "bin"
        self.written = tmp_path / CLEANED
        assert self.apply(self.item).ok
        self.scanned = replace(self.item, subtitles=(*self.item.subtitles, SubtitleFile(self.written, Language("tur"))))

    def stage(self, edits: tuple[Edit, ...] = ()) -> SubtitlesStage:
        runners = dict.fromkeys(ENGINES, self.engines)
        return SubtitlesStage(
            self.results,
            runners,
            CLEANUP,
            recycle=Bin(self.bin),
            edits=lambda video, finished: (edits, frozenset(), ()),
        )

    def plan(self, edits: tuple[Edit, ...] = ()) -> SubtitlePlan:
        found = self.stage(edits).plan(self.scanned, NEW_FILE).plan
        assert isinstance(found, SubtitlePlan)
        return found

    def apply(self, item: MediaItem, edits: tuple[Edit, ...] = ()) -> Any:
        stage = self.stage(edits)
        return stage.apply(stage.plan(item, NEW_FILE), None)

    def scan(self) -> None:
        """The folder read again: every new file there, numbered or not."""
        files = sorted(self.written.parent.glob("*_cleaned*.tr.srt"))
        self.scanned = replace(
            self.item, subtitles=(*self.item.subtitles, *(SubtitleFile(p, Language("tur")) for p in files))
        )

    def forget(self) -> None:
        """The state before the record existed: the subtitle written and its result kept, with no entry."""
        self.results = ResultStore(self.results.root, WrittenRecord(self.bin.with_name("later.json")))


@pytest.fixture
def done(setup, tmp_path: Path) -> Setup:  # noqa: F811 (the fixture)
    return Setup(setup, tmp_path)


def entries() -> dict[str, Any]:
    return json.loads(written_path().read_text(encoding="utf-8"))["files"]


def age(results: ResultStore) -> None:
    for folder in results.root.iterdir():
        then = folder.stat().st_mtime - (AppSettings.keep_days + 1) * 86400
        os.utime(folder, (then, then))


def change(path: Path, text: str) -> None:
    write_cues(path, [Cue(1.0, 2.0, text)])


def test_a_written_subtitle_is_entered_with_its_stamp_and_result(done: Setup) -> None:
    (entry,) = entries().values()
    plan = done.stage().plan(done.item, NEW_FILE).plan
    made = done.results.final(plan, plan.finished[0]).relative_to(done.results.root).as_posix()
    assert (entry["path"], entry["made"], entry["again"]) == (str(done.written), made, False)
    assert list(entries()) == [str(done.written).casefold()]
    assert entry["stamp"]["content_hash"] == stamp(done.written).content_hash


def test_a_written_subtitle_whose_result_was_pruned_plans_nothing(done: Setup) -> None:
    age(done.results)
    done.results.prune()
    assert list(done.results.root.iterdir()) == []
    plan = done.plan()
    assert (plan.finished, [f.target for f in plan.written_earlier]) == ((), [done.written])
    # Read from disk by the app started again.
    done.results = ResultStore(done.results.root, WrittenRecord(written_path()))
    assert done.plan().finished == ()


def test_a_changed_plan_replaces_the_apps_file_under_its_own_name_once_its_result_is_gone(
    done: Setup, tmp_path: Path
) -> None:
    shutil.rmtree(done.results.root)
    (finished,) = done.plan((EDIT,)).finished
    assert (finished.target, finished.overwrites) == (done.written, True)
    assert done.apply(done.scanned, (EDIT,)).ok
    assert texts(done.written) == ["Merhaba!"]
    assert texts(done.bin / CLEANED) == ["MERHABA"]
    assert not (tmp_path / NUMBERED).exists()
    # The entry is of the new file, which the edited plan finds its own.
    shutil.rmtree(done.results.root)
    assert done.plan((EDIT,)).finished == ()


def test_a_file_changed_on_disk_is_the_users_and_its_entry_goes_at_the_next_prune(done: Setup, tmp_path: Path) -> None:
    shutil.rmtree(done.results.root)
    change(done.written, "by hand, and longer")
    (finished,) = done.plan((EDIT,)).finished
    assert (finished.target, finished.overwrites) == (tmp_path / NUMBERED, False)
    assert str(done.written).casefold() in entries()  # planning drops nothing
    assert done.apply(done.scanned, (EDIT,)).ok
    assert texts(done.written) == ["by hand, and longer"]
    assert texts(tmp_path / NUMBERED) == ["Merhaba!"]
    assert not done.bin.exists()
    done.results.prune()  # as every run does at its start
    assert list(entries()) == [str(tmp_path / NUMBERED).casefold()]


def test_the_same_size_and_time_with_other_content_is_the_users_file(done: Setup, tmp_path: Path) -> None:
    shutil.rmtree(done.results.root)
    before = done.written.stat()
    done.written.write_bytes(done.written.read_bytes().replace(b"MERHABA", b"MERHABE"))
    os.utime(done.written, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = done.written.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    (finished,) = done.plan().finished
    assert (finished.target, finished.overwrites) == (tmp_path / NUMBERED, False)


def test_a_file_whose_size_or_time_differ_is_not_hashed(done: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    change(done.written, "by hand, and longer")
    monkeypatch.setattr(written_module, "stamp", lambda path: pytest.fail("hashed"))
    assert done.results.written.own(done.written) is None


def test_a_file_changed_between_the_plan_and_the_write_stays(done: Setup) -> None:
    shutil.rmtree(done.results.root)
    stage = done.stage((EDIT,))
    plan = stage.plan(done.scanned, NEW_FILE)
    change(done.written, "by hand")
    result = stage.apply(plan, None)
    assert (result.ok, result.message.split(":")[0]) == (False, "beside-exists")
    assert texts(done.written) == ["by hand"]
    assert not done.bin.exists()


def test_a_file_changed_while_the_steps_run_stays(done: Setup) -> None:
    shutil.rmtree(done.results.root)
    stage = done.stage((EDIT,))
    plan = stage.plan(done.scanned, NEW_FILE)

    def cleaning(work: StepWork, cancel: threading.Event | None) -> None:
        done.engines(work, cancel)
        change(done.written, "by hand")

    result = replace(stage, runners={**stage.runners, StepKind.CLEAN: cleaning}).apply(plan, None)
    assert (result.ok, result.message.split(":")[0]) == (False, "beside-exists")
    assert texts(done.written) == ["by hand"]


def test_a_file_deleted_between_the_plan_and_the_write_is_written(done: Setup) -> None:
    shutil.rmtree(done.results.root)
    stage = done.stage((EDIT,))
    plan = stage.plan(done.scanned, NEW_FILE)
    done.written.unlink()
    assert stage.apply(plan, None).ok
    assert texts(done.written) == ["Merhaba!"]


def test_a_file_written_before_the_record_existed_is_entered_at_its_next_plan(done: Setup) -> None:
    done.forget()
    assert done.results.written.get(done.written) is None
    assert done.plan().finished == ()
    assert done.results.written.own(done.written) is not None
    shutil.rmtree(done.results.root)
    assert done.plan().finished == ()


def test_a_users_file_is_not_entered_by_a_plan(done: Setup) -> None:
    done.forget()
    change(done.written, "by hand")
    assert done.plan().finished != ()
    assert done.results.written.get(done.written) is None


def test_a_subtitle_cleaned_in_place_is_not_replaced_by_another_subtitles_new_file(
    setup,  # noqa: F811 (the fixture)
    tmp_path: Path,
) -> None:
    item, _, engines, results = setup
    users = tmp_path / CLEANED  # the user's own, whose name only looks like a new file's
    change(users, "benim")
    stage = SubtitlesStage(results, dict.fromkeys(ENGINES, engines), CLEANUP, recycle=Bin(tmp_path / "bin"))
    alone = replace(item, subtitles=(SubtitleFile(users, Language("tur")),))
    assert stage.apply(stage.plan(alone, beside(Output.REPLACE)), None).ok
    assert texts(users) == ["BENIM"]
    assert results.written.own(users) is not None
    both = replace(item, subtitles=(*item.subtitles, *alone.subtitles))
    (finished,) = stage.plan(both, NEW_FILE).plan.finished
    assert (finished.target, finished.overwrites) == (tmp_path / NUMBERED, False)


def test_a_replace_finished_after_a_stop_is_entered(setup, tmp_path: Path) -> None:  # noqa: F811 (the fixture)
    item, _, engines, results = setup
    stage = SubtitlesStage(results, dict.fromkeys(ENGINES, engines), CLEANUP, recycle=Bin(tmp_path / "bin"))
    plan = stage.plan(item, beside(Output.REPLACE))
    original = item.subtitles[0].path
    original.unlink()  # in the Recycle Bin when the run stopped, the checked copy beside it
    change(partial_path(original), "MERHABA")
    assert stage.apply(plan, None).ok
    assert results.written.own(original) is not None


def test_a_file_found_to_hold_the_result_is_entered(done: Setup, tmp_path: Path) -> None:
    done.forget()
    shutil.rmtree(done.results.root)
    (finished,) = done.plan().finished
    assert finished.target == tmp_path / NUMBERED
    assert done.apply(done.scanned).ok
    assert not (tmp_path / NUMBERED).exists()
    assert done.results.written.own(done.written) is not None


def test_a_marked_file_is_planned_and_applying_takes_the_mark_away(done: Setup) -> None:
    done.results.written.mark_again([done.written, done.item.subtitles[0].path])
    (finished,) = done.plan().finished
    assert (finished.target, finished.overwrites) == (done.written, True)
    assert list(entries()) == [str(done.written).casefold()]  # the user's file gets no entry
    assert done.apply(done.scanned).ok
    assert done.plan().finished == ()


def test_a_marked_file_changed_since_stays_the_users(done: Setup, tmp_path: Path) -> None:
    done.results.written.mark_again([done.written])
    change(done.written, "by hand")
    (finished,) = done.plan().finished
    assert (finished.target, finished.overwrites) == (tmp_path / NUMBERED, False)


def test_a_plan_over_unmarked_files_hashes_nothing_to_look_for_a_mark(
    done: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    hashed: list[Path] = []
    monkeypatch.setattr(written_module, "stamp", lambda path: hashed.append(path) or stamp(path))
    assert done.plan().finished == ()
    assert hashed == []
    done.results.written.mark_again([done.written])
    assert done.plan().finished != ()
    assert hashed == [done.written]


# The user's own file under the plain name


@pytest.fixture
def numbered(done: Setup, tmp_path: Path) -> Setup:
    """The plain file changed by hand, and the subtitle as edited written beside it under a number."""
    change(done.written, "by hand")
    assert done.apply(done.scanned, (EDIT,)).ok
    assert texts(tmp_path / NUMBERED) == ["Merhaba!"]
    done.scan()
    return done


@pytest.mark.parametrize("pruned", [False, True])
def test_changes_beside_the_users_file_keep_one_numbered_copy(numbered: Setup, tmp_path: Path, pruned: bool) -> None:
    copy = tmp_path / NUMBERED
    before = "Merhaba!"
    for number, (edits, text) in enumerate((((OTHER,), "Selam!"), ((), "MERHABA"), ((EDIT,), "Merhaba!"))):
        if pruned:
            shutil.rmtree(numbered.results.root)
        numbered.bin = tmp_path / f"bin{number}"
        (finished,) = numbered.plan(edits).finished
        assert (finished.target, finished.overwrites) == (copy, True)
        assert numbered.apply(numbered.scanned, edits).ok
        assert (texts(copy), texts(numbered.bin / NUMBERED)) == ([text], [before])
        assert numbered.plan(edits).finished == ()  # the same again writes nothing
        before = text
    assert texts(numbered.written) == ["by hand"]
    assert not (tmp_path / THIRD).exists()


def test_a_numbered_copy_the_user_changed_stays_and_the_next_number_is_kept(numbered: Setup, tmp_path: Path) -> None:
    change(tmp_path / NUMBERED, "by hand too")
    (finished,) = numbered.plan((OTHER,)).finished
    assert (finished.target, finished.overwrites) == (tmp_path / THIRD, False)
    assert numbered.apply(numbered.scanned, (OTHER,)).ok
    numbered.scan()
    assert numbered.apply(numbered.scanned, (EDIT,)).ok  # past the user's (2) to the app's (3)
    assert [texts(tmp_path / name) for name in (CLEANED, NUMBERED, THIRD)] == [
        ["by hand"],
        ["by hand too"],
        ["Merhaba!"],
    ]
    assert [path.name for path in numbered.bin.iterdir()] == [THIRD]


def test_a_numbered_copy_of_another_subtitle_is_never_replaced(numbered: Setup, tmp_path: Path) -> None:
    copy = tmp_path / NUMBERED
    numbered.results.written.add(copy, stamp(copy), "another-subtitle/result.srt")
    (finished,) = numbered.plan((OTHER,)).finished
    assert (finished.target, finished.overwrites) == (tmp_path / THIRD, False)
    # Found to hold this subtitle's result, which writes nothing and does not make it this subtitle's.
    shutil.rmtree(numbered.results.root)
    assert numbered.apply(numbered.scanned, (EDIT,)).ok
    assert not (tmp_path / THIRD).exists()
    (finished,) = numbered.plan((OTHER,)).finished
    assert (finished.target, finished.overwrites) == (tmp_path / THIRD, False)


def test_a_numbered_copy_with_no_entry_is_never_replaced(numbered: Setup, tmp_path: Path) -> None:
    change(tmp_path / NUMBERED, "MERHABA")  # as one of the kept results, but copied there by the user
    numbered.forget()
    (finished,) = numbered.plan((OTHER,)).finished
    assert (finished.target, finished.overwrites) == (tmp_path / THIRD, False)


def keeps_the_users_copy(done: Setup, tmp_path: Path, held: list[str]) -> None:
    """A changed plan writes (3) beside the user's (2) and plain file, and a further change replaces (3)."""
    for edits, target, text in (((OTHER,), False, "Selam!"), ((HAND,), True, "Ellerim!")):
        done.scan()
        (finished,) = done.plan(edits).finished
        assert (finished.target, finished.overwrites) == (tmp_path / THIRD, target)
        assert done.apply(done.scanned, edits).ok
        assert [texts(tmp_path / name) for name in (CLEANED, NUMBERED, THIRD)] == [["by hand"], held, [text]]
    assert [path.name for path in done.bin.iterdir()] == [THIRD]


@pytest.mark.parametrize("found", ["", "plan", "apply"])
def test_a_copy_saved_as_a_new_file_is_never_replaced(done: Setup, tmp_path: Path, found: str) -> None:
    plan = done.stage((EDIT,)).plan(done.item, NEW_FILE).plan
    change(done.written, "by hand")
    assert save_new_file(done.results, plan, plan.finished[0], (EDIT,)) == tmp_path / NUMBERED
    if found == "plan":
        done.scan()
        assert done.plan((EDIT,)).finished == ()
    elif found == "apply":  # the copy is not in the scan, so the plan names it as free
        assert [f.target for f in done.plan((EDIT,)).finished] == [tmp_path / NUMBERED]
        assert done.apply(done.scanned, (EDIT,)).ok
    assert done.results.written.get(tmp_path / NUMBERED) is None
    keeps_the_users_copy(done, tmp_path, ["Merhaba!"])


@pytest.mark.parametrize("pruned", [False, True])
def test_a_copy_the_user_made_of_the_apps_file_is_never_replaced(done: Setup, tmp_path: Path, pruned: bool) -> None:
    shutil.copy2(done.written, tmp_path / NUMBERED)
    change(done.written, "by hand")
    done.scan()
    assert done.plan().finished == ()  # held by the copy
    if pruned:  # the plan names (3), and Apply finds the copy
        shutil.rmtree(done.results.root)
        assert [f.target for f in done.plan().finished] == [tmp_path / THIRD]
        assert done.apply(done.scanned).ok
        assert not (tmp_path / THIRD).exists()
    assert done.results.written.get(tmp_path / NUMBERED) is None
    keeps_the_users_copy(done, tmp_path, ["MERHABA"])


def test_a_numbered_copy_changed_between_the_plan_and_the_write_stays(numbered: Setup, tmp_path: Path) -> None:
    stage = numbered.stage((OTHER,))
    plan = stage.plan(numbered.scanned, NEW_FILE)
    change(tmp_path / NUMBERED, "by hand too")
    result = stage.apply(plan, None)
    assert (result.ok, result.message.split(":")[0]) == (False, "beside-exists")
    assert texts(tmp_path / NUMBERED) == ["by hand too"]
    assert not numbered.bin.exists()


def test_copies_that_piled_up_are_left_and_the_first_is_replaced(numbered: Setup, tmp_path: Path) -> None:
    plan = numbered.stage((OTHER,)).plan(numbered.item, NEW_FILE).plan
    assert save_new_file(numbered.results, plan, plan.finished[0], (OTHER,)) == tmp_path / THIRD
    numbered.scan()
    assert numbered.plan((OTHER,)).finished == ()  # held by the second copy
    assert numbered.apply(numbered.scanned, ()).ok
    assert (texts(tmp_path / NUMBERED), texts(tmp_path / THIRD)) == (["MERHABA"], ["Selam!"])


def test_a_save_in_review_replaces_the_apps_numbered_copy(numbered: Setup, tmp_path: Path) -> None:
    plan = numbered.plan((OTHER,))
    (finished,) = plan.finished
    recycle = Bin(numbered.bin)
    assert save(numbered.results, plan, finished, (OTHER,), recycle) == tmp_path / NUMBERED
    assert texts(tmp_path / NUMBERED) == ["Selam!"]
    assert texts(numbered.bin / NUMBERED) == ["Merhaba!"]
    change(tmp_path / NUMBERED, "by hand too")
    assert save(numbered.results, plan, finished, (EDIT,), recycle) == tmp_path / THIRD
    assert [texts(tmp_path / name) for name in (CLEANED, NUMBERED)] == [["by hand"], ["by hand too"]]


# Made of no file beside the video

VIDEO = Track(0, TrackKind.VIDEO, "V_MPEGH/ISO/HEVC", video=VideoProperties(1920, 1080))
TEXT = Track(1, TrackKind.SUBTITLE, "S_TEXT/UTF8", Language("eng"), subtitle=SubtitleProperties())
PICTURE = Track(1, TrackKind.SUBTITLE, "S_HDMV/PGS", Language("eng"), subtitle=SubtitleProperties(text_based=False))


class Again:
    """The slow work, whose text is new each time it runs."""

    def __init__(self, tmp_path: Path, track: Track, options: SubtitlesOptions) -> None:
        video = tmp_path / "Show Name - S01E01.mkv"
        video.write_bytes(b"matroska")
        self.item = MediaItem(Episode("Show Name", 1, 1), MediaFile(video, "matroska", tracks=(VIDEO, track)))
        self.profile = Profile.defaults("Test").with_options("subtitles", options)
        self.results = ResultStore(tmp_path / "results")
        self.text = "first"
        runners = {StepKind.READ: self, StepKind.OCR: self, StepKind.TRANSLATE: self, StepKind.CLEAN: self}
        self.stage = SubtitlesStage(
            self.results,
            {**runners, StepKind.KEEP: RUNNERS[StepKind.KEEP]},
            CLEANUP if options.cleanup else CleanupSets(),
            ai=AiModels("sample:9b", ("sample:9b",)),
            recycle=Bin(tmp_path / "bin"),
        )

    def __call__(self, work: StepWork, cancel: threading.Event | None) -> None:
        write_cues(work.output, [Cue(1.0, 2.0, self.text)])

    def plan(self, *beside: SubtitleFile) -> Any:
        return self.stage.plan(replace(self.item, subtitles=beside), self.profile)


@pytest.mark.parametrize("output", [Output.NEW_FILE, Output.REPLACE])
@pytest.mark.parametrize("translate", [Translate.WHEN_MISSING, Translate.ALWAYS])
def test_a_marked_translation_is_made_and_replaced(tmp_path: Path, output: Output, translate: Translate) -> None:
    # The cleanup would work on the written translation as on any file beside the video.
    options = SubtitlesOptions(
        languages={"tr": Wanted.WANTED},
        output=output,
        translate=translate,
        cleanup={"Hearing impaired": RuleSetUse.USED},
    )
    given = Again(tmp_path, TEXT, options)
    plan = given.plan()
    (target,) = plan.plan.written
    assert given.stage.apply(plan, None).ok
    file = SubtitleFile(target, Language("tur"))
    assert all(f.source != "translation" for f in given.plan(file).plan.finished)
    given.results.written.mark_again([target])
    shutil.rmtree(given.results.root)
    given.text = "second"
    plan = given.plan(file)
    assert [(f.source, f.target, f.overwrites) for f in plan.plan.finished] == [("translation", target, True)]
    assert given.stage.apply(plan, None).ok
    assert texts(target) == ["second"]
    assert texts(tmp_path / "bin" / target.name) == ["first"]
    assert all(f.source != "translation" for f in given.plan(file).plan.finished)


def test_a_marked_kept_reference_is_read_and_replaced(tmp_path: Path) -> None:
    options = SubtitlesOptions(reference_settings={"text": "keep"}, output=Output.REPLACE)
    given = Again(tmp_path, PICTURE, options)
    assert given.stage.apply(given.plan(), None).ok
    file = SubtitleFile(tmp_path / "Show Name - S01E01.en.srt", Language("eng"))
    assert given.plan(file).state is PlanState.UNCHANGED
    given.results.written.mark_again([file.path])
    shutil.rmtree(given.results.root)
    given.text = "second"
    plan = given.plan(file)
    assert [(f.target, f.overwrites) for f in plan.plan.finished] == [(file.path, True)]
    assert given.stage.apply(plan, None).ok
    assert texts(file.path) == ["second"]
    assert given.plan(file).state is PlanState.UNCHANGED


def test_a_marked_subtitle_of_the_users_cleaned_in_place_is_never_translated_over(tmp_path: Path) -> None:
    options = SubtitlesOptions(
        languages={"tr": Wanted.WANTED}, output=Output.REPLACE, cleanup={"Hearing impaired": RuleSetUse.USED}
    )
    given = Again(tmp_path, TEXT, options)
    file = SubtitleFile(tmp_path / "Show Name - S01E01.tr.srt", Language("tur"))
    change(file.path, "benim")
    assert given.stage.apply(given.plan(file), None).ok
    given.results.written.mark_again([file.path])
    assert [f.source for f in given.plan(file).plan.finished] == ["paired"]


# Review


def test_a_save_in_review_enters_the_file(done: Setup, tmp_path: Path) -> None:
    plan = done.plan((EDIT,))
    (finished,) = plan.finished
    assert save(done.results, plan, finished, (EDIT,), Bin(done.bin)) == done.written
    entry = done.results.written.own(done.written)
    assert entry is not None
    assert (done.results.root / entry.made) == done.results.edited(plan, finished, (EDIT,))
    shutil.rmtree(done.results.root)
    assert done.plan((EDIT,)).finished == ()


def test_a_save_in_review_enters_a_first_file_and_a_numbered_one_but_no_new_one(done: Setup, tmp_path: Path) -> None:
    plan = done.stage().plan(done.item, NEW_FILE).plan
    (finished,) = plan.finished
    done.written.unlink()
    assert save(done.results, plan, finished, ()) == done.written
    assert done.results.written.own(done.written) is not None
    change(done.written, "by hand")
    assert save(done.results, plan, finished, ()) == tmp_path / NUMBERED
    assert done.results.written.own(tmp_path / NUMBERED) is not None
    third = save_new_file(done.results, plan, finished, ())
    assert done.results.written.get(third) is None
    assert texts(done.written) == ["by hand"]


# The file of the record


@pytest.mark.parametrize("content", [b"{ torn", b"\xff\xfe\x00", b"[]", b'{"format": 1, "files": []}'])
def test_a_damaged_record_costs_no_file_and_starts_again(done: Setup, tmp_path: Path, content: bytes) -> None:
    written_path().write_bytes(content)
    done.results = ResultStore(done.results.root, WrittenRecord(written_path()))
    shutil.rmtree(done.results.root)
    (finished,) = done.plan((EDIT,)).finished
    assert (finished.target, finished.overwrites) == (tmp_path / NUMBERED, False)
    assert done.apply(done.scanned, (EDIT,)).ok
    assert texts(done.written) == ["MERHABA"]
    assert list(entries()) == [str(tmp_path / NUMBERED).casefold()]


def test_a_damaged_entry_costs_only_its_own_file(done: Setup) -> None:
    data = json.loads(written_path().read_text(encoding="utf-8"))
    data["files"] |= {
        "a": {"path": 3},
        "b": None,
        "c": {"path": "c", "stamp": {"size": 1}, "made": "x", "again": False},
    }
    written_path().write_text(json.dumps(data), encoding="utf-8")
    assert WrittenRecord(written_path()).own(done.written) is not None


def test_a_record_of_a_newer_version_is_not_read_and_not_written_over(done: Setup) -> None:
    newer = json.dumps({"format": 2, "files": entries()})
    written_path().write_text(newer, encoding="utf-8")
    record = WrittenRecord(written_path())
    assert record.own(done.written) is None
    record.add(done.written, stamp(done.written), "a/b.srt")
    assert record.own(done.written) is not None  # known until the app closes
    assert written_path().read_text(encoding="utf-8") == newer


def test_a_record_that_cannot_be_read_now_is_not_written_over(done: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    before = written_path().read_bytes()
    record = WrittenRecord(written_path())
    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError("held")))
        assert record.own(done.written) is None
    record.add(done.written, stamp(done.written), "a/b.srt")
    assert written_path().read_bytes() == before


def test_a_record_that_cannot_be_saved_fails_no_apply(setup, tmp_path: Path, monkeypatch) -> None:  # noqa: F811 (the fixture)
    def refuse(path: Path, data: object) -> None:
        raise PermissionError("no room")

    monkeypatch.setattr(written_module, "write_json_atomic", refuse)
    done = Setup(setup, tmp_path)
    assert texts(done.written) == ["MERHABA"]
    assert not written_path().exists()
    assert done.results.written.own(done.written) is not None


@pytest.mark.skipif(os.name != "nt", reason="a drive letter is a folder name off Windows")
def test_entries_on_a_drive_that_is_not_there_are_kept(done: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    record = done.results.written
    away = Path("Q:/Show Name/Show Name - S01E01.tr.srt")
    gone = done.written.with_name("gone.tr.srt")
    for path in (away, gone):
        record.add(path, stamp(done.written), "a/b.srt")
    exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda path, **kwargs: path.drive != "Q:" and exists(path, **kwargs))
    record.prune()
    assert record.get(away) is not None
    assert record.get(gone) is None
    assert record.get(done.written) is not None


def test_a_name_whose_folded_form_opens_no_file_is_not_dropped(tmp_path: Path) -> None:
    path = tmp_path / "İyi Straße.tr.srt"
    change(path, "a")
    record = WrittenRecord(tmp_path / "written.json")
    record.add(path, stamp(path), "a/b.srt")
    record.prune()
    assert WrittenRecord(tmp_path / "written.json").own(path) is not None


def test_two_threads_share_one_record_and_lose_no_entry(tmp_path: Path) -> None:
    place = tmp_path / "written.json"
    paths = [tmp_path / f"{n}.srt" for n in range(40)]
    for path in paths:
        change(path, path.stem)
    failed: list[Exception] = []

    def work(mine: list[Path]) -> None:
        try:
            for path in mine:
                record_at(place).add(path, stamp(path), "a/b.srt")
                record_at(place).prune()
                record_at(place).mark_again([path])
                assert record_at(place).own(path) is not None
        except Exception as error:
            failed.append(error)

    threads = [threading.Thread(target=work, args=(paths[n::2],)) for n in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failed == []
    stored = WrittenRecord(place)
    assert all((entry := stored.own(path)) is not None and entry.again for path in paths)


def test_result_stores_made_anew_share_the_record(done: Setup) -> None:
    other = ResultStore(done.results.root)
    assert other.written is done.results.written
    assert (other, repr(other)) == (done.results, repr(done.results))
    assert read_cues(done.written) != []
