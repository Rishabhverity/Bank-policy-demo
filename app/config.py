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
    # Show fault switches, pack names and fault codes to participants. On while the
    # course is being built; set BP_SHOW_FAULTS=false for a course, so learners see
    # only the exercise (Seeded Defects Note O7). The trainer always sees them.
    show_faults: bool = True

    # Model gateway (book §5.1 LLM Gateway, §19.1 reproducibility record). The client
    # speaks the OpenAI-compatible protocol; "stub" is a deterministic local model for
    # automated tests and for environments with no model available.
    llm_provider: Literal["openai", "stub"] = "stub"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = "qwen2.5:7b"
    embed_model: str = "mxbai-embed-large"
    llm_timeout_seconds: float = 90.0
    temperature: float = 0.2
    top_p: float = 0.9
    max_output_tokens: int = 512
    context_window: int = 128_000
    prompt_budget_ratio: float = 0.80
    top_k: int = 5
    # Lexical is the healthy baseline the exercises are measured against; vector and
    # hybrid need chunk embeddings (`bp ingest`) and are a participant override.
    retrieval_strategy: Literal["hybrid", "vector", "lexical"] = "lexical"
    # Rate card (NFR-08 and billing), in BP_BILLING_CURRENCY per 1,000 tokens. The
    # defaults are illustrative; set the real model's prices per deployment. A new
    # BP_RATE_CARD name is stamped on every ledger row priced with it.
    rate_card: str = "training-rate-card-v1"
    price_in_per_1k: float = 0.0005
    price_out_per_1k: float = 0.0015
    price_embed_per_1k: float | None = None  # embedding input; empty = price_in_per_1k
    billing_currency: str = "USD"

    # Evaluation frameworks (Ragas, DeepEval, promptfoo). They run in the optional
    # eval-runner container and call the model only through this app's metered judge
    # endpoint (/api/v1/llm), so judge tokens are billed and quota-checked like any call.
    judge_model: str = ""  # empty = BP_LLM_MODEL; a larger model gives steadier scores
    judge_temperature: float = 0.0
    eval_runner_url: str = ""  # e.g. http://eval-runner:8090; empty = no runner
    eval_callback_base_url: str = "http://127.0.0.1:8080"  # how the runner reaches this app
    # Shared secret the app sends to the runner on every job (header X-Eval-Secret); the
    # runner refuses jobs without it when it has one set. Required in production when a
    # runner is configured.
    eval_runner_secret: str = ""
    eval_max_running_jobs: int = 2  # per person: dataset builds plus evaluation jobs
    # The public https origin participants use. Downloaded test files point here rather
    # than at the request's Host header. Empty = the request's own base URL (development).
    public_base_url: str = ""

    # Per-candidate token quotas; 0 = unlimited. A day is a calendar day in BP_TIMEZONE.
    # Trainers can override them per person with `bp quota`.
    quota_tokens_per_day: int = 0
    quota_tokens_total: int = 0
    quota_exempt_roles: str = "team_lead"

    # Test case generator. 0 generations means unlimited. Trainers in quota_exempt_roles
    # have no generation cap. Rate-card prices stay a deployment setting.
    testgen_enabled: bool = True
    testgen_limit: int = 30
    testgen_max_output_tokens: int = 4000

    # development | production. Production refuses unsafe settings at start-up: the
    # stub model, the default secret key and the shared sandbox password.
    environment: Literal["development", "production"] = "development"
    # sandbox: every account uses the README sandbox password. generated: each account
    # gets its own, written to credentials_file. Empty: generated in production.
    passwords: Literal["sandbox", "generated"] | None = None
    usage_export_dir: str = "exports/usage"
    credentials_file: str = "exports/participant-credentials.csv"

    @field_validator("passwords", mode="before")
    @classmethod
    def empty_passwords_to_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("price_embed_per_1k", mode="before")
    @classmethod
    def empty_price_to_none(cls, value: object) -> object:
        return None if value == "" else value

    @property
    def embed_price_per_1k(self) -> float:
        return self.price_in_per_1k if self.price_embed_per_1k is None else self.price_embed_per_1k

    @property
    def effective_judge_model(self) -> str:
        return self.judge_model or self.llm_model

    @property
    def quota_exempt(self) -> set[str]:
        return {r.strip() for r in self.quota_exempt_roles.split(",") if r.strip()}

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
