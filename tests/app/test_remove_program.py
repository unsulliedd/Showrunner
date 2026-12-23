"""Removing a program the app installed, as the app sees it: what the question says (size, and the copy used
afterwards), a path the user chose inside the removed folder forgotten and one elsewhere kept, a fresh install taking
a removal off the list, and the start's removals. A stand-in takes the Recycle Bin's place."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from showrunner.app.dependencies import service
from showrunner.app.settings.app_settings import load_settings, save_settings
from showrunner.app.storage.paths import HOME_ENV_VAR, models_dir, tools_dir
from showrunner.tools.dependencies import install as install_module
from showrunner.tools.dependencies.detect import DependencyStatus, Location, State, file_name
from showrunner.tools.dependencies.install import DownloadPlan
from showrunner.tools.dependencies.remove import REMOVE_LIST
from showrunner.tools.dependencies.specs import SPEC_BY_ID
from showrunner.tools.recycle import RecycleError, RecycleRefusedError


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(HOME_ENV_VAR, str(tmp_path))
    monkeypatch.setenv("PATH", "")
    return tmp_path


@pytest.fixture
def recycled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """The Recycle Bin, stood in for: what it took, moved into a folder of its own."""
    taken: list[str] = []
    place = tmp_path / "recycled"

    def recycle(paths: Sequence[Path]) -> None:
        place.mkdir(exist_ok=True)
        for path in paths:
            os.rename(path, place / path.name)
            taken.append(path.name)

    monkeypatch.setattr(service, "recycle", recycle)
    return taken


def program(folder: Path, spec_id: str, size: int = 1000) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name in SPEC_BY_ID[spec_id].executables:
        (folder / file_name(name)).write_bytes(b"x" * size)
    return folder


def test_the_question_says_the_size_and_that_nothing_takes_its_place() -> None:
    program(tools_dir() / "lapse", "lapse", 2500)
    facts = service.removal_facts("lapse")
    assert (facts.size, facts.then) == (2500, None)


def test_the_question_names_the_copy_used_afterwards(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    program(tools_dir() / "lapse", "lapse")
    on_path = program(home / "elsewhere", "lapse")
    monkeypatch.setenv("PATH", str(on_path))
    assert service.removal_facts("lapse").then is Location.PATH
    chosen = program(home / "chosen", "lapse")
    service.set_user_path("lapse", chosen / file_name("lapse"))
    assert service.removal_facts("lapse").then is Location.USER


def test_a_chosen_path_inside_the_folder_leads_nowhere_afterwards_and_is_forgotten(recycled: list[str]) -> None:
    own = program(tools_dir() / "lapse", "lapse")
    service.set_user_path("lapse", own / file_name("lapse"))
    assert service.removal_facts("lapse").then is None  # that path is not the copy used afterwards
    assert service.hold("lapse")
    assert service.recycle_held("lapse") == ""
    assert recycled == ["lapse"]
    assert service.user_path("lapse") is None


def test_a_chosen_path_elsewhere_stays(home: Path, recycled: list[str]) -> None:
    program(tools_dir() / "lapse", "lapse")
    chosen = program(home / "chosen", "lapse") / file_name("lapse")
    service.set_user_path("lapse", chosen)
    assert service.hold("lapse")
    service.recycle_held("lapse")
    assert service.user_path("lapse") == chosen


def test_a_refused_bin_keeps_the_folder_held_for_the_question(monkeypatch: pytest.MonkeyPatch) -> None:
    program(tools_dir() / "alass", "alass")

    def refuse(paths: Sequence[Path]) -> None:
        raise RecycleRefusedError("C:\\ has no Recycle Bin")

    monkeypatch.setattr(service, "recycle", refuse)
    assert service.hold("alass")
    assert service.recycle_held("alass") == "C:\\ has no Recycle Bin"
    assert not (tools_dir() / "alass").exists()  # held: no job or server can start it meanwhile
    service.put_back("alass")  # the answer was no
    assert (tools_dir() / "alass").is_dir()


def test_a_shell_failure_puts_the_folder_back_and_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    program(tools_dir() / "alass", "alass")

    def fail(paths: Sequence[Path]) -> None:
        raise RecycleError("the shell did not move the files to the Recycle Bin (code 2)")

    monkeypatch.setattr(service, "recycle", fail)
    assert service.hold("alass")
    with pytest.raises(RecycleError):
        service.recycle_held("alass")
    assert (tools_dir() / "alass").is_dir()


def test_a_folder_in_use_waits_for_the_next_start_and_keep_it_takes_it_back(monkeypatch: pytest.MonkeyPatch) -> None:
    program(tools_dir() / "speech", "speech")
    monkeypatch.setattr(service.removing, "hold", lambda tools, spec_id: None)
    assert not service.hold("speech")
    assert service.pending_removals() == ["speech"]
    assert service.removing.waiting(tools_dir())
    service.keep("speech")
    assert service.pending_removals() == []
    assert (tools_dir() / "speech").is_dir()


def test_installing_again_takes_a_pending_removal_off_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fresh copy is never what the next start removes."""
    program(tools_dir() / "alass", "alass")
    monkeypatch.setattr(service.removing, "hold", lambda tools, spec_id: None)
    service.hold("alass")
    assert service.pending_removals() == ["alass"]
    monkeypatch.setattr(install_module, "install", lambda *args: tools_dir() / "alass")
    monkeypatch.setattr(service, "check", lambda spec: DependencyStatus(spec.id, State.FOUND))
    spec = SPEC_BY_ID["alass"]
    service.install(DownloadPlan("alass", spec.source.variants[0], "2.0", ()), lambda *a: None, None)  # type: ignore[arg-type]
    assert service.pending_removals() == []


def test_the_start_removes_what_waits_and_forgets_a_path_inside(recycled: list[str]) -> None:
    own = program(tools_dir() / "lapse", "lapse")
    service.set_user_path("lapse", own)
    (tools_dir() / REMOVE_LIST).write_text("lapse\n", encoding="utf-8")
    assert service.finish_removals() == {}
    assert recycled == ["lapse"]
    assert service.user_path("lapse") is None
    assert not service.removing.waiting(tools_dir())


def test_a_list_that_cannot_be_read_never_stops_the_start(recycled: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    tools_dir().mkdir(parents=True)
    (tools_dir() / REMOVE_LIST).write_bytes(b"\x00\xff\xfe")
    assert service.finish_removals() == {}

    def broken(*args: object) -> None:
        raise PermissionError("the tools folder cannot be read")

    monkeypatch.setattr(service.removing, "finish", broken)
    assert service.finish_removals() == {}
    assert recycled == []


def test_removing_llama_cpp_leaves_its_models_and_the_chosen_model(recycled: list[str]) -> None:
    program(tools_dir() / "llama_cpp", "llama_cpp")
    model = models_dir() / "Qwen_Qwen3.5-4B-Q4_K_M.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(b"GGUF")
    save_settings(replace(load_settings().value, llama_model_file=str(model)))
    assert service.hold("llama_cpp")
    service.recycle_held("llama_cpp")
    assert recycled == ["llama_cpp"]
    assert model.is_file()
    assert load_settings().value.llama_model_file == str(model)


def test_the_folder_the_app_would_remove_is_never_the_copy_used_afterwards(monkeypatch: pytest.MonkeyPatch) -> None:
    own = program(tools_dir() / "lapse", "lapse")
    monkeypatch.setenv("PATH", str(own))
    assert service.removal_facts("lapse").then is None


def test_a_fresh_install_after_a_refused_start_leaves_no_old_copy_aside(monkeypatch: pytest.MonkeyPatch) -> None:
    program(tools_dir() / "alass", "alass")
    assert service.hold("alass")
    there: list[bool] = []
    monkeypatch.setattr(
        install_module, "install", lambda *args: there.append((tools_dir() / "alass").is_dir())
    )  # the installer finds the old copy at its place, to replace
    monkeypatch.setattr(service, "check", lambda spec: DependencyStatus(spec.id, State.FOUND))
    spec = SPEC_BY_ID["alass"]
    service.install(DownloadPlan("alass", spec.source.variants[0], "2.0", ()), lambda *a: None, None)  # type: ignore[arg-type]
    assert there == [True]
    assert not service.held("alass")


def test_a_start_with_nothing_to_remove_holds_no_check_back() -> None:
    assert not service.begin_removals()
    assert service.program_file("lapse") is None
