"""Sign-in passwords for seeded accounts.

Development and tests use the documented sandbox password for every account. A
deployment (BP_PASSWORDS=generated, the default when BP_ENVIRONMENT=production) gives
every account its own random password, so usage billed to a login belongs to the one
person who holds it. Generated passwords are kept in BP_CREDENTIALS_FILE (a CSV the
trainer hands out, readable only by its owner) and reused on every reseed or reset,
so a reset never locks a cohort out mid-course. Delete a row, or run
`bp set-password`, to issue a new password.
"""

from __future__ import annotations

import csv
import os
import secrets
from pathlib import Path

from app.config import get_settings

SANDBOX_PASSWORD = "sandbox-pass"
FIELDS = ("username", "user_id", "display_name", "role", "password")
# No look-alike characters (0/O, 1/l/I): passwords are read off a printed sheet.
_ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generated() -> bool:
    s = get_settings()
    policy = s.passwords or ("generated" if s.environment == "production" else "sandbox")
    return policy == "generated"


def new_password(length: int = 14) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def _path() -> Path:
    return Path(get_settings().credentials_file)


def load() -> dict[str, dict[str, str]]:
    path = _path()
    if not path.exists():
        return {}
    with path.open(newline="", encoding="utf-8") as handle:
        return {row["username"]: row for row in csv.DictReader(handle)}


def save(rows: dict[str, dict[str, str]]) -> Path:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        for username in sorted(rows):
            writer.writerow({k: rows[username].get(k, "") for k in FIELDS})
    os.replace(tmp, path)
    return path


class Issuer:
    """Hands out passwords during one seed run and records the generated ones."""

    def __init__(self) -> None:
        self.generated = generated()
        self.rows = load() if self.generated else {}
        self.changed = False

    def password_for(self, user, *, rotate: bool = False) -> str:
        if not self.generated:
            return SANDBOX_PASSWORD
        row = self.rows.get(user.username)
        if row is None or rotate or not row.get("password"):
            row = {"password": new_password()}
            self.changed = True
        row.update(username=user.username, user_id=user.user_id, display_name=user.display_name, role=user.role)
        self.rows[user.username] = row
        return row["password"]

    def finish(self) -> Path | None:
        if self.generated and (self.changed or not _path().exists()):
            return save(self.rows)
        return _path() if self.generated else None
