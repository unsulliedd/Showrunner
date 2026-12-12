"""Reading the bottom of the picture as grey frames."""

from __future__ import annotations

from pathlib import Path

import pytest

from showrunner.tools.ffmpeg import frames
from showrunner.tools.ffmpeg.frames import FramesError, read_frames
from showrunner.tools.process import RunResult


def test_the_stretch_is_read_at_the_rate_from_the_bottom_of_the_picture_in_grey(monkeypatch) -> None:
    seen: list[str] = []

    def run(args, **kwargs) -> RunResult:
        seen.extend(str(a) for a in args)
        Path(seen[-1]).write_bytes(b"\x00" * 6)
        return RunResult(tuple(seen), 0, "", "")

    monkeypatch.setattr(frames, "run", run)
    found = read_frames(Path("ffmpeg"), Path("v.mkv"), 10.0, 12.5, rate=4.0, bottom=0.35, width=3, height=2)
    assert found == b"\x00" * 6
    assert seen[seen.index("-ss") + 1] == "10.000"
    assert seen[seen.index("-t") + 1] == "2.500"
    assert seen[seen.index("-vf") + 1] == "fps=4.0,crop=iw:ih*0.35:0:ih*0.65,scale=3:2,format=gray"
    assert seen[seen.index("-f") + 1] == "rawvideo"


def test_a_failed_or_missing_ffmpeg_is_a_frames_error(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(frames, "run", lambda args, **kwargs: RunResult(tuple(args), 1, "", "broken"))
    with pytest.raises(FramesError, match="broken"):
        read_frames(Path("ffmpeg"), Path("v.mkv"), 0.0, 1.0, rate=4.0, bottom=0.35, width=3, height=2)
    monkeypatch.undo()
    with pytest.raises(FramesError):
        read_frames(tmp_path / "no-ffmpeg.exe", tmp_path / "v.mkv", 0.0, 1.0, rate=4.0, bottom=0.35, width=3, height=2)
