"""Background Lab jobs (repeat runner, session replay, isolation probe) run in threads
inside the app process. A restart kills them, so on start-up any job still marked
running is marked interrupted: its page stops refreshing and says to start it again.
Model calls it made before the restart stay in the billing ledger."""

from __future__ import annotations

import logging

from sqlalchemy import select

from app import clock

logger = logging.getLogger("bankpolicy.jobs")

# Evaluation jobs ("eval-job") run in the separate eval-runner, so an app restart does
# not stop them; dataset builds run here and do stop.
BACKGROUND_KINDS = ("repeat", "replay", "isolation", "eval-dataset")


def mark_interrupted() -> int:
    from app.db import get_session_factory
    from app.models import RunRecord

    session = get_session_factory()()
    try:
        rows = session.execute(select(RunRecord).where(RunRecord.kind.in_(BACKGROUND_KINDS))).scalars()
        count = 0
        for record in rows:
            payload = dict(record.payload or {})
            if payload.get("status") != "running":
                continue
            payload["status"] = "interrupted"
            payload["interrupted_at"] = clock.wall_now().isoformat()
            payload["interrupted_reason"] = "The server restarted while this job was running. Start it again."
            record.payload = payload
            count += 1
        session.commit()
        if count:
            logger.warning("marked %d background job(s) interrupted after a restart", count)
        return count
    finally:
        session.close()
