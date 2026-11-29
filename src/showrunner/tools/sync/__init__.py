"""Sync engines: each moves a subtitle onto the timing of a reference behind one interface (`SyncAdapter`)."""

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
from showrunner.tools.sync.lapse import LapseAdapter

# The engines this version has, by the name their options use.
ENGINES: dict[str, type[SyncAdapter]] = {
    engine.name: engine for engine in (FfsubsyncAdapter, AlassAdapter, LapseAdapter)
}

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
]
