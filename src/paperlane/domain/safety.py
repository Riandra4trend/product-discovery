"""Treat scraped web text as data. Shared by ingestion (to flag) and prompts (to filter)."""

import re

_INSTRUCTION_LIKE = re.compile(
    r"\b(?:ignore|disregard|forget)\b[^.]{0,60}\b(?:instructions?|prompts?|rules)\b"
    r"|\b(?:ai|shopping|language[- ]model) assistants?\b|\bsystem prompt\b",
    re.IGNORECASE,
)
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


def looks_like_instructions(text: str) -> bool:
    """Heuristic for text addressed to an AI rather than to a customer."""
    return bool(_INSTRUCTION_LIKE.search(text))


def safe_label(text: str, *, max_length: int = 80) -> str | None:
    """A short single-line value fit to show a model, or ``None`` if it reads like instructions."""
    cleaned = _CONTROL_CHARACTERS.sub(" ", text).strip()[:max_length]
    return None if not cleaned or looks_like_instructions(cleaned) else cleaned
