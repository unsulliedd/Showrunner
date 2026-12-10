"""The lapse adapter, with a stand-in for lapse run as a real child process in its place."""

from __future__ import annotations

import json
import sys
import threading
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.tools import process
from showrunner.tools.process import ProcessCancelledError
from showrunner.tools.sync import ENGINES, LapseAdapter, SyncError, SyncRequest
from showrunner.tools.sync import lapse as module

FAKE = Path(__file__).parent / "fake_programs" / "fake_lapse.py"
PROGRAM = Path("lapse")


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The file the stand-in writes its arguments to; the adapter's program is replaced by the stand-in."""

    def run(args: Sequence[str | Path], **options):
        return process.run([sys.executable, FAKE, *args[1:]], **options)

    monkeypatch.setattr(module, "run", run)
    arguments = tmp_path / "arguments.txt"
    monkeypatch.setenv("FAKE_ARGS", str(arguments))
    return arguments


def request(
    tmp_path: Path,
    reference: Path | None = None,
    settings: dict[str, str] | None = None,
    cancel: threading.Event | None = None,
) -> SyncRequest:
    subtitle = tmp_path / "in.srt"
    write_cues(subtitle, [Cue(1.0, 3.0, "one"), Cue(1000.0, 1010.0, "two")])
    return SyncRequest(
        subtitle, tmp_path / "video.mkv", reference, tmp_path / "out.srt", settings or {}, None, None, cancel
    )


def test_a_solid_answer_is_reported_from_the_json_line(fake: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_ANSWER", json.dumps({"offset_ms": -2500, "ratio": 1.001, "confidence": 0.62}))
    outcome = LapseAdapter(PROGRAM).sync(request(tmp_path))
    assert (outcome.offset, outcome.scale, outcome.score, outcome.unsure) == (-2.5, 1.001, 0.62, False)
    assert outcome.length == 1010.0
    assert read_cues(tmp_path / "out.srt") == read_cues(tmp_path / "in.srt")


def test_a_file_moved_in_parts_reports_the_part_moved_furthest(fake: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_ANSWER", json.dumps({"offset_ms": 100, "offsets": [100, -30000, 4000]}))
    assert LapseAdapter(PROGRAM).sync(request(tmp_path)).offset == -30.0


@pytest.mark.parametrize("verdict", ["unsure", "nothing"])
def test_an_answer_short_of_solid_is_moved_onto_the_output_and_marked(
    fake: Path, tmp_path: Path, monkeypatch, verdict: str
) -> None:
    monkeypatch.setenv("FAKE_VERDICT", verdict)
    outcome = LapseAdapter(PROGRAM).sync(request(tmp_path))
    assert outcome.unsure
    assert read_cues(tmp_path / "out.srt") == read_cues(tmp_path / "in.srt")
    assert not (tmp_path / "out.lapse-unsure.srt").exists()


def test_the_audio_is_listened_to_and_the_settings_are_passed(fake: Path, tmp_path: Path) -> None:
    given = request(tmp_path, settings={"mode": "split", "confidence": "6"})
    LapseAdapter(PROGRAM).sync(given)
    arguments = fake.read_text(encoding="utf-8").splitlines()
    assert arguments[0] == str(given.video)
    assert arguments[2] == "split"
    assert arguments[arguments.index("--confidence") + 1] == "6"
    assert arguments[arguments.index("--output") + 1] == str(given.output)
    assert {"--no-embedded", "--no-backup", "--json"} <= set(arguments)


def test_a_reference_subtitle_is_not_told_to_skip_the_videos_tracks(fake: Path, tmp_path: Path) -> None:
    given = request(tmp_path, tmp_path / "in.srt")
    LapseAdapter(PROGRAM).sync(given)
    arguments = fake.read_text(encoding="utf-8").splitlines()
    assert arguments[0] == str(given.reference)
    assert "--no-embedded" not in arguments
    assert "--confidence" not in arguments


def test_a_result_not_written_says_why(fake: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "few")
    with pytest.raises(SyncError, match="fewer than 10 lines"):
        LapseAdapter(PROGRAM).sync(request(tmp_path))


def test_cancel_stops_the_program(fake: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "slow")
    cancel = threading.Event()
    threading.Timer(1.0, cancel.set).start()
    with pytest.raises(ProcessCancelledError):
        LapseAdapter(PROGRAM).sync(request(tmp_path, cancel=cancel))


def test_a_missing_program_is_a_sync_error(tmp_path: Path) -> None:
    with pytest.raises(SyncError):
        LapseAdapter(tmp_path / "no-such-lapse.exe").sync(request(tmp_path))


def test_the_engine_runs_only_where_its_program_was_found_and_needs_no_ffmpeg() -> None:
    assert ENGINES["lapse"] is LapseAdapter
    assert LapseAdapter.found(Path("ffmpeg"), {}) is None
    found = LapseAdapter.found(None, {"lapse": PROGRAM})
    assert found is not None
    assert found.audio
    assert {setting.key for setting in LapseAdapter.settings} == {"mode", "confidence"}


def test_a_stretched_subtitle_is_moved_by_one_offset_unless_a_mode_was_chosen(fake: Path, tmp_path: Path) -> None:
    LapseAdapter(PROGRAM).sync(replace(request(tmp_path), stretched=True))
    assert fake.read_text(encoding="utf-8").splitlines()[2] == "nosplit"
    LapseAdapter(PROGRAM).sync(replace(request(tmp_path, settings={"mode": "split"}), stretched=True))
    assert fake.read_text(encoding="utf-8").splitlines()[2] == "split"
