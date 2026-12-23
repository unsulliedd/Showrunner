"""A program's folder removed from the tools folder: held aside in one rename (which fails while a file inside is open),
then to a stand-in Recycle Bin; the list for the next start trusts nothing it holds; a holding folder left behind goes
back to its place; nothing is deleted for good without being asked."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

import pytest

from showrunner.tools.dependencies import remove
from showrunner.tools.dependencies.detect import detect
from showrunner.tools.dependencies.install import _staging
from showrunner.tools.dependencies.remove import REMOVE_LIST, Refused
from showrunner.tools.dependencies.specs import SPEC_BY_ID
from showrunner.tools.recycle import RecycleRefusedError

KNOWN = SPEC_BY_ID
windows = pytest.mark.skipif(os.name != "nt", reason="open files and junctions as Windows has them")


class Bin:
    """Stands in for the Recycle Bin: takes what it is given (moving it into a folder of its own), or refuses."""

    def __init__(self, place: Path, refuse: str = "") -> None:
        self.place = place
        self.refuse = refuse
        self.taken: list[str] = []

    def __call__(self, paths: Sequence[Path]) -> None:
        if self.refuse:
            raise RecycleRefusedError(self.refuse)
        self.place.mkdir(exist_ok=True)
        for path in paths:
            os.rename(path, self.place / path.name)
            self.taken.append(path.name)


def program(tools: Path, spec_id: str = "llama_cpp") -> Path:
    folder = tools / spec_id
    (folder / "bin").mkdir(parents=True)
    (folder / "llama-server.exe").write_bytes(b"x" * 1000)
    (folder / "bin" / "ggml.dll").write_bytes(b"x" * 500)
    return folder


def test_a_held_folder_goes_to_the_bin_under_its_own_name(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    program(tools)
    assert remove.size(tools, "llama_cpp") == 1500
    held = remove.hold(tools, "llama_cpp")
    assert held == tools / ".removing-llama_cpp" / "llama_cpp"
    assert not (tools / "llama_cpp").exists()
    assert remove.size(tools, "llama_cpp") == 1500  # sized where it is held
    recycle = Bin(tmp_path / "bin")
    remove.recycle_held(tools, "llama_cpp", recycle)
    assert recycle.taken == ["llama_cpp"]
    assert list(tools.iterdir()) == []


@windows
def test_a_folder_with_an_open_file_cannot_be_held_and_nothing_moves(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    folder = program(tools)
    with (folder / "bin" / "ggml.dll").open("rb"):
        assert remove.hold(tools, "llama_cpp") is None
    assert (folder / "llama-server.exe").is_file()
    assert not (tools / ".removing-llama_cpp").exists()


@windows
def test_a_junction_is_never_held_recycled_or_deleted(tmp_path: Path) -> None:
    import _winapi

    tools = tmp_path / "tools"
    tools.mkdir()
    elsewhere = program(tmp_path / "elsewhere")
    _winapi.CreateJunction(str(elsewhere), str(tools / "llama_cpp"))
    assert remove.own_folder(tools, "llama_cpp") is None
    assert remove.hold(tools, "llama_cpp") is None
    (tools / REMOVE_LIST).write_text("llama_cpp\n", encoding="utf-8")
    recycle = Bin(tmp_path / "bin")
    assert remove.finish(tools, KNOWN, recycle) == {}
    assert recycle.taken == []
    assert (elsewhere / "llama-server.exe").is_file()


def test_the_list_keeps_only_known_ids_and_a_damaged_one_counts_as_empty(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / REMOVE_LIST).write_text("ffmpeg\n..\\..\\Windows\nC:\\Users\nffmpeg\n\nnot_a_program\nalass\n", "utf-8")
    assert remove.pending(tools, KNOWN) == ["ffmpeg", "alass"]
    (tools / REMOVE_LIST).write_bytes(b"\xff\xfe\x00broken")
    assert remove.pending(tools, KNOWN) == []
    remove.add_pending(tools, "lapse", KNOWN)
    assert remove.pending(tools, KNOWN) == ["lapse"]
    remove.drop_pending(tools, "lapse", KNOWN)
    assert not (tools / REMOVE_LIST).exists()


def test_an_unknown_name_on_the_list_or_a_folder_outside_is_never_touched(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    outside = program(tmp_path, "keep_me")
    (tools / ".removing-keep_me").mkdir()
    (tools / REMOVE_LIST).write_text(f"keep_me\n{outside}\n../keep_me\n", encoding="utf-8")
    recycle = Bin(tmp_path / "bin")
    assert remove.finish(tools, KNOWN, recycle) == {}
    assert recycle.taken == []
    assert outside.is_dir()
    assert (tools / ".removing-keep_me").is_dir()  # not a known program's holder: left alone


def test_the_start_removes_what_waits_and_keeps_what_is_still_in_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = tmp_path / "tools"
    program(tools, "ffmpeg")
    program(tools, "alass")
    remove.add_pending(tools, "ffmpeg", KNOWN)
    remove.add_pending(tools, "alass", KNOWN)
    remove.add_pending(tools, "lapse", KNOWN)  # its folder is gone already
    recycle = Bin(tmp_path / "bin")
    real_hold = remove.hold
    in_use = {"alass"}

    def hold(tools_dir: Path, spec_id: str) -> Path | None:
        return None if spec_id in in_use else real_hold(tools_dir, spec_id)

    monkeypatch.setattr(remove, "hold", hold)
    assert remove.finish(tools, KNOWN, recycle) == {}
    assert recycle.taken == ["ffmpeg"]
    assert remove.pending(tools, KNOWN) == ["alass"]
    assert (tools / "alass").is_dir()


def test_one_the_bin_refuses_at_the_start_stays_held_and_on_the_list(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    program(tools, "speech")
    remove.add_pending(tools, "speech", KNOWN)
    refused = remove.finish(tools, KNOWN, Bin(tmp_path / "bin", refuse="C:\\ has no Recycle Bin"))
    assert refused == {"speech": Refused("C:\\ has no Recycle Bin", 1500)}
    assert remove.pending(tools, KNOWN) == ["speech"]
    assert remove.held(tools, "speech") is not None  # not at its place, so nothing loads it; not deleted either
    assert not (tools / "speech").exists()


def test_a_holder_left_behind_goes_back_before_the_first_check(tmp_path: Path) -> None:
    """Cut off between moving it aside and the bin: the program is back at its place, found as before."""
    tools = tmp_path / "tools"
    program(tools)
    remove.hold(tools, "llama_cpp")
    assert remove.waiting(tools)
    spec = SPEC_BY_ID["llama_cpp"]
    # Neither taken for the program nor for an install's staging while it waits.
    assert detect(spec, tools).path is None
    with _staging(tools, "llama_cpp"):
        assert (tools / ".removing-llama_cpp").is_dir()
    assert remove.finish(tools, KNOWN, Bin(tmp_path / "bin")) == {}
    assert (tools / "llama_cpp" / "llama-server.exe").is_file()
    assert not remove.waiting(tools)


def test_a_holder_whose_place_was_filled_since_is_left_and_not_deleted(tmp_path: Path) -> None:
    tools = tmp_path / "tools"
    program(tools)
    remove.hold(tools, "llama_cpp")
    program(tools)  # a fresh copy installed meanwhile
    remove.finish(tools, KNOWN, Bin(tmp_path / "bin"))
    assert (tools / ".removing-llama_cpp" / "llama_cpp").is_dir()
    assert (tools / "llama_cpp").is_dir()


def test_a_delete_that_fails_part_way_puts_what_is_left_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tools = tmp_path / "tools"
    program(tools)
    remove.hold(tools, "llama_cpp")

    def half(path: Path) -> None:
        (path / "llama-server.exe").unlink()
        raise PermissionError("in use")

    with monkeypatch.context() as patch:
        patch.setattr(remove.shutil, "rmtree", half)
        with pytest.raises(PermissionError):
            remove.delete_held(tools, "llama_cpp")
    assert (tools / "llama_cpp" / "bin" / "ggml.dll").is_file()
    assert not (tools / ".removing-llama_cpp").exists()
    remove.hold(tools, "llama_cpp")
    remove.delete_held(tools, "llama_cpp")
    assert list(tools.iterdir()) == []
