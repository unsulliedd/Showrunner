"""Clearing the records of ended jobs, and the keep time of the kept results."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from showrunner.app.jobs.hashing import stamp
from showrunner.app.jobs.results import ResultStore
from showrunner.app.jobs.store import SENT_BACK, JobStore, QueueMark, StepState
from showrunner.app.jobs.written import WrittenRecord
from showrunner.app.profiles.profile import Profile
from showrunner.app.settings.app_settings import AppSettings, load_settings, save_settings
from showrunner.app.storage.paths import settings_path


def job(
    store: JobStore,
    files: SimpleNamespace,
    profile: Profile,
    name: str,
    *states: StepState,
    mark: QueueMark | None = None,
    message: str = "",
) -> int:
    stage = files.FakeStage()
    items = [files.item(f"{name}{n}.mkv") for n in range(len(states))]
    steps = [(item, stamp(item.file.path), stage.plan(item, profile), "key") for item in items]
    made = store.create("key", {"key": profile}, steps)
    for position, state in enumerate(states):
        store.set_state(made, position, state, message)
    store.enqueue(made, name, [item.file.path for item in items])
    if mark is not None:
        store.set_mark(made, mark)
    return made


def test_only_the_records_of_ended_jobs_go(store: JobStore, files: SimpleNamespace, profile: Profile) -> None:
    done, held, pending, failed = StepState.DONE, StepState.HELD, StepState.PENDING, StepState.FAILED
    gone = [
        job(store, files, profile, "done", done, done),
        job(store, files, profile, "failed", done, failed),
        job(store, files, profile, "skipped", failed, StepState.SKIPPED, StepState.STALE),
        job(store, files, profile, "cancelled", done, StepState.RUNNING, pending, mark=QueueMark.CANCELLED),
        job(store, files, profile, "broke", pending, mark=QueueMark.FAILED),
    ]
    kept = [
        job(store, files, profile, "waiting", pending, pending),
        job(store, files, profile, "interrupted", done, pending),
        job(store, files, profile, "running", StepState.RUNNING),
        job(store, files, profile, "approval", done, held),
        job(store, files, profile, "again", pending, message=f"{SENT_BACK}: 2"),
        job(store, files, profile, "cancelled-held", held, pending, mark=QueueMark.CANCELLED),
    ]
    held_bytes = store.ended_size()
    assert held_bytes > 0
    assert store.clear_finished() == held_bytes
    assert [item.id for item in store.queued()] == kept
    for job_id in kept:
        assert store.load(job_id).steps  # still to run or resume
    for job_id in gone:
        with pytest.raises(KeyError):
            store.load(job_id)
    assert store.ended_size() == 0
    assert store.clear_finished() == 0


def test_the_table_of_finished_files_is_dropped_on_open(tmp_path: Path) -> None:
    path = tmp_path / "jobs.sqlite3"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE finished (content_hash TEXT, options_key TEXT)")
    connection.close()
    JobStore(path)
    connection = sqlite3.connect(path)
    assert connection.execute("SELECT name FROM sqlite_master WHERE name = 'finished'").fetchall() == []
    connection.close()


def folder(root: Path, days: float) -> Path:
    made = root / f"days{days}"
    made.mkdir(parents=True)
    then = time.time() - days * 86400
    os.utime(made, (then, then))
    return made


@pytest.fixture
def results(tmp_path: Path) -> ResultStore:
    return ResultStore(tmp_path / "results", WrittenRecord(tmp_path / "written.json"))


def test_the_keep_time_of_the_settings_is_followed(results: ResultStore) -> None:
    recent, old = folder(results.root, 20), folder(results.root, 40)
    save_settings(AppSettings(keep_days=30))
    results.prune()
    assert recent.exists()
    assert not old.exists()


def test_a_keep_time_of_0_keeps_results_and_still_drops_stale_written_entries(
    results: ResultStore, tmp_path: Path
) -> None:
    old = folder(results.root, 4000)
    written = tmp_path / "gone.srt"
    written.write_text("x", encoding="utf-8")
    results.written.add(written, stamp(written), "a/b")
    written.unlink()
    save_settings(AppSettings(keep_days=0))
    results.prune()
    assert old.exists()
    assert results.written.get(written) is None


@pytest.mark.parametrize("wrong", ['{"keep_days": -1}', '{"keep_days": "90"}', '{"keep_days": 90.5}',
                                   '{"keep_days": true}', '{"keep_days": null}', "[]", "not json"])  # fmt: skip
def test_a_wrong_keep_time_removes_nothing_even_after_another_setting_is_saved(
    results: ResultStore, wrong: str
) -> None:
    old = folder(results.root, 400)
    settings_path().parent.mkdir(parents=True, exist_ok=True)
    settings_path().write_text(wrong, encoding="utf-8")
    results.prune()
    save_settings(load_settings().value)  # as the window does when it closes
    results.prune()
    assert old.exists()
    assert json.loads(settings_path().read_text(encoding="utf-8"))["keep_days"] == 0
