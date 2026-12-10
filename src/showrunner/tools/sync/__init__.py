"""Sync engines: each moves a subtitle onto the timing of a reference behind one interface (`SyncAdapter`)."""

from collections.abc import Mapping

from showrunner.tools.sync.alass import NO_SPLIT as ALASS_NO_SPLIT
from showrunner.tools.sync.alass import AlassAdapter
from showrunner.tools.sync.base import (
    IN_SYNC_BELOW,
    UNSURE_BELOW,
    Setting,
    SettingKind,
    SyncAdapter,
    SyncError,
    SyncOutcome,
    SyncRequest,
)
from showrunner.tools.sync.ffsubsync import FfsubsyncAdapter
from showrunner.tools.sync.lapse import ONE_SHIFT as LAPSE_ONE_SHIFT
from showrunner.tools.sync.lapse import LapseAdapter

# The engines this version has, by the name their options use.
ENGINES: dict[str, type[SyncAdapter]] = {
    engine.name: engine for engine in (FfsubsyncAdapter, AlassAdapter, LapseAdapter)
}


def one_shift(engine: str, settings: Mapping[str, str]) -> bool:
    """Whether `settings` (the engine's own, without its prefix) ask `engine` for one shift for the whole file."""
    if engine == AlassAdapter.name:
        return settings.get("splits") == ALASS_NO_SPLIT
    return engine == LapseAdapter.name and settings.get("mode", "") in LAPSE_ONE_SHIFT


__all__ = [
    "ENGINES",
    "IN_SYNC_BELOW",
    "UNSURE_BELOW",
    "AlassAdapter",
    "FfsubsyncAdapter",
    "LapseAdapter",
    "Setting",
    "SettingKind",
    "SyncAdapter",
    "SyncError",
    "SyncOutcome",
    "SyncRequest",
    "one_shift",
]
