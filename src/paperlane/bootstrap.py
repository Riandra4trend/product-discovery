"""Composition root: build the store, the live catalog and the assistant from settings."""

import threading

from paperlane.assistant.interpretation import Interpreter
from paperlane.assistant.rules import RuleInterpreter
from paperlane.assistant.service import Assistant, CatalogSource
from paperlane.catalog import Catalog
from paperlane.config import InterpreterChoice, Settings
from paperlane.store import CatalogStore


class CatalogNotReadyError(RuntimeError):
    """No crawl has completed yet."""


class LiveCatalog:
    """The newest published snapshot. Reloads only when a new crawl completes, so a refresh
    run from the CLI reaches a running server without a restart."""

    def __init__(self, store: CatalogStore) -> None:
        self._store = store
        self._catalog: Catalog | None = None
        self._lock = threading.Lock()

    def __call__(self) -> Catalog:
        snapshot = self._store.active_snapshot()
        if snapshot is None:
            raise CatalogNotReadyError("no catalog yet: run `paperlane ingest` first")
        with self._lock:
            catalog = self._catalog
            if catalog is None or catalog.snapshot.run_id != snapshot.run_id:
                catalog = self._store.load_catalog()
                if catalog is None:
                    raise CatalogNotReadyError("no catalog yet: run `paperlane ingest` first")
                self._catalog = catalog
            return catalog


def build_interpreters(
    settings: Settings, choice: InterpreterChoice | None = None
) -> tuple[Interpreter, Interpreter | None]:
    """(primary, fallback). 'auto' uses Claude when a key is configured, with rules as fallback."""
    choice = choice or settings.interpreter
    key = settings.anthropic_api_key
    if choice is InterpreterChoice.RULES or (choice is InterpreterChoice.AUTO and key is None):
        return RuleInterpreter(), None
    if key is None:
        raise ValueError("the LLM interpreter needs ANTHROPIC_API_KEY (see .env.example)")
    # Imported here: the SDK takes seconds to import, and rules-only commands never need it.
    import anthropic

    from paperlane.assistant.llm import ClaudeInterpreter

    client = anthropic.Anthropic(
        api_key=key.get_secret_value(), timeout=settings.llm_timeout_seconds, max_retries=2
    )
    llm = ClaudeInterpreter(client, settings.llm_model)
    return llm, RuleInterpreter() if choice is InterpreterChoice.AUTO else None


def build_assistant(
    settings: Settings, catalog: CatalogSource, choice: InterpreterChoice | None = None
) -> Assistant:
    primary, fallback = build_interpreters(settings, choice)
    return Assistant(catalog, primary, fallback=fallback)
