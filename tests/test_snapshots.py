"""Named snapshots: save a healthy state, change things, restore it — without touching
the billing ledger or quota overrides."""

from __future__ import annotations

import subprocess
import sys

from sqlalchemy import func, select, text

from app import clock
from app.db import get_engine, get_session_factory
from app.genai import metering
from app.models import LlmUsage, Transfer
from app.seed import seed_state


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "bp.py", "snapshot", *args], capture_output=True, text=True)


def test_save_change_restore_round_trip() -> None:
    seed_state("S0", participants=1)
    saved = _run("save", "t_round", "--note", "test")
    assert saved.returncode == 0, saved.stdout + saved.stderr
    db = get_session_factory()()
    try:
        # change things a demo would change, and record billed usage after the save
        transfer = db.get(Transfer, "TRF-000118")
        transfer.status = "Cancelled"
        db.commit()
        next_run_before = db.execute(text('SELECT last_value FROM "bankpolicy".run_id_seq')).scalar()
        with metering.scope(user_id="USR-101", purpose="test-snapshot"):
            metering.record(call_type="chat", provider="test", model="m", prompt_tokens=10, completion_tokens=1, estimated_prompt=10, estimated_completion=1, status="ok")
        ledger_before = db.execute(select(func.count()).select_from(LlmUsage)).scalar_one()
        metering.set_quota(db, "USR-101", daily=12345, total=None, by="test")
    finally:
        db.close()

    restored = _run("restore", "t_round")
    assert restored.returncode == 0, restored.stdout + restored.stderr

    db = get_session_factory()()
    try:
        assert db.get(Transfer, "TRF-000118").status == "Pending"  # the demo change is gone
        assert db.execute(select(func.count()).select_from(LlmUsage)).scalar_one() == ledger_before  # ledger untouched
        assert metering.limits(db, "USR-101")["daily"] == 12345  # quota override kept
        # sequences rolled back to the snapshot, so new ids continue from there
        assert db.execute(text('SELECT last_value FROM "bankpolicy".run_id_seq')).scalar() <= next_run_before
        metering.set_quota(db, "USR-101", daily=None, total=None, by="test")
    finally:
        db.close()
    listed = _run("list")
    assert "t_round" in listed.stdout and "test" in listed.stdout
    assert _run("delete", "t_round").returncode == 0
    assert "no snapshot" in _run("delete", "t_round").stdout


def test_restore_refuses_unknown_names_and_bad_names() -> None:
    assert _run("restore", "does_not_exist").returncode == 1
    assert "lower-case" in _run("save", "Bad-Name").stdout


def test_restore_refuses_a_snapshot_from_another_migration() -> None:
    from app import snapshots

    with get_engine().begin() as conn:
        snapshots.save(conn, "t_old")
        conn.execute(text("""UPDATE "bankpolicy_snap_t_old"._snapshot SET meta = jsonb_set(meta, '{revision}', '"0001_phase_a"')"""))
    result = _run("restore", "t_old")
    assert result.returncode == 1 and "save a new one" in result.stdout
    with get_engine().begin() as conn:
        snapshots.delete(conn, "t_old")
