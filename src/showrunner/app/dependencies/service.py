"""External programs as the app sees them: searched with the user's own paths and installed into the data folder."""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

from showrunner.app.ai import AI
from showrunner.app.settings.app_settings import load_settings, save_settings
from showrunner.app.storage.paths import tools_dir
from showrunner.core.media import MediaFile
from showrunner.tools.ai import AiError, Backend
from showrunner.tools.dependencies import install as installer
from showrunner.tools.dependencies.detect import DependencyStatus, Location, State, detect, version_key
from showrunner.tools.dependencies.http import Http, UrllibHttp
from showrunner.tools.dependencies.install import DownloadPlan, Progress
from showrunner.tools.dependencies.specs import SPEC_BY_ID, SPECS, DependencySpec, PinnedFiles
from showrunner.tools.meaning import MeaningError
from showrunner.tools.meaning import libraries as meaning_libraries
from showrunner.tools.probe import Programs, probe
from showrunner.tools.process import open_with_shell
from showrunner.tools.silero import SileroError, SileroVad
from showrunner.tools.silero import load as load_silero
from showrunner.tools.speech import SpeechError
from showrunner.tools.speech import libraries as speech_libraries


def user_path(spec_id: str) -> Path | None:
    raw = load_settings().value.tool_paths.get(spec_id)
    return Path(raw) if raw else None


def set_user_path(spec_id: str, path: Path | None) -> None:
    """Remember where the user says a program is; None goes back to searching."""
    settings = load_settings().value
    paths = dict(settings.tool_paths)
    if path is None:
        paths.pop(spec_id, None)
    else:
        paths[spec_id] = str(path)
    save_settings(replace(settings, tool_paths=paths))


def check(spec: DependencySpec, cancel: threading.Event | None = None) -> DependencyStatus:
    """The program as found on this machine; an AI backend's as its server says. Call it off the window's thread."""
    if isinstance(spec.source, PinnedFiles):
        return bundle(spec)
    found = detect(spec, tools_dir(), user_path(spec.id), cancel)
    server = next((backend for backend in AI.backends if backend.name == spec.id), None)
    return served(spec, found, server) if server is not None else found


def program_file(spec_id: str) -> Path | None:
    """The program file found for `spec_id`, wherever it lies; None where none is found or it does not run. Its
    server, if any, is not asked. Call it off the window's thread."""
    found = detect(SPEC_BY_ID[spec_id], tools_dir(), user_path(spec_id))
    return found.path if found.state in (State.FOUND, State.OUTDATED) else None


def bundle(spec: DependencySpec) -> DependencyStatus:
    """A bundle as installed into the tools folder, never anywhere else: found where its files are the ones its spec
    pins for this system and its check passes (`_check_bundle`)."""
    folder = tools_dir() / spec.id
    model = folder / spec.executables[0]
    if not model.is_file():
        return DependencyStatus(spec.id, State.MISSING)
    found = DependencyStatus(
        spec.id,
        State.FOUND,
        model,
        Location.TOOLS,
        spec.source.version if isinstance(spec.source, PinnedFiles) else None,
    )
    if problem := installer.bundle_problem(spec, folder):
        return replace(found, state=State.BROKEN, detail=problem)
    try:
        _check_bundle(spec.id, folder)
    except (SileroError, MeaningError, SpeechError) as error:
        return replace(found, state=State.BROKEN, detail=str(error))
    return found


def _check_bundle(spec_id: str, folder: Path) -> None:
    """Raises where the bundle does not run. Silero is loaded whole: small, and kept for the jobs. The meaning model
    costs about 400 MB opened, and the speech-to-text model more, so only their libraries are imported here; a job
    opens one when it needs it."""
    if spec_id == "meaning":
        meaning_libraries(folder)
    elif spec_id == "speech":
        speech_libraries(folder)
    else:
        load_silero(folder)


def served(spec: DependencySpec, found: DependencyStatus, server: Backend) -> DependencyStatus:
    """A program whose features come from its server: found with the server's version while it answers, else stopped
    (or missing, where no program file is found either). The file found is kept, for Locate and Download."""
    try:
        version = server.version()
    except AiError as error:
        state = State.MISSING if found.state is State.MISSING else State.STOPPED
        return replace(found, state=state, detail=str(error))
    old = spec.min_version is not None and version_key(version) < version_key(spec.min_version)
    # A server that does not say its version keeps the one its program file gave.
    return replace(found, state=State.OUTDATED if old else State.FOUND, version=version or found.version)


def check_all(cancel: threading.Event | None = None) -> dict[str, DependencyStatus]:
    return {spec.id: check(spec, cancel) for spec in SPECS}


def plan_download(spec_id: str, variant_id: str | None = None, http: Http | None = None) -> DownloadPlan:
    spec = SPEC_BY_ID[spec_id]
    return installer.resolve(spec, installer.find_variant(spec, variant_id), http or UrllibHttp())


def install(
    plan: DownloadPlan, progress: Progress, cancel: threading.Event, http: Http | None = None
) -> DependencyStatus:
    """Install into the tools folder and check the result. A path the user set still wins over the
    fresh copy, so it is cleared: installing is the user choosing the app's own copy."""
    spec = SPEC_BY_ID[plan.spec_id]
    installer.install(spec, plan, tools_dir(), http or UrllibHttp(), progress, cancel)
    if user_path(spec.id) is not None:
        set_user_path(spec.id, None)
    return check(spec)


def download_installer(
    plan: DownloadPlan, progress: Progress, cancel: threading.Event, http: Http | None = None
) -> Path:
    return installer.download_installer(
        SPEC_BY_ID[plan.spec_id], plan, tools_dir(), http or UrllibHttp(), progress, cancel
    )


def start_installer(path: Path) -> None:
    open_with_shell(path)


def media_programs(cancel: threading.Event | None = None) -> Programs:
    """The programs that read media files, found the way the Programs page finds them. An outdated
    program counts as missing, like everywhere else."""
    return programs_from({spec_id: check(SPEC_BY_ID[spec_id], cancel) for spec_id in ("mkvtoolnix", "ffmpeg")})


def programs_from(statuses: dict[str, DependencyStatus]) -> Programs:
    """The reading programs among statuses already checked; a program not checked counts as missing."""
    mkvtoolnix, ffmpeg = statuses.get("mkvtoolnix"), statuses.get("ffmpeg")
    usable_mkv = mkvtoolnix is not None and mkvtoolnix.state is State.FOUND
    usable_ffmpeg = ffmpeg is not None and ffmpeg.state is State.FOUND
    return Programs(
        mkvmerge=mkvtoolnix.path if usable_mkv else None,
        mkvextract=mkvtoolnix.executable("mkvextract") if usable_mkv else None,
        ffprobe=ffmpeg.executable("ffprobe") if usable_ffmpeg else None,
    )


def mkvpropedit_from(statuses: dict[str, DependencyStatus]) -> Path | None:
    """mkvpropedit sits beside mkvmerge; None when MKVToolNix is missing or outdated."""
    status = statuses.get("mkvtoolnix")
    return status.executable("mkvpropedit") if status is not None and status.state is State.FOUND else None


def ffmpeg_from(statuses: dict[str, DependencyStatus]) -> Path | None:
    """The program that reads a video's audio for syncing; None when it is missing or outdated."""
    status = statuses.get("ffmpeg")
    return status.executable("ffmpeg") if status is not None and status.state is State.FOUND else None


def found_programs(statuses: dict[str, DependencyStatus]) -> dict[str, Path]:
    """The first executable of every program found and up to date, by dependency id."""
    return {
        spec_id: status.path
        for spec_id, status in statuses.items()
        if status.state is State.FOUND and status.path is not None
    }


def silero_from(statuses: dict[str, DependencyStatus]) -> SileroVad | None:
    """The voice detector, loaded when its bundle was found; None where it is missing or does not run."""
    status = statuses.get("silero")
    if status is None or status.state is not State.FOUND or status.path is None:
        return None
    try:
        return load_silero(status.path.parent)
    except SileroError:
        return None


def meaning_from(statuses: dict[str, DependencyStatus]) -> Path | None:
    """The folder of the meaning model's bundle where it was found; None where it is missing or does not run."""
    status = statuses.get("meaning")
    if status is None or status.state is not State.FOUND or status.path is None:
        return None
    return status.path.parent


def speech_from(statuses: dict[str, DependencyStatus]) -> Path | None:
    """The folder of the speech-to-text model's bundle where it was found; None where it is missing or does not run."""
    status = statuses.get("speech")
    if status is None or status.state is not State.FOUND or status.path is None:
        return None
    return status.path.parent


def tesseract_from(statuses: dict[str, DependencyStatus]) -> Path | None:
    """The OCR program; None when it is missing or outdated."""
    status = statuses.get("tesseract")
    return status.executable("tesseract") if status is not None and status.state is State.FOUND else None


def probe_file(path: Path, programs: Programs | None = None, cancel: threading.Event | None = None) -> MediaFile:
    """Read one file. Callers that read many files pass `programs` once instead of detecting for each."""
    return probe(path, programs or media_programs(cancel), cancel=cancel)
