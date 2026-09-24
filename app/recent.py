"""Recently viewed transfers, kept in the signed session."""

from __future__ import annotations

from starlette.requests import Request

SESSION_KEY = "recent_transfers"

#: How many ids the session remembers; the dashboard shows the first four.
HISTORY_LIMIT = 8


def remember_transfer(request: Request, transfer_id: str) -> None:
    history = [item for item in recent_transfer_ids(request) if item != transfer_id]
    history.insert(0, transfer_id)
    request.session[SESSION_KEY] = history[:HISTORY_LIMIT]


def recent_transfer_ids(request: Request) -> list[str]:
    stored = request.session.get(SESSION_KEY)
    if not isinstance(stored, list):
        return []
    return [item for item in stored if isinstance(item, str)]
