from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from showrunner.app.ai import AI
from showrunner.app.dependencies import service
from showrunner.app.settings.app_settings import load_settings
from showrunner.app.storage.paths import HOME_ENV_VAR, tools_dir
from showrunner.tools.ai import OllamaBackend
from showrunner.tools.dependencies import detect as detect_module
from showrunner.tools.dependencies import install as install_module
from showrunner.tools.dependencies.detect import DependencyStatus, State, file_name
from showrunner.tools.dependencies.install import Asset, DownloadPlan
from showrunner.tools.dependencies.specs import SPEC_BY_ID
from showrunner.tools.silero import SileroError
from showrunner.tools.turkish import TurkishError


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv(HOME_ENV_VAR, str(tmp_path))
    monkeypatch.setenv("PATH", "")
    return tmp_path


def test_user_paths_are_kept_with_the_app_settings(home: Path) -> None:
    service.set_user_path("libmpv", home / "mpv" / "libmpv-2.dll")
    assert load_settings().value.tool_paths == {"libmpv": str(home / "mpv" / "libmpv-2.dll")}
    assert service.user_path("libmpv") == home / "mpv" / "libmpv-2.dll"
    service.set_user_path("libmpv", None)
    assert load_settings().value.tool_paths == {}
    assert service.user_path("libmpv") is None


def test_a_user_path_is_used_for_checking(home: Path) -> None:
    folder = home / "elsewhere"
    folder.mkdir()
    (folder / "libmpv-2.dll").write_bytes(b"")
    assert service.check(SPEC_BY_ID["libmpv"]).state is State.MISSING
    service.set_user_path("libmpv", folder)
    assert service.check(SPEC_BY_ID["libmpv"]).path == folder / "libmpv-2.dll"


def test_installing_puts_the_program_in_the_tools_folder_and_clears_the_user_path(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = SPEC_BY_ID["libmpv"]
    service.set_user_path("libmpv", home / "gone")

    def fake_install(spec_arg: object, plan: object, tools: Path, *_: object) -> Path:
        (tools / "libmpv").mkdir(parents=True)
        (tools / "libmpv" / "libmpv-2.dll").write_bytes(b"")
        return tools / "libmpv"

    monkeypatch.setattr(install_module, "install", fake_install)
    plan = DownloadPlan("libmpv", spec.source.variants[0], "1", (Asset("https://x/y.7z", "y.7z", 1, None),))
    status = service.install(plan, lambda *_: None, threading.Event(), http=object())  # type: ignore[arg-type]
    assert status.state is State.FOUND
    assert status.path == tools_dir() / "libmpv" / "libmpv-2.dll"
    assert service.user_path("libmpv") is None


def test_media_programs_use_only_programs_that_are_usable(monkeypatch: pytest.MonkeyPatch) -> None:
    statuses = {
        "mkvtoolnix": DependencyStatus("mkvtoolnix", State.FOUND, Path("mkv/mkvmerge.exe")),
        "ffmpeg": DependencyStatus("ffmpeg", State.OUTDATED, Path("ff/ffmpeg.exe"), version="5.0"),
    }
    monkeypatch.setattr(service, "check", lambda spec, cancel=None: statuses[spec.id])
    programs = service.media_programs()
    assert programs.mkvmerge == Path("mkv/mkvmerge.exe")
    # Its sibling is named the way programs are on this system.
    assert programs.mkvextract == Path("mkv") / file_name("mkvextract")
    assert programs.ffprobe is None


class VersionServer:
    """Stands in for Ollama's server: answers `/api/version` with `version`, or nothing at all when it is None."""

    def __init__(self, version: str | None) -> None:
        answer = version

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                data = json.dumps({"version": answer}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: object) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        if version is None:
            self.http.server_close()  # nothing listens at the address
        else:
            threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        if self.http.socket.fileno() != -1:
            self.http.shutdown()
            self.http.server_close()


@pytest.fixture
def ollama(home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str | None], None]]:
    # Not this machine's own install folder.
    monkeypatch.setenv("LOCALAPPDATA", str(home / "local"))
    servers: list[VersionServer] = []

    def serve(version: str | None) -> None:
        servers.append(VersionServer(version))
        monkeypatch.setattr(AI, "backends", (OllamaBackend(servers[-1].url),))

    yield serve
    for server in servers:
        server.close()


def test_ollama_is_never_run_its_state_comes_from_its_server(
    home: Path, ollama: Callable[[str | None], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*args: object, **kwargs: object) -> None:
        raise AssertionError("the ollama command starts the desktop app on Windows")

    monkeypatch.setattr(detect_module, "run", never)
    spec = SPEC_BY_ID["ollama"]
    ollama(None)
    assert service.check(spec).state is State.MISSING
    program = tools_dir() / "ollama" / file_name("ollama")
    program.parent.mkdir(parents=True)
    program.write_bytes(b"")
    stopped = service.check(spec)
    # Installed, so Locate and Download act on the file found, but its server does not answer.
    assert (stopped.state, stopped.path, stopped.version) == (State.STOPPED, program, None)
    ollama("0.40.17")
    running = service.check(spec)
    assert (running.state, running.path, running.version) == (State.FOUND, program, "0.40.17")
    ollama("0.4.0")
    assert service.check(spec).state is State.OUTDATED


def test_a_server_that_answers_counts_where_no_program_file_is_found(ollama: Callable[[str | None], None]) -> None:
    ollama("0.40.17")
    found = service.check(SPEC_BY_ID["ollama"])
    assert (found.state, found.path, found.version) == (State.FOUND, None, "0.40.17")


def test_only_programs_found_and_up_to_date_are_handed_on() -> None:
    statuses = {
        "alass": DependencyStatus("alass", State.FOUND, Path("alass-cli")),
        "lapse": DependencyStatus("lapse", State.OUTDATED, Path("lapse")),
        "ffmpeg": DependencyStatus("ffmpeg", State.MISSING),
    }
    assert service.found_programs(statuses) == {"alass": Path("alass-cli")}


def installed_silero(home: Path, tag: str) -> Path:
    """The Silero folder as an install leaves it, made for `tag`."""
    spec = SPEC_BY_ID["silero"]
    folder = tools_dir() / "silero"
    folder.mkdir(parents=True)
    (folder / "silero_vad.onnx").write_bytes(b"model")
    files = {file.name: file.sha256 for file in dict(spec.source.files)[tag]}  # type: ignore[union-attr]
    (folder / "bundle.json").write_text(json.dumps({"tag": tag, "version": "6.2", "files": files}), encoding="utf-8")
    return folder


def test_silero_is_found_only_where_its_bundle_is_this_systems_and_loads(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = SPEC_BY_ID["silero"]
    monkeypatch.setattr(install_module, "system_tag", lambda: "cp314-win_amd64")
    assert service.check(spec).state is State.MISSING
    # Never searched for elsewhere: a user path is not looked at.
    service.set_user_path("silero", home)
    assert service.check(spec).state is State.MISSING
    folder = installed_silero(home, "cp312-win_amd64")
    broken = service.check(spec)
    assert (broken.state, broken.detail) == (State.BROKEN, "other-system: cp312-win_amd64")
    (folder / "bundle.json").unlink()
    folder.rename(folder.with_name("old"))
    installed_silero(home, "cp314-win_amd64")
    loaded = []
    monkeypatch.setattr(service, "load_silero", lambda path: loaded.append(path) or "detector")
    found = service.check(spec)
    assert (found.state, found.version, found.path) == (State.FOUND, "6.2", folder / "silero_vad.onnx")
    assert service.silero_from({"silero": found}) == "detector"
    assert loaded == [folder, folder]


def test_silero_that_does_not_load_is_broken_and_hands_on_no_detector(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(install_module, "system_tag", lambda: "cp314-win_amd64")
    installed_silero(home, "cp314-win_amd64")

    def fails(path: Path) -> None:
        raise SileroError("onnxruntime does not load: DLL load failed")

    monkeypatch.setattr(service, "load_silero", fails)
    status = service.check(SPEC_BY_ID["silero"])
    assert (status.state, status.detail) == (State.BROKEN, "onnxruntime does not load: DLL load failed")
    assert service.silero_from({"silero": status}) is None
    assert service.silero_from({}) is None


def test_the_turkish_word_analysis_is_found_by_its_record_and_only_imported(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec, tag = SPEC_BY_ID["turkish"], "cp314-win_amd64"
    monkeypatch.setattr(install_module, "system_tag", lambda: tag)
    assert service.check(spec).state is State.MISSING
    folder = tools_dir() / "turkish"
    folder.mkdir(parents=True)
    files = {file.name: file.sha256 for file in dict(spec.source.files)[tag]}  # type: ignore[union-attr]
    (folder / "bundle.json").write_text(json.dumps({"tag": tag, "version": "", "files": files}), encoding="utf-8")
    imported: list[Path] = []
    monkeypatch.setattr(service, "turkish_library", imported.append)
    found = service.check(spec)
    assert (found.state, imported) == (State.FOUND, [folder])
    assert service.turkish_from({"turkish": found}) == folder

    def fails(path: Path) -> None:
        raise TurkishError("zeyrek does not load: no module")

    monkeypatch.setattr(service, "turkish_library", fails)
    broken = service.check(spec)
    assert (broken.state, broken.detail) == (State.BROKEN, "zeyrek does not load: no module")
    assert service.turkish_from({"turkish": broken}) is None
    assert service.turkish_from({}) is None
