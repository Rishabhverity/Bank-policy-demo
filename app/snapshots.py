"""Named snapshots of the whole application state, for demos and course days.

`bp snapshot save demo` copies every application table into its own schema in the
same database (`<schema>_snap_demo`), with the values of the id sequences and the
migration revision. `bp snapshot restore demo` puts that state back in one
transaction, in seconds — after a demo has cancelled transfers, raised cases, switched
faults on or built datasets.

Two things are never part of a snapshot:
- the billing ledger (`llm_usage`) and its sequence: restoring must neither erase nor
  duplicate billed usage;
- per-person quota overrides (`lab_settings` keys `quota:…`): billing configuration,
  kept as they are now, like `bp reset` does.

Restore refuses if the migration revision differs from the snapshot's: rows saved under
another schema shape would not fit. Everyone signs in again after a restore, as after a
reset, and background jobs running at that moment are lost.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.config import get_settings

EXCLUDED_TABLES = {"llm_usage", "alembic_version"}
EXCLUDED_SEQUENCE_PREFIXES = ("llm_usage",)
KEPT_SETTING_PREFIXES = ("quota:",)
_NAME = re.compile(r"^[a-z0-9_]{1,40}$")


def _schema() -> str:
    return get_settings().db_schema


def snapshot_schema(name: str) -> str:
    if not _NAME.match(name):
        raise ValueError("A snapshot name uses lower-case letters, digits and underscores only (at most 40).")
    return f"{_schema()}_snap_{name}"


def _tables(conn: Connection) -> list[str]:
    """Application tables in foreign-key order (parents first)."""
    from app.db import Base

    import app.models  # noqa: F401  (registers every table)

    return [t.name for t in Base.metadata.sorted_tables if t.name not in EXCLUDED_TABLES]


def _sequences(conn: Connection, schema: str) -> list[str]:
    rows = conn.execute(text("SELECT sequence_name FROM information_schema.sequences WHERE sequence_schema = :s ORDER BY 1"), {"s": schema})
    return [r[0] for r in rows if not r[0].startswith(EXCLUDED_SEQUENCE_PREFIXES)]


def _revision(conn: Connection) -> str | None:
    return conn.execute(text(f'SELECT version_num FROM "{_schema()}".alembic_version')).scalar()


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def save(conn: Connection, name: str, *, by: str = "bp snapshot", note: str = "") -> dict[str, Any]:
    from app import clock

    source, target = _schema(), snapshot_schema(name)
    conn.execute(text(f"DROP SCHEMA IF EXISTS {_q(target)} CASCADE"))
    conn.execute(text(f"CREATE SCHEMA {_q(target)}"))
    counts = {}
    for table in _tables(conn):
        conn.execute(text(f"CREATE TABLE {_q(target)}.{_q(table)} AS TABLE {_q(source)}.{_q(table)}"))
        counts[table] = conn.execute(text(f"SELECT count(*) FROM {_q(target)}.{_q(table)}")).scalar()
    sequences = {}
    for seq in _sequences(conn, source):
        row = conn.execute(text(f"SELECT last_value, is_called FROM {_q(source)}.{_q(seq)}")).one()
        sequences[seq] = {"last_value": int(row.last_value), "is_called": bool(row.is_called)}
    meta = {"name": name, "saved_at": clock.wall_now().isoformat(), "saved_by": by, "note": note, "revision": _revision(conn), "rows": counts, "sequences": sequences}
    conn.execute(text(f"CREATE TABLE {_q(target)}._snapshot (meta jsonb NOT NULL)"))
    conn.execute(text(f"INSERT INTO {_q(target)}._snapshot (meta) VALUES (CAST(:m AS jsonb))"), {"m": _json(meta)})
    return meta


def _json(value: Any) -> str:
    import json

    return json.dumps(value)


def info(conn: Connection, name: str) -> dict[str, Any] | None:
    target = snapshot_schema(name)
    exists = conn.execute(text("SELECT 1 FROM information_schema.tables WHERE table_schema = :s AND table_name = '_snapshot'"), {"s": target}).scalar()
    if not exists:
        return None
    return conn.execute(text(f"SELECT meta FROM {_q(target)}._snapshot")).scalar()


def listing(conn: Connection) -> list[dict[str, Any]]:
    prefix = f"{_schema()}_snap_"
    rows = conn.execute(text("SELECT schema_name FROM information_schema.schemata WHERE schema_name LIKE :p ORDER BY 1"), {"p": prefix.replace("_", r"\_") + "%"})
    out = []
    for (schema_name,) in rows:
        meta = info(conn, schema_name[len(prefix):])
        if meta:
            out.append(meta)
    return out


def restore(conn: Connection, name: str) -> dict[str, Any]:
    meta = info(conn, name)
    if meta is None:
        raise ValueError(f"No snapshot named {name!r}. Saved: {', '.join(m['name'] for m in listing(conn)) or 'none'}.")
    current = _revision(conn)
    if meta["revision"] != current:
        raise ValueError(f"Snapshot {name!r} was saved at migration {meta['revision']}, the database is at {current}: save a new one.")
    source, target = snapshot_schema(name), _schema()
    tables = _tables(conn)
    kept = conn.execute(
        text(f"SELECT key, value, updated_at, updated_by FROM {_q(target)}.lab_settings WHERE " + " OR ".join(f"key LIKE '{p}%'" for p in KEPT_SETTING_PREFIXES))
    ).all()
    conn.execute(text("TRUNCATE " + ", ".join(f"{_q(target)}.{_q(t)}" for t in tables) + " CASCADE"))
    for table in tables:  # parents first, so foreign keys hold
        columns = [r[0] for r in conn.execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_schema = :s AND table_name = :t ORDER BY ordinal_position"),
            {"s": source, "t": table},
        )]
        cols = ", ".join(_q(c) for c in columns)
        conn.execute(text(f"INSERT INTO {_q(target)}.{_q(table)} ({cols}) SELECT {cols} FROM {_q(source)}.{_q(table)}"))
    for key, value, updated_at, updated_by in kept:  # quota overrides stay as they are now
        conn.execute(text(f"DELETE FROM {_q(target)}.lab_settings WHERE key = :k"), {"k": key})
        conn.execute(
            text(f"INSERT INTO {_q(target)}.lab_settings (key, value, updated_at, updated_by) VALUES (:k, CAST(:v AS jsonb), :u, :b)"),
            {"k": key, "v": _json(value), "u": updated_at, "b": updated_by},
        )
    for seq, state in meta["sequences"].items():
        conn.execute(text("SELECT setval(CAST(:seq AS regclass), :value, :called)"), {"seq": f"{_q(target)}.{_q(seq)}", "value": state["last_value"], "called": state["is_called"]})
    return meta


def delete(conn: Connection, name: str) -> bool:
    if info(conn, name) is None:
        return False
    conn.execute(text(f"DROP SCHEMA {_q(snapshot_schema(name))} CASCADE"))
    return True
