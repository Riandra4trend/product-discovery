"""The assistant turn: interpret → resolve → render, with conversation memory and a fallback."""

import logging
import time
from collections.abc import Callable

from pydantic import BaseModel

from paperlane.assistant.interpretation import (
    ConversationTurn,
    Interpretation,
    Interpreter,
    InterpreterContext,
    InterpreterError,
)
from paperlane.assistant.render import presented_options, render_reply
from paperlane.assistant.resolve import Resolution, resolve
from paperlane.assistant.sessions import SessionStore
from paperlane.catalog import Catalog

logger = logging.getLogger(__name__)

CatalogSource = Callable[[], Catalog]


class AssistantReply(BaseModel):
    session_id: str
    reply: str
    interpreter: str
    interpretation: Interpretation
    resolution: Resolution
    catalog_run_id: int


class Assistant:
    def __init__(
        self,
        catalog: CatalogSource,
        interpreter: Interpreter,
        *,
        fallback: Interpreter | None = None,
        sessions: SessionStore | None = None,
    ) -> None:
        self._catalog = catalog
        self._interpreter = interpreter
        self._fallback = fallback
        self._sessions = sessions or SessionStore()

    @property
    def interpreter_name(self) -> str:
        return self._interpreter.name

    def respond(self, message: str, session_id: str | None = None) -> AssistantReply:
        started = time.perf_counter()
        catalog = self._catalog()
        session = self._sessions.load(session_id)
        context = InterpreterContext(
            previous=session.interpretation,
            presented=tuple(session.presented),
            history=tuple(session.turns),
            vocabulary=catalog.vocabulary(),
        )
        interpretation, interpreter = self._interpret(message, context)
        resolution = resolve(interpretation, catalog)
        reply = render_reply(resolution, interpretation, catalog)

        session.turns += [
            ConversationTurn(role="customer", text=message),
            ConversationTurn(role="assistant", text=reply),
        ]
        session.interpretation = interpretation
        session.presented = list(presented_options(resolution))
        self._sessions.save(session)

        logger.info(
            "chat turn",
            extra={
                "session_id": session.session_id,
                "interpreter": interpreter,
                "outcomes": [item.outcome.value for item in resolution.items],
                "quote_total": str(resolution.quote.total) if resolution.quote else None,
                "latency_ms": round((time.perf_counter() - started) * 1000),
                "catalog_run_id": catalog.snapshot.run_id,
            },
        )
        return AssistantReply(
            session_id=session.session_id,
            reply=reply,
            interpreter=interpreter,
            interpretation=interpretation,
            resolution=resolution,
            catalog_run_id=catalog.snapshot.run_id,
        )

    def _interpret(self, message: str, context: InterpreterContext) -> tuple[Interpretation, str]:
        try:
            return self._interpreter.interpret(message, context), self._interpreter.name
        except InterpreterError:
            if self._fallback is None:
                raise
            logger.warning("interpreter failed; using fallback", exc_info=True)
            return self._fallback.interpret(message, context), f"{self._fallback.name} (fallback)"
