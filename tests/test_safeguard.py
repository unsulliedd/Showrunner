"""The two lines that keep tests off the user's own data folder: the variable never leads there, not after an undone
monkeypatch nor once a test has ended; and moving, renaming or deleting anything in a guarded folder raises, on every
thread. Shown on a stand-in folder: nothing here is ever aimed at the real one."""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import platformdirs
import pytest

from showrunner.app.storage.paths import HOME_ENV_VAR, data_dir, tools_dir
from showrunner.tools import recycle as recycling


def temporary(path: Path) -> bool:
    return path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve())


@pytest.fixture(scope="module")
def outliving() -> Iterator[Callable[[], None]]:
    """A thread that a test starts and that asks for the data folder only once that test has been torn down: this
    fixture ends after the test's own."""
    ended, seen = threading.Event(), []

    def work() -> None:
        ended.wait(30)
        seen.append(data_dir())

    thread = threading.Thread(target=work)
    yield thread.start
    ended.set()
    thread.join()
    assert len(seen) == 1
    assert temporary(seen[0])
    assert temporary(data_dir())


def test_work_that_outlives_its_test_still_has_a_temporary_folder(
    outliving: Callable[[], None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(HOME_ENV_VAR, str(tmp_path))
    outliving()  # the check is in the fixture's end


def test_an_undone_monkeypatch_leaves_a_temporary_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv(HOME_ENV_VAR, str(tmp_path))
    monkeypatch.undo()
    assert data_dir() != tmp_path
    assert temporary(tools_dir())


def test_the_users_own_folder_is_the_guarded_one_whatever_the_variable_says(guarded: tuple[str, ...]) -> None:
    assert guarded == (platformdirs.user_data_dir("Showrunner", appauthor=False),)
    assert Path(guarded[0]) != data_dir()


@pytest.fixture
def real(tmp_path: Path, guard_folder: Callable[[Path], None], monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A stand-in for the user's folder, guarded, with a program in it; still whole at the end of every test."""
    folder = tmp_path / "real"
    program = folder / "tools" / "lapse"
    program.mkdir(parents=True)
    (program / "lapse.exe").write_bytes(b"x")
    guard_folder(folder)
    monkeypatch.undo()  # takes nothing of the guard away
    yield folder
    assert (program / "lapse.exe").read_bytes() == b"x"
    assert [p.name for p in folder.rglob("*")] == ["tools", "lapse", "lapse.exe"]


ACTIONS: dict[str, Callable[[Path, Path], object]] = {
    "rmtree": lambda program, _: shutil.rmtree(program),
    "rmtree, errors ignored": lambda program, _: shutil.rmtree(program, ignore_errors=True),
    "rename": lambda program, other: os.rename(program, other),
    "rename into it": lambda program, other: os.rename(other.parent / "outside", program.parent / "new"),
    "replace": lambda program, other: os.replace(program, other),
    "Path.rename": lambda program, other: program.rename(other),
    "move": lambda program, other: shutil.move(program, other),
    "unlink": lambda program, _: (program / "lapse.exe").unlink(),
    "the folder that holds it": lambda program, other: os.rename(program.parent.parent, other),
    "a path with dots": lambda program, _: shutil.rmtree(program.parent / "x" / ".." / "lapse"),
}


@pytest.mark.parametrize("name", ACTIONS)
@pytest.mark.parametrize("threaded", [False, True], ids=["here", "on a thread"])
def test_nothing_in_a_guarded_folder_moves_or_goes(real: Path, tmp_path: Path, name: str, threaded: bool) -> None:
    (tmp_path / "outside").mkdir()
    raised: list[str] = []

    def act() -> None:
        try:
            ACTIONS[name](real / "tools" / "lapse", tmp_path / "other")
        except Exception as error:
            raised.append(type(error).__name__)

    if threaded:
        thread = threading.Thread(target=act)
        thread.start()
        thread.join()
    else:
        act()
    assert raised == ["RealFolderError"]


@pytest.mark.skipif(os.name != "nt", reason="junctions and the Recycle Bin are Windows features")
def test_a_way_in_through_a_junction_and_the_shells_recycle_are_refused(
    real: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import _winapi

    _winapi.CreateJunction(str(real), str(tmp_path / "link"))
    with pytest.raises(Exception, match="refused in tests"):
        shutil.rmtree(tmp_path / "link" / "tools" / "lapse")
    monkeypatch.setattr(recycling, "_check", lambda path: None)
    (tmp_path / "first").mkdir()
    with pytest.raises(Exception, match="refused in tests"):
        recycling.recycle([tmp_path / "first", real / "tools" / "lapse"])  # every name in the list is looked at
    assert (tmp_path / "first").is_dir()


def test_a_folder_beside_it_is_not_guarded(real: Path, tmp_path: Path) -> None:
    (tmp_path / "really" / "tools").mkdir(parents=True)
    shutil.rmtree(tmp_path / "really")
    assert not (tmp_path / "really").exists()
