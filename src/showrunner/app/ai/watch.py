"""Whether the AI servers answer and which models they have, as last checked, and the one in use.

Plans are made on the window's thread and must never wait for a server, so they read the last answer (`status`), and
the window asks again in the background (`check`) once that answer is older than `FRESH_SECONDS`. An old answer stays
in use until a newer one arrives: the plan a user reviewed is not changed under them by an answer simply growing old.

The backend in use is the one the user prefers while it answers, else the first that answers; while none answers, the
preferred one, so the window names the server to start.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from showrunner.stages.subtitles import AiModels
from showrunner.stages.subtitles.prompt import DEFAULT_CONTEXT, DEFAULT_WINDOW
from showrunner.tools.ai import AiError, Backend

FRESH_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class AiStatus:
    backend: str  # the backend's id: its name in the strings and its dependency entry
    running: bool
    models: tuple[str, ...] = ()  # installed, sorted; empty while the server does not answer
    # Why the server did not answer, for the log; not part of the state, so another wording of the same error is no
    # change.
    detail: str = field(default="", compare=False)


class AiWatch:
    def __init__(self, backends: Sequence[Backend], preferred: Callable[[], str] = lambda: "") -> None:
        """`preferred` gives the name of the backend the user picked, or "" for none."""
        self.backends = tuple(backends)
        self.backend = self.backends[0]  # in use; read with `status`, which is its last answer
        self._preferred = preferred
        self._lock = threading.Lock()
        self._answers: dict[str, AiStatus] = {}
        self._status: AiStatus | None = None
        self._checked = 0.0
        self._asked = 0  # checks begun, numbered in the order they began
        # A server known to have ended, with the number of the last check begun before it ended: an answer of such a
        # check, still on its way, is from before the end and is not taken.
        self._ended: dict[str, int] = {}

    def status(self) -> AiStatus | None:
        """The last answer of the backend in use, however old; None before the first check has ended."""
        with self._lock:
            return self._status

    def answering(self) -> tuple[str, ...]:
        """The backends that answered the last check, in the order they are tried."""
        with self._lock:
            return tuple(name for name, status in self._answers.items() if status.running)

    def preferred(self) -> str:
        """The backend picked in Settings, or "" while none of the known ones is."""
        preferred = self._preferred()
        return preferred if preferred in (backend.name for backend in self.backends) else ""

    def ended(self, name: str) -> AiStatus | None:
        """The server `name` is known to have ended (the app stopped its own, or saw it die): its last answer is
        dropped now, so the plans and every view follow at once, and an answer asked before this is not taken for it.
        A check begun after this asks it again, so a server someone else runs there answers as before. Returns the
        answer of the backend in use now; None before the first check."""
        with self._lock:
            self._ended[name] = self._asked
            if name not in self._answers:
                return self._status
            self._answers[name] = AiStatus(name, False, detail="ended")
            return self._pick(self._preferred())

    def to_start(self) -> tuple[str, ...]:
        """The backends to name while none answers: the one picked in Settings, else every one, as any would do."""
        preferred = self._preferred()
        names = tuple(backend.name for backend in self.backends)
        return (preferred,) if preferred in names else names

    def stale(self) -> bool:
        with self._lock:
            return self._status is None or time.monotonic() - self._checked > FRESH_SECONDS

    def check(self) -> AiStatus:
        """Ask every server now; takes a second or so for each one that is stopped. Call it off the window's thread."""
        with self._lock:
            self._asked += 1
            number = self._asked
        answers = {backend.name: _ask(backend) for backend in self.backends}
        preferred = self._preferred()
        with self._lock:
            for name, before in self._ended.items():
                if number <= before and name in answers:
                    answers[name] = AiStatus(name, False, detail="ended")
            self._answers, self._checked = answers, time.monotonic()
            return self._pick(preferred)

    def choose(self) -> AiStatus | None:
        """The backend in use again after the preference changed, from the last answers: no server is asked."""
        preferred = self._preferred()
        with self._lock:
            return self._pick(preferred) if self._answers else None

    def _pick(self, preferred: str) -> AiStatus:
        """Called with the lock held, so `backend` and `status` change together."""
        names = [backend.name for backend in self.backends]
        running = [name for name in names if self._answers[name].running]
        if preferred in running or (not running and preferred in names):
            name = preferred
        else:
            name = running[0] if running else names[0]
        self.backend = self.backends[names.index(name)]
        self._status = self._answers[name]
        return self._status


def _ask(backend: Backend) -> AiStatus:
    try:
        return AiStatus(backend.name, True, tuple(backend.models()))
    except AiError as error:
        return AiStatus(backend.name, False, detail=str(error))


def ai_models(
    status: AiStatus | None, default: str, window: int = DEFAULT_WINDOW, context: int = DEFAULT_CONTEXT
) -> AiModels | None:
    """What the plans may use: the model chosen in Settings, the installed ones and the window a translation asks
    for at a time, or None while no server answers, which makes AI work unavailable."""
    if status is None or not status.running:
        return None
    return AiModels(default, status.models, window, context)
