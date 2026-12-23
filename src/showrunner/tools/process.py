"""The one way the app runs an external program: no console window, timeout, cancellation, decoded output."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Starts the name of every folder the app makes in the system's temp folder, so one left behind can be told apart.
TEMP_PREFIX = "showrunner-"
# How often a waiting run checks for cancellation; short enough that Cancel feels immediate.
_POLL_SECONDS = 0.1
# Without this flag every console program started from the GUI flashes its own console window.
_CREATION_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


@dataclass(frozen=True, slots=True)
class RunResult:
    args: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def output(self) -> str:
        """Standard output and standard error together; many programs print their version to either."""
        return f"{self.stdout}\n{self.stderr}" if self.stderr else self.stdout


class ProcessError(Exception):
    """A program could not be run to the end."""

    def __init__(self, message: str, args: Sequence[str]) -> None:
        super().__init__(message)
        self.command = tuple(args)


class ProgramNotFoundError(ProcessError):
    """The program file is missing or cannot be started."""


class ProcessTimeoutError(ProcessError):
    """The program ran longer than its timeout and was stopped."""


class ProcessCancelledError(ProcessError):
    """The run was cancelled and the program was stopped."""


class ProcessFailedError(ProcessError):
    """The program ended with a non-zero exit code."""

    def __init__(self, result: RunResult) -> None:
        super().__init__(f"exit code {result.returncode}", result.args)
        self.result = result


def run(
    args: Sequence[str | Path],
    *,
    timeout: float | None = None,
    cancel: threading.Event | None = None,
    check: bool = False,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    on_line: Callable[[str], None] | None = None,
) -> RunResult:
    """Run a program to the end and capture its output, decoded as UTF-8 with bad bytes replaced.

    With `check`, a non-zero exit code raises ProcessFailedError. Stdin is closed, so a program that
    asks a question fails at once instead of waiting forever. `on_line` receives each line of standard
    output as it is written, on a thread of its own, for programs that report progress.
    """
    if on_line is not None:
        return _run_streaming(args, on_line, timeout=timeout, cancel=cancel, check=check, cwd=cwd, env=env)
    command = tuple(str(a) for a in args)
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=None if env is None else dict(env),
            creationflags=_CREATION_FLAGS,
        )
    except OSError as error:
        raise ProgramNotFoundError(str(error), command) from error
    deadline = None if timeout is None else time.monotonic() + timeout
    with process:
        while True:
            try:
                out, err = process.communicate(timeout=_POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel.is_set():
                    _stop(process)
                    raise ProcessCancelledError("cancelled", command) from None
                if deadline is not None and time.monotonic() >= deadline:
                    _stop(process)
                    raise ProcessTimeoutError(f"no result after {timeout} s", command) from None
    result = RunResult(command, process.returncode, _decode(out), _decode(err))
    if check and result.returncode != 0:
        raise ProcessFailedError(result)
    return result


def open_with_shell(path: Path) -> None:
    """Start a file the way a double-click would, without waiting for it.

    Installers ask for administrator rights, which a plain process start cannot grant; the shell
    shows the elevation prompt instead.
    """
    if os.name != "nt":
        raise ProgramNotFoundError("starting an installer is supported on Windows only", [str(path)])
    try:
        os.startfile(path)  # type: ignore[attr-defined]  # Windows only
    except OSError as error:
        raise ProgramNotFoundError(str(error), [str(path)]) from error


def _run_streaming(
    args: Sequence[str | Path],
    on_line: Callable[[str], None],
    *,
    timeout: float | None,
    cancel: threading.Event | None,
    check: bool,
    cwd: Path | None,
    env: Mapping[str, str] | None,
) -> RunResult:
    command = tuple(str(a) for a in args)
    try:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=None if env is None else dict(env),
            creationflags=_CREATION_FLAGS,
        )
    except OSError as error:
        raise ProgramNotFoundError(str(error), command) from error
    assert process.stdout is not None
    assert process.stderr is not None
    out: list[str] = []
    err: list[bytes] = []

    def pump_out() -> None:
        for raw in process.stdout:  # type: ignore[union-attr]
            line = _decode(raw).rstrip("\r\n")
            out.append(line)
            on_line(line)

    # Both pipes are drained, so a program that writes much to standard error cannot block on a full pipe.
    readers = [
        threading.Thread(target=pump_out, daemon=True),
        threading.Thread(target=lambda: err.append(process.stderr.read()), daemon=True),  # type: ignore[union-attr]
    ]
    for reader in readers:
        reader.start()
    deadline = None if timeout is None else time.monotonic() + timeout
    stopped: ProcessError | None = None
    with process:
        while True:
            try:
                process.wait(timeout=_POLL_SECONDS)
                break
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel.is_set():
                    stopped = ProcessCancelledError("cancelled", command)
                elif deadline is not None and time.monotonic() >= deadline:
                    stopped = ProcessTimeoutError(f"no result after {timeout} s", command)
                if stopped is not None:
                    process.kill()
                    process.wait()
                    break
        # The readers end at the end of the output; they are joined before the pipes close.
        for reader in readers:
            reader.join()
    if stopped is not None:
        raise stopped
    result = RunResult(command, process.returncode, "\n".join(out), _decode(b"".join(err)))
    if check and result.returncode != 0:
        raise ProcessFailedError(result)
    return result


class Spawned:
    """A program left running, as `spawn` started it. It belongs to whoever holds this object: nothing else here can
    find or stop it."""

    def __init__(self, process: subprocess.Popen[bytes], job: int | None) -> None:
        self._process = process
        self._job = job

    def running(self) -> bool:
        return self._process.poll() is None

    def wait(self) -> None:
        """Until the program has ended, by itself or stopped."""
        self._process.wait()

    def stop(self, grace: float) -> None:
        """Ask the program to end, and end it after `grace` seconds. On Windows the ask already ends it: a program
        started without a console has no gentler signal to receive."""
        if self.running():
            self._process.terminate()
            try:
                self._process.wait(grace)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        if self._job is not None:
            _kernel32().CloseHandle(self._job)
            self._job = None


def spawn(args: Sequence[str | Path], output: Path) -> Spawned:
    """Start a program without waiting for it, its standard output and error written to `output` (replaced).

    On Windows the program runs inside a job object that ends it when the app's process ends, however that happens:
    a crash or a killed app leaves no program behind. Elsewhere it ends with the app only through `Spawned.stop`.
    """
    command = tuple(str(a) for a in args)
    try:
        with output.open("wb") as log:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=_CREATION_FLAGS,
            )
    except OSError as error:
        raise ProgramNotFoundError(str(error), command) from error
    return Spawned(process, _end_with_app(process.pid) if os.name == "nt" else None)


_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


def _kernel32() -> Any:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]  # Windows only
    # Handles are pointer-sized; the default int result would cut them on 64-bit Windows.
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    return kernel32


def _end_with_app(pid: int) -> int | None:
    """A job object holding the process, set to end it when the job's last handle closes. The app holds that handle
    for as long as it wants the program, and the system closes it when the app's process ends. None where the system
    refuses; the program then ends only when stopped."""
    import ctypes
    from ctypes import wintypes

    class BasicLimits(ctypes.Structure):
        _fields_ = (
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        )

    class ExtendedLimits(ctypes.Structure):
        _fields_ = (
            ("BasicLimitInformation", BasicLimits),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        )

    kernel32 = _kernel32()
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    limits = ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    process = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
    held = bool(
        process
        and kernel32.SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(limits), ctypes.sizeof(limits)
        )
        and kernel32.AssignProcessToJobObject(job, process)
    )
    if process:
        kernel32.CloseHandle(process)
    if not held:
        kernel32.CloseHandle(job)
        return None
    return int(job)


def _stop(process: subprocess.Popen[bytes]) -> None:
    process.kill()
    process.communicate()


def _decode(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", errors="replace")
