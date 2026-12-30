"""Ask path: delegates to fixed-flow Policy RAG; keeps HTML helpers."""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from app.auth import SessionUser
from app.models import RunRecord
from app.rag.generate import answer_html as _answer_html
from app.rag.schemas import MARKER as POLICY_MARKER
from app.rag.schemas import PROMPT_VERSION as POLICY_PROMPT_VERSION
from app.rag.service import ask_policy, load_run as _load_run

MARKER = POLICY_MARKER
PROMPT_VERSION = POLICY_PROMPT_VERSION
MODEL_PROFILE = "pinned-chat-a · deterministic-local"


def ask(
    db: Session,
    user: SessionUser,
    question: str,
    *,
    request_id: str,
    mode: str,
    commit: bool = True,
    chat_history: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return ask_policy(
        db,
        user,
        question,
        request_id=request_id,
        mode=mode,
        commit=commit,
        chat_history=chat_history,
    )


def answer_html(text: str) -> str:
    return _answer_html(text)


def load_run(db: Session, run_id: str) -> RunRecord | None:
    return _load_run(db, run_id)
