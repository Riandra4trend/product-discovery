"""Conversation memory: the latest interpretation, the options shown, and recent turns.

Kept in process memory with an idle timeout and a size cap. Behind LINE or WhatsApp this would
move to Redis keyed by the channel's user id; the interface stays the same.
"""

import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable

from pydantic import BaseModel, Field

from paperlane.assistant.interpretation import ConversationTurn, Interpretation, PresentedOption

MAX_TURNS_KEPT = 20


class SessionState(BaseModel):
    session_id: str
    turns: list[ConversationTurn] = Field(default_factory=list)
    interpretation: Interpretation | None = None
    presented: list[PresentedOption] = Field(default_factory=list)


class SessionStore:
    def __init__(
        self,
        *,
        idle_timeout_seconds: float = 3600,
        max_sessions: int = 10_000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._idle_timeout = idle_timeout_seconds
        self._max_sessions = max_sessions
        self._clock = clock
        self._sessions: OrderedDict[str, tuple[float, SessionState]] = OrderedDict()
        self._lock = threading.Lock()

    def load(self, session_id: str | None) -> SessionState:
        """The stored session, or a fresh one for an unknown or expired id."""
        with self._lock:
            entry = self._sessions.get(session_id) if session_id else None
            if entry and self._clock() - entry[0] <= self._idle_timeout:
                return entry[1].model_copy(deep=True)
        return SessionState(session_id=session_id or uuid.uuid4().hex)

    def save(self, state: SessionState) -> None:
        state.turns = state.turns[-MAX_TURNS_KEPT:]
        with self._lock:
            now = self._clock()
            self._sessions[state.session_id] = (now, state.model_copy(deep=True))
            self._sessions.move_to_end(state.session_id)
            while self._sessions:
                oldest_id, (last_seen, _) = next(iter(self._sessions.items()))
                if (
                    len(self._sessions) <= self._max_sessions
                    and now - last_seen <= self._idle_timeout
                ):
                    break
                del self._sessions[oldest_id]
