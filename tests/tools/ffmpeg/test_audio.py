"""Reading one audio track as samples: the dialogue channel where the layout has one, else a mix down."""

from __future__ import annotations

from pathlib import Path

import pytest

from showrunner.tools.ffmpeg import audio
from showrunner.tools.ffmpeg.audio import AudioError, read_audio
from showrunner.tools.process import RunResult


def _arguments(monkeypatch, channels: int | None, returncode: int = 0) -> list[str]:
    seen: list[str] = []

    def run(args, **kwargs) -> RunResult:
        seen.extend(str(a) for a in args)
        return RunResult(tuple(seen), returncode, "", "broken" if returncode else "")

    monkeypatch.setattr(audio, "run", run)
    read_audio(Path("ffmpeg"), Path("video.mkv"), 2, channels, Path("out.pcm"))
    return seen


def test_a_surround_track_gives_its_centre_and_any_other_a_mix_down(monkeypatch) -> None:
    surround = _arguments(monkeypatch, 6)
    assert surround[surround.index("-map") + 1] == "0:a:2"
    assert surround[surround.index("-af") + 1] == "pan=mono|c0=FC"
    assert surround[surround.index("-ar") + 1] == "16000"
    stereo = _arguments(monkeypatch, 2)
    assert "-af" not in stereo
    assert stereo[stereo.index("-ac") + 1] == "1"
    assert "-ac" in _arguments(monkeypatch, None)


def test_a_failed_or_missing_ffmpeg_is_an_audio_error(monkeypatch, tmp_path: Path) -> None:
    with pytest.raises(AudioError, match="broken"):
        _arguments(monkeypatch, 6, returncode=1)
    monkeypatch.undo()
    with pytest.raises(AudioError):
        read_audio(tmp_path / "no-ffmpeg.exe", tmp_path / "video.mkv", 0, 6, tmp_path / "out.pcm")
