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
    fixed_now: str | None = "2026-10-01T09:00:00+05:30"
    timezone: str = "Asia/Kolkata"
    secret_key: str
    base_path: str = ""
    auto_migrate: bool = False
    log_level: str = "info"
    state: str = "S0"
    defects: str = ""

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
