"""Runtime configuration from environment variables or a ``.env`` file."""

from enum import StrEnum
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class InterpreterChoice(StrEnum):
    AUTO = "auto"  # Claude when ANTHROPIC_API_KEY is set (rules as fallback), otherwise rules
    LLM = "llm"
    RULES = "rules"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PAPERLANE_", env_file=".env", extra="ignore")

    db_path: Path = Path("data/paperlane.db")
    site_url: str = "http://localhost:8000/paperlane/"
    # PaperLane permits automated crawling up to 2 requests per second; robots.txt may ask for less.
    max_requests_per_second: float = Field(default=2.0, gt=0, le=2.0)
    request_timeout_seconds: float = Field(default=15.0, gt=0)
    user_agent: str = "PaperLaneCatalogBot/0.1 (+product-discovery assessment)"
    # Mirrors assets/tiers.js, which loads volume prices from this path relative to the site root.
    pricing_path_template: str = "api/pricing/{sku}.json"

    interpreter: InterpreterChoice = InterpreterChoice.AUTO
    llm_model: str = "claude-sonnet-5-5"
    llm_timeout_seconds: float = Field(default=30.0, gt=0)
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
