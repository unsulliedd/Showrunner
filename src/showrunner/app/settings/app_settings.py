"""App-wide values that belong to the installation rather than to a profile."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from showrunner.app.storage.files import write_json_atomic
from showrunner.app.storage.paths import settings_path
from showrunner.core.options.serialization import Loaded, LoadWarning, WarningKind, from_sparse, to_sparse

FORMAT_VERSION = 1
RECENT_LIMIT = 8
# Fields that earlier versions wrote and nothing reads any more; dropped on load so old files load without warnings.
_RETIRED_KEYS = ("active_profile", "batch_source", "library_splitter", "sheet_splitter", "line_columns")


class ThemeMode(StrEnum):
    SYSTEM = "system"
    LIGHT = "light"
    DARK = "dark"


class Density(StrEnum):
    COMFORTABLE = "comfortable"
    COMPACT = "compact"  # shorter rows and panel headers, for long seasons on small screens


class Startup(StrEnum):
    LAST_WORKSPACE = "last-workspace"  # read the last folders again and select what was selected
    EMPTY = "empty"


@dataclass(frozen=True)
class AppSettings:
    startup: Startup = Startup.LAST_WORKSPACE
    # The workspace: what the window had open when it closed, for the next start.
    last_folders: list[str] = field(default_factory=list)
    last_selection: str = ""  # the library row selected: a video's path, or the names down to a show or season row
    # Opaque to this layer: the text the window produces and later restores (its place and whether it is maximized).
    window_geometry: str = ""
    # Panel sizes: split name to the split's own saved state, as base64.
    panel_sizes: dict[str, str] = field(default_factory=dict)
    # Height of the tracks box on Overview, set by the separator under it; 0 until the user has moved it.
    overview_tracks_height: int = 0
    # Height of the settings box on Subtitles, set by the separator under it; 0 until the user has moved it.
    subtitles_rows_height: int = 0
    # Widths of the file and subtitles-now columns of the Subtitles file list, set by their dividers; 0 until moved.
    subtitles_file_width: int = 0
    subtitles_now_width: int = 0
    # The columns of a finished subtitle's lines (Review, Lines), set by their dividers: start, end, duration and
    # quality by width, reference as the thousandths of the room it shares with the finished text; none until moved.
    line_widths: dict[str, int] = field(default_factory=dict)
    # Which files the Tracks strip shows: "all", "differ" (each run of files that follow every track as one), or ""
    # until the user picks, when it folds the runs only where every file would not fit.
    matrix_files: str = ""
    # Folders opened before, newest first: path to when it was last opened, as an ISO date and time.
    recent_folders: dict[str, str] = field(default_factory=dict)
    ui_language: str = "en"
    # Dark is the default theme; light and following Windows are chosen in Appearance.
    theme_mode: ThemeMode = ThemeMode.DARK
    density: Density = Density.COMFORTABLE
    # External programs the user located by hand: program id to the program file or its folder.
    tool_paths: dict[str, str] = field(default_factory=dict)
    # The AI backend used while both answer: its id, or empty for the first one the app knows.
    ai_backend: str = ""
    # The AI model that translates and re-splits where a place chooses none, by backend id, since each server names
    # its own models; a backend without one has none chosen. Kept with the machine: it names models installed here.
    ai_models: dict[str, str] = field(default_factory=dict)
    # The GGUF model file the llama.cpp server the app starts serves; empty means the first of the app's own models.
    llama_model_file: str = ""
    # The days a kept subtitle result may go unused before it is removed; 0 keeps results for good.
    keep_days: int = 14
    # The cues a translation asks the model for at a time, and the cues before and after them sent as context. Larger
    # windows save little time and cost more when one falls back.
    translate_window: int = 40
    translate_context: int = 5
    # Which findings of a finished subtitle's quality report make its file need a look; one switched off is still
    # counted where the report shows.
    flag_too_fast: bool = True
    flag_too_short: bool = True
    flag_overlaps: bool = True
    flag_ai_fell_back: bool = True  # windows a translation or a re-split with AI could not use


def with_recent(recent: dict[str, str], folders: Iterable[str], when: datetime) -> dict[str, str]:
    """`recent` with `folders` moved to the front as opened at `when`, keeping the newest `RECENT_LIMIT`."""
    opened = when.isoformat(timespec="seconds")
    fresh = {folder: opened for folder in folders}
    rest = {folder: time for folder, time in recent.items() if folder not in fresh}
    return dict(list({**fresh, **rest}.items())[:RECENT_LIMIT])


def load_settings(path: Path | None = None) -> Loaded[AppSettings]:
    """A missing file gives defaults silently; an unreadable one gives defaults and a warning."""
    path = path if path is not None else settings_path()
    if not path.is_file():
        return Loaded(AppSettings())
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return _unreadable(path)
    if not isinstance(data, dict):
        return _unreadable(path)
    warnings: list[LoadWarning] = []
    version = data.pop("format", None)
    for key in _RETIRED_KEYS:
        data.pop(key, None)
    # Earlier versions kept one model, for Ollama, the only backend then.
    model = data.pop("ai_model", None)
    if isinstance(model, str) and model and "ai_models" not in data:
        data["ai_models"] = {"ollama": model}
    if isinstance(version, int) and not isinstance(version, bool) and version > FORMAT_VERSION:
        warnings.append(LoadWarning(WarningKind.NEWER_FORMAT, "format"))
    settings = from_sparse(AppSettings, data, "settings", warnings)
    # A keep time that cannot be read deletes nothing: it becomes 0, which the next save writes down.
    raw = data.get("keep_days", AppSettings.keep_days)
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        settings = replace(settings, keep_days=0)
    return Loaded(settings, warnings)


def _unreadable(path: Path) -> Loaded[AppSettings]:
    # The keep time the file held is unknown, so no result is removed for its age.
    return Loaded(AppSettings(keep_days=0), [LoadWarning(WarningKind.UNREADABLE, str(path))])


def save_settings(settings: AppSettings, path: Path | None = None) -> None:
    write_json_atomic(path if path is not None else settings_path(), {"format": FORMAT_VERSION, **to_sparse(settings)})
