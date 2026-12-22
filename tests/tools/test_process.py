from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from showrunner.tools.process import (
    ProcessCancelledError,
    ProcessFailedError,
    ProcessTimeoutError,
    ProgramNotFoundError,
    run,
    spawn,
)


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_captures_both_streams_and_the_exit_code() -> None:
    result = run(python("import sys; print('out'); print('err', file=sys.stderr); sys.exit(3)"))
    assert result.returncode == 3
    assert result.stdout.strip() == "out"
    assert result.stderr.strip() == "err"
    assert "out" in result.output
    assert "err" in result.output


def test_output_is_utf8_with_bad_bytes_replaced() -> None:
    result = run(python("import sys; sys.stdout.buffer.write('Ünïcode '.encode() + b'\\xff')"))
    assert result.stdout == "Ünïcode �"


def test_check_raises_on_a_non_zero_exit() -> None:
    with pytest.raises(ProcessFailedError) as caught:
        run(python("raise SystemExit(2)"), check=True)
    assert caught.value.result.returncode == 2


def test_a_missing_program_raises_its_own_error(tmp_path: Path) -> None:
    with pytest.raises(ProgramNotFoundError):
        run([tmp_path / "nothing.exe"])


def test_timeout_stops_the_program() -> None:
    started = time.monotonic()
    with pytest.raises(ProcessTimeoutError):
        run(python("import time; time.sleep(30)"), timeout=0.5)
    assert time.monotonic() - started < 10


def test_cancel_stops_the_program() -> None:
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(ProcessCancelledError):
        run(python("import time; time.sleep(30)"), cancel=cancel)
    assert time.monotonic() - started < 10


def test_stdin_is_closed() -> None:
    result = run(python("import sys; print(repr(sys.stdin.read()))"), timeout=10)
    assert result.stdout.strip() == "''"


def test_on_line_gets_each_line_while_the_program_runs() -> None:
    seen: list[tuple[str, float]] = []
    code = (
        "import sys, time\n"
        "for n in range(3):\n    print(f'step {n}', flush=True)\n    time.sleep(0.2)\n"
        "print('e', file=sys.stderr)"
    )
    result = run(python(code), on_line=lambda line: seen.append((line, time.monotonic())))
    assert [line for line, _ in seen] == ["step 0", "step 1", "step 2"]
    assert seen[-1][1] - seen[0][1] > 0.2  # delivered as written, not all at the end
    assert result.stdout == "step 0\nstep 1\nstep 2"
    assert result.stderr.strip() == "e"


def test_cancel_stops_a_streaming_program() -> None:
    cancel = threading.Event()
    lines: list[str] = []

    def on_line(line: str) -> None:
        lines.append(line)
        cancel.set()

    started = time.monotonic()
    with pytest.raises(ProcessCancelledError):
        run(python("import time\nprint('go', flush=True)\ntime.sleep(30)"), cancel=cancel, on_line=on_line)
    assert lines == ["go"]
    assert time.monotonic() - started < 10


def wait_for(condition: object, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():  # type: ignore[operator]
            return True
        time.sleep(0.05)
    return False


def test_spawn_leaves_the_program_running_with_its_output_in_a_file(tmp_path: Path) -> None:
    log = tmp_path / "server.log"
    log.write_text("from an earlier start\n", encoding="utf-8")
    started = spawn(
        python("import sys, time; print('listening'); print('oops', file=sys.stderr, flush=True); time.sleep(60)"), log
    )
    try:
        assert started.running()
        assert wait_for(lambda: "oops" in log.read_text(encoding="utf-8"))
        assert "from an earlier start" not in log.read_text(encoding="utf-8")
    finally:
        started.stop(3)
    assert not started.running()


def test_a_program_that_ends_by_itself_is_seen_to_end(tmp_path: Path) -> None:
    started = spawn(python("print('bye')"), tmp_path / "out.log")
    assert wait_for(lambda: not started.running())
    assert (tmp_path / "out.log").read_text(encoding="utf-8").strip() == "bye"
    started.wait()  # returns at once for a program that ended
    started.stop(3)  # stopping one that ended changes nothing


def test_spawn_of_a_missing_program_raises_its_own_error(tmp_path: Path) -> None:
    with pytest.raises(ProgramNotFoundError):
        spawn([tmp_path / "missing.exe"], tmp_path / "out.log")


def _ended(pid: int) -> bool:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return True
    try:
        return kernel32.WaitForSingleObject(handle, 10_000) == 0
    finally:
        kernel32.CloseHandle(handle)


@pytest.mark.skipif(os.name != "nt", reason="the job object is Windows only")
def test_a_spawned_program_ends_when_the_app_ends_without_stopping_it(tmp_path: Path) -> None:
    """The app's process ends abruptly, as in a crash, and never calls stop: the system ends the program."""
    log = tmp_path / "server.log"
    app = (
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "from showrunner.tools.process import spawn\n"
        f"log = Path({str(log)!r})\n"
        "spawn([sys.executable, '-c', 'import os, time; print(os.getpid(), flush=True); time.sleep(60)'], log)\n"
        "while not log.read_text().strip(): time.sleep(0.05)\n"
        "os._exit(1)\n"
    )
    subprocess.run([sys.executable, "-c", app], timeout=30, check=False)
    pid = int(log.read_text().split()[0])
    assert _ended(pid)
