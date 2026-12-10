"""The alass adapter, with a stand-in for alass-cli run as a real child process in its place."""

from __future__ import annotations

import sys
import threading
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest

from showrunner.core.cue import Cue, read_cues, write_cues
from showrunner.core.language import Language
from showrunner.tools import process
from showrunner.tools.process import ProcessCancelledError
from showrunner.tools.sync import ENGINES, AlassAdapter, SyncError, SyncRequest
from showrunner.tools.sync import alass as module

FAKE = Path(__file__).parent / "fake_programs" / "fake_alass.py"
PROGRAM = Path("alass-cli")
FFMPEG = Path("tools") / "ffmpeg.exe"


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


def test_the_largest_block_shift_and_the_frame_rate_ratio_are_reported(fake: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(
        "FAKE_STDOUT",
        "info: 'reference file FPS/input file FPS' ratio is 25/24\n\n"
        "shifted block of 1 subtitles with length 0:00:00.000 by -0:00:02.500\n"
        "shifted block of 1 subtitles with length 0:00:00.000 by 0:01:00.250",
    )
    outcome = AlassAdapter(PROGRAM, FFMPEG).sync(request(tmp_path))
    assert (outcome.offset, outcome.unsure, outcome.length) == (60.25, False, 1010.0)
    assert outcome.scale == pytest.approx(25 / 24)
    assert read_cues(tmp_path / "out.srt") == read_cues(tmp_path / "in.srt")


def test_no_ratio_line_is_no_stretch(fake: Path, tmp_path: Path) -> None:
    outcome = AlassAdapter(PROGRAM, FFMPEG).sync(request(tmp_path))
    assert (outcome.offset, outcome.scale) == (0.0, 1.0)


def test_the_audio_is_read_through_ffmpeg_and_ffprobe(fake: Path, tmp_path: Path) -> None:
    given = request(tmp_path, settings={"split_penalty": "12"})
    AlassAdapter(PROGRAM, FFMPEG).sync(given)
    arguments = fake.read_text(encoding="utf-8").splitlines()
    assert arguments[0] == str(given.video)
    assert arguments[2] == str(given.output)
    assert arguments[arguments.index("--split-penalty") + 1] == "12"
    assert arguments[arguments.index("--encoding-inc") + 1] == "utf-8"
    assert arguments[-2:] == [str(FFMPEG), str(Path("tools") / "ffprobe.exe")]


def test_splits_turned_off_pass_no_penalty(fake: Path, tmp_path: Path) -> None:
    AlassAdapter(PROGRAM).sync(request(tmp_path, tmp_path / "in.srt", {"splits": "off", "split_penalty": "12"}))
    arguments = fake.read_text(encoding="utf-8").splitlines()
    assert "--no-split" in arguments
    assert "--split-penalty" not in arguments


def test_a_code_page_subtitle_is_handed_over_in_utf8(fake: Path, tmp_path: Path) -> None:
    given = request(tmp_path, tmp_path / "in.srt")
    given.subtitle.write_bytes("1\r\n00:00:01,000 --> 00:00:03,000\r\nŞişe ğüç\r\n".encode("cp1254"))
    AlassAdapter(PROGRAM).sync(
        SyncRequest(given.subtitle, given.video, given.reference, given.output, {}, Language("tur"))
    )
    assert given.output.read_bytes() == "1\n00:00:01,000 --> 00:00:03,000\nŞişe ğüç\n\n".encode()


def test_the_audio_without_ffmpeg_is_refused(fake: Path, tmp_path: Path) -> None:
    adapter = AlassAdapter(PROGRAM)
    assert not adapter.audio
    with pytest.raises(SyncError, match="needs ffmpeg"):
        adapter.sync(request(tmp_path))


def test_a_failure_says_why(fake: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "refuse")
    with pytest.raises(SyncError, match="has no audio"):
        AlassAdapter(PROGRAM, FFMPEG).sync(request(tmp_path))


def test_output_with_no_shift_is_a_failure(fake: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_STDOUT", "warn: file with incorrect subtitles has no lines")
    with pytest.raises(SyncError, match="no shift"):
        AlassAdapter(PROGRAM, FFMPEG).sync(request(tmp_path))


def test_cancel_stops_the_program(fake: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "slow")
    cancel = threading.Event()
    threading.Timer(1.0, cancel.set).start()
    with pytest.raises(ProcessCancelledError):
        AlassAdapter(PROGRAM, FFMPEG).sync(request(tmp_path, cancel=cancel))


def test_a_missing_program_is_a_sync_error(tmp_path: Path) -> None:
    with pytest.raises(SyncError):
        AlassAdapter(tmp_path / "no-such-alass.exe", FFMPEG).sync(request(tmp_path))


def test_the_engine_runs_only_where_its_program_was_found() -> None:
    assert ENGINES["alass"] is AlassAdapter
    assert AlassAdapter.found(FFMPEG, {}) is None
    found = AlassAdapter.found(None, {"alass": PROGRAM})
    assert found is not None
    assert not found.audio
    assert {setting.key for setting in AlassAdapter.settings} == {"splits", "split_penalty"}
    assert set(AlassAdapter.defaults) == {"in_sync_below"}


def test_a_failure_gives_the_reason_alass_prints(fake: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("FAKE_MODE", "parse")
    with pytest.raises(SyncError, match=r"^error: parsing subtitle file failed; caused by: parse error at line `4`$"):
        AlassAdapter(PROGRAM, FFMPEG).sync(request(tmp_path))


def test_irregular_subrip_cues_reach_alass_in_their_regular_form(fake: Path, tmp_path: Path) -> None:
    given = request(tmp_path)
    # A blank line before a cue's text, and a cue without its number.
    given.subtitle.write_bytes(
        b"1\r\n00:00:01,000 --> 00:00:02,000\r\n\r\n<i>one</i>\r\n\r\n00:00:03,000 --> 00:00:04,000\r\ntwo\r\n"
    )
    AlassAdapter(PROGRAM, FFMPEG).sync(given)
    assert given.output.read_text(encoding="utf-8").split("\n") == [
        "1",
        "00:00:01,000 --> 00:00:02,000",
        "<i>one</i>",
        "",
        "2",
        "00:00:03,000 --> 00:00:04,000",
        "two",
        "",
        "",
    ]


def test_a_subtitle_stretched_already_is_not_given_a_ratio_of_alass_own(fake: Path, tmp_path: Path) -> None:
    AlassAdapter(PROGRAM, FFMPEG).sync(replace(request(tmp_path), stretched=True))
    assert "--disable-fps-guessing" in fake.read_text(encoding="utf-8").splitlines()
    AlassAdapter(PROGRAM, FFMPEG).sync(request(tmp_path))
    assert "--disable-fps-guessing" not in fake.read_text(encoding="utf-8").splitlines()


def test_one_shift_is_what_alass_and_lapse_are_set_to_and_nothing_else() -> None:
    from showrunner.tools.sync import one_shift

    assert one_shift("alass", {"splits": "off"})
    assert not one_shift("alass", {"splits": ""})
    assert one_shift("lapse", {"mode": "nosplit"})
    assert one_shift("lapse", {"mode": "ols"})
    assert not one_shift("lapse", {"mode": "split"})
    assert not one_shift("lapse", {})
    assert not one_shift("ffsubsync", {"splits": "off"})
