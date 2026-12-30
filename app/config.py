"""Application settings from environment variables."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Mode = Literal["conventional", "rag", "agent", "multi_agent"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_prefix="BP_",
        extra="ignore",
    )

    database_url: str
    db_schema: str = "bankpolicy"
    mode: Mode = "conventional"
    fixed_now: str | None = None
    timezone: str = "Asia/Kolkata"
    secret_key: str
    base_path: str = ""
    auto_migrate: bool = False
    log_level: str = "info"
    state: str = "S0"
    defects: str = ""
    llm_base_url: str = ""
    llm_api_key: str = ""
    chat_model: str = "llama3.2:latest"
    embedding_model: str = "nomic-embed-text"
    rag_top_k: int = Field(default=5, ge=1, le=50)
    # Local query embed avoids Ollama chat/embed model swaps.
    # Fast path skips the LLM for known domains (off by default for better wording).
    rag_local_query_embed: bool = True
    rag_fast_path: bool = False
    chat_max_tokens: int = Field(default=350, ge=64, le=2048)
    chat_timeout_sec: int = Field(default=120, ge=5, le=300)

    @field_validator("mode")
    @classmethod
    def validate_mode(cls, value: str) -> str:
        allowed = {"conventional", "rag", "agent", "multi_agent"}
        if value not in allowed:
            raise ValueError(f"Unknown BP_MODE={value!r}; expected one of {sorted(allowed)}")
        return value

    @field_validator("fixed_now", mode="before")
    @classmethod
    def empty_fixed_now_to_none(cls, value: object) -> object:
        if value == "":
            return None
        return value

    @property
    def active_defects(self) -> list[str]:
        if not self.defects.strip():
            return []
        return [item.strip() for item in self.defects.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
