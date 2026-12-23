"""What Storage deletes: only what a kind names, never through a link, never the user's own data, never another run's
live temporary files. Every test has its own data folder and its own temp folder."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from showrunner.app.ai import models as app_models
from showrunner.app.jobs.store import JobStore
from showrunner.app.settings.app_settings import AppSettings, save_settings
from showrunner.app.storage import usage
from showrunner.app.storage.files import TEMP_NAME, write_text_atomic
from showrunner.app.storage.paths import HOME_ENV_VAR, data_dir, models_dir, results_dir, tools_dir
from showrunner.app.storage.usage import Kind
from showrunner.tools.ai.models import APP_MODELS
from showrunner.tools.dependencies.install import INSTALLERS

windows = pytest.mark.skipif(os.name != "nt", reason="junctions and open files behave so on Windows only")
OLD = usage.STARTED - 3600


@pytest.fixture(autouse=True)
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    home, temp = tmp_path / "data", tmp_path / "temp"
    home.mkdir()
    temp.mkdir()
    monkeypatch.setenv(HOME_ENV_VAR, str(home))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    return SimpleNamespace(home=home, temp=temp, outside=tmp_path / "outside")


@pytest.fixture
def jobs() -> JobStore:
    return JobStore(data_dir() / "jobs.sqlite3")


def put(path: Path, size: int = 10, *, old: bool = True) -> Path:
    """A file written before this start of the app, or with `old=False` just now; its folder alike."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    if old:
        os.utime(path, (OLD, OLD))
        os.utime(path.parent, (OLD, OLD))
    return path


def never_cleared(folders: SimpleNamespace) -> list[Path]:
    """Files of the user's and of the app's that no Clear names."""
    home = folders.home
    return [
        put(home / "profiles" / "Mine.json"),
        put(home / "rules" / "mine.yaml"),
        put(home / "settings.json"),
        put(home / "theme.json"),
        put(home / "workspace.json"),
        put(home / "written.json"),
        put(home / "something_unknown.dat"),
        put(home / "tools" / "lapse" / "lapse.exe"),
        put(home / "tools" / ".remove"),
        put(home / "tools" / ".removing-ffmpeg" / "ffmpeg" / "ffmpeg.exe"),
        put(folders.outside / "Show Name (2020)" / "Show.Name.S01E01.mkv"),
        put(folders.outside / "Show Name (2020)" / "Show.Name.S01E01.tr.srt"),
    ]


def test_each_kind_is_measured_and_cleared_and_nothing_else(folders: SimpleNamespace, jobs: JobStore) -> None:
    kept = never_cleared(folders)
    named = {
        Kind.RESULTS: [
            put(results_dir() / "abc" / "speech.map", 100),
            put(results_dir() / "abc" / "speech.map.json", 5),
        ],
        Kind.INSTALLERS: [put(tools_dir() / INSTALLERS / "setup.exe", 70)],
        Kind.LEFTOVERS: [
            put(tools_dir() / ".install-ffmpeg-ab12" / "part.zip", 30),
            put(folders.temp / "showrunner-abc" / "frame.png", 40),
            put(folders.home / ".settings.json.k3j_9x0q.tmp", 3),
            put(folders.home / "profiles" / ".Mine.json.aaaaaaaa.tmp", 4),
        ],
        Kind.CACHE: [put(folders.home / "read_cache.json", 25)],
    }
    others = [
        put(folders.temp / "another-program" / "file", 1),
        put(folders.home / "notes.tmp", 1),  # not the name an atomic write leaves
        put(folders.home / ".settings.json.short.tmp", 1),
    ]
    found = usage.measure(jobs)
    assert [found.sizes[kind] for kind in named] == [105, 70, 77, 25]
    for kind, paths in named.items():
        cleared = usage.clear(kind, jobs)
        assert (cleared.freed, cleared.in_use) == (found.sizes[kind], 0)
        assert not any(path.exists() for path in paths), kind
    usage.clear(Kind.JOBS, jobs)
    for model in APP_MODELS:
        usage.remove_model(model)
    assert all(path.exists() for path in [*kept, *others])
    assert results_dir().is_dir()  # the folder itself stays


def test_an_atomic_write_cut_short_leaves_a_name_the_leftovers_know(
    folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    left: list[str] = []
    monkeypatch.setattr(os, "replace", lambda source, _target: left.append(Path(source).name))
    write_text_atomic(folders.home / "settings.json", "{}")
    assert TEMP_NAME.fullmatch(left[0])


def test_a_temporary_file_written_since_the_start_stays(folders: SimpleNamespace, jobs: JobStore) -> None:
    live = [
        put(folders.temp / "showrunner-live" / "audio.wav", old=False),
        put(folders.home / ".workspace.json.abcdefgh.tmp", old=False),
        put(tools_dir() / ".install-lapse-live" / "lapse.zip", old=False),
    ]
    # An old folder that is still written into counts as live.
    put(folders.temp / "showrunner-old" / "first")
    live.append(put(folders.temp / "showrunner-old" / "second", old=False))
    assert usage.measure(jobs).sizes[Kind.LEFTOVERS] == 0
    usage.clear(Kind.LEFTOVERS, jobs)
    assert all(path.exists() for path in live)


def test_a_data_folder_in_the_temp_folder_is_never_a_leftover(
    folders: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = folders.temp / "showrunner-home"
    settings = put(home / "settings.json")
    monkeypatch.setenv(HOME_ENV_VAR, str(home))
    usage.clear(Kind.LEFTOVERS, JobStore(folders.outside / "jobs.sqlite3"))
    assert settings.exists()


def junction(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


@windows
def test_a_junction_inside_a_cleared_folder_is_removed_and_not_followed(
    folders: SimpleNamespace, jobs: JobStore
) -> None:
    video = put(folders.outside / "library" / "video.mkv", 1000)
    junction(results_dir() / "abc" / "linked", video.parent)
    junction(folders.temp / "showrunner-linked", video.parent)
    assert usage.measure(jobs).sizes[Kind.RESULTS] == 0
    usage.clear(Kind.RESULTS, jobs)
    usage.clear(Kind.LEFTOVERS, jobs)
    assert video.exists()
    assert not os.path.lexists(results_dir() / "abc")


@windows
@pytest.mark.parametrize(
    ("kind", "linked", "inside"),
    [
        (Kind.RESULTS, "subtitles", "abc/speech.map"),
        (Kind.INSTALLERS, "tools/.installers", "setup.exe"),
        (Kind.INSTALLERS, "tools", ".installers/setup.exe"),
        (Kind.LEFTOVERS, "tools", ".install-ffmpeg-ab/part.zip"),
    ],
)
def test_a_cleared_folder_reached_through_a_link_is_left_alone(
    folders: SimpleNamespace, jobs: JobStore, kind: Kind, linked: str, inside: str
) -> None:
    file = put(folders.outside / "elsewhere" / inside)
    junction(folders.home / linked, folders.outside / "elsewhere")
    usage.clear(kind, jobs)
    assert file.exists()


@pytest.mark.skipif(os.name == "nt", reason="a symbolic link needs a right Windows does not give by default")
def test_a_symbolic_link_is_removed_and_not_followed(folders: SimpleNamespace, jobs: JobStore) -> None:
    video = put(folders.outside / "library" / "video.mkv")
    (results_dir() / "abc").mkdir(parents=True)
    (results_dir() / "abc" / "folder").symlink_to(video.parent)
    (results_dir() / "abc" / "file").symlink_to(video)
    usage.clear(Kind.RESULTS, jobs)
    assert video.exists()
    assert not os.path.lexists(results_dir() / "abc")


@windows
def test_a_file_in_use_is_counted_and_the_rest_goes(jobs: JobStore) -> None:
    held = put(results_dir() / "abc" / "held.srt", 50)
    other = put(results_dir() / "abc" / "other.srt", 20)
    last = put(results_dir() / "def" / "last.srt", 5)
    with held.open("rb"):
        cleared = usage.clear(Kind.RESULTS, jobs)
    assert (cleared.freed, cleared.in_use) == (25, 1)
    assert held.exists()
    assert not other.exists()
    assert not last.parent.exists()


def test_only_the_apps_models_are_listed_and_removed_with_their_parts(folders: SimpleNamespace, jobs: JobStore) -> None:
    own = put(models_dir() / "my-own-model.gguf", 9)
    elsewhere = put(folders.outside / "models" / APP_MODELS[0].file.name, 9)
    save_settings(AppSettings(llama_model_file=str(own)))
    whole = put(app_models.model_path(APP_MODELS[0]), 100)
    part = put(whole.with_name(whole.name + ".part"), 11)
    broken = put(models_dir() / (APP_MODELS[1].file.name + ".part"), 7)
    assert usage.measure(jobs).models == {APP_MODELS[0].id: 111, APP_MODELS[1].id: 7}
    assert usage.remove_model(APP_MODELS[0]).freed == 111
    assert not whole.exists()
    assert not part.exists()
    assert broken.exists()
    usage.remove_model(APP_MODELS[1])
    assert usage.measure(jobs).models == {}
    assert own.exists()
    assert elsewhere.exists()
