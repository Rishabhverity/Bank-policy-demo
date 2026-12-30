"""CLI entrypoint: bp migrate | seed | reset | capabilities | export-requirements."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import click
import yaml
from alembic import command
from alembic.config import Config
from sqlalchemy import text

from app.config import get_settings
from app.db import Base, ensure_schema, get_engine, get_session_factory


def _alembic_config() -> Config:
    settings = get_settings()
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", settings.database_url)
    return cfg


@click.group()
def cli() -> None:
    """BankPolicy Copilot operations."""


@cli.command("migrate")
def migrate() -> None:
    """Apply Alembic migrations to head."""
    ensure_schema()
    command.upgrade(_alembic_config(), "head")
    click.echo("migrations at head")


@cli.command("seed")
@click.option("--state", default="S0", show_default=True)
@click.option("--participants", default=0, show_default=True, help="Create course logins p01..pNN.")
def seed(state: str, participants: int) -> None:
    """Seed a named state. Idempotent."""
    from app.seed import seed_state

    try:
        result = seed_state(state, participants=participants)
    except ValueError as exc:
        click.echo(str(exc))
        sys.exit(1)
    click.echo(
        f"seeded state {state}: "
        f"{result['users_created']} users created, {result['users_updated']} refreshed, "
        f"{result['customers']} customers, {result['accounts']} accounts, "
        f"{result['transfers']} transfers, {result['checks']} eligibility checks, "
        f"{result['cases']} cases, {result['policies']} policies, "
        f"{result['policy_versions']} policy versions, {result['templates']} templates, "
        f"{result.get('chunks', 0)} chunks, "
        f"{result.get('audit', 0)} audit entries, "
        f"{result['pruned']} rows pruned, "
        f"{result.get('participants', 0)} participant logins"
    )
    click.echo("note: seeding removes every assistant run and conversation; participants' workspaces and logins are kept.")
    _credentials_note(result)


def _credentials_note(result: dict) -> None:
    if result.get("credentials_file"):
        click.echo(f"passwords: each account has its own; hand them out from {result['credentials_file']} (owner-only file).")
    else:
        click.echo("passwords: every account uses the sandbox password (development). Set BP_PASSWORDS=generated for a course.")


def kept_by_reset(key: str, keep_local_rules: bool) -> bool:
    """Which Lab settings survive a reset: quota overrides (billing configuration, kept
    like the ledger) and, unless dropped, the trainer's local rules. Everything else is
    course state built from runs (the HO-6.5 frozen baseline and assignments, the last
    readiness report) and goes with the runs it points at."""
    from app.genai.metering import QUOTA_KEY
    from app.genai.workspace import LOCAL_RULES_KEY

    return key.startswith(QUOTA_KEY) or (keep_local_rules and key == LOCAL_RULES_KEY)


@cli.command("reset")
@click.option("--state", default="S0", show_default=True)
@click.option("--participants", default=0, show_default=True, help="Recreate course logins p01..pNN and their agent fixtures.")
@click.option(
    "--keep-local-rules/--drop-local-rules",
    default=True,
    show_default=True,
    help="Keep the trainer's edited local rules (Lab) across the reset.",
)
def reset(state: str, participants: int, keep_local_rules: bool) -> None:
    """Drop schema content and reseed the named state.

    Removes every run, conversation, participant workspace and participant login, and
    the Lab state built from them (HO-6.5 frozen baseline and assignments, the last
    readiness report). The model-usage (billing) ledger and quota overrides are never
    removed. Use --participants N to recreate the course logins; the trainer's local
    rules are kept unless --drop-local-rules is given.
    """
    from app.genai.workspace import LOCAL_RULES_KEY
    from app.models import LabSetting
    from app.seed import KNOWN_STATES, seed_state

    if state not in KNOWN_STATES:
        click.echo(f"Unknown state {state!r}; expected one of {list(KNOWN_STATES)}")
        sys.exit(1)

    ensure_schema()
    settings = get_settings()
    engine = get_engine()
    schema = settings.db_schema

    # Ensure tables exist, keep what the trainer authored, then truncate every table.
    Base.metadata.create_all(bind=engine)
    session = get_session_factory()()
    try:
        kept = [
            (row.key, row.value, row.updated_at, row.updated_by)
            for row in session.query(LabSetting)
            if kept_by_reset(row.key, keep_local_rules)
        ]
        rules_kept = any(key == LOCAL_RULES_KEY for key, *_ in kept)
        # The model-usage ledger is billing data: a reset never touches it.
        tables = [t for t in reversed(Base.metadata.sorted_tables) if t.name != "llm_usage"]
        for table in tables:
            session.execute(text(f'TRUNCATE TABLE "{schema}"."{table.name}" CASCADE'))
        for key, value, updated_at, updated_by in kept:
            session.add(LabSetting(key=key, value=value, updated_at=updated_at, updated_by=updated_by))
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()

    result = seed_state(state, participants=participants)
    click.echo(
        f"reset to {state}: "
        f"{result['customers']} customers, {result['transfers']} transfers, "
        f"{result['cases']} cases, {result.get('chunks', 0)} chunks, "
        f"{result.get('participants', 0)} participant logins, "
        f"local rules {'kept' if rules_kept else ('dropped' if not keep_local_rules else 'at defaults')}"
    )
    if not participants:
        click.echo("note: no participant logins exist now; rerun with --participants N for a course.")
    _credentials_note(result)
    click.echo("note: anyone signed in before the reset must sign in again.")


@cli.command("ingest")
@click.option("--corpus", "corpus_id", default=None, help="One corpus id (live or a pack). Default: all.")
@click.option("--embed/--no-embed", default=True, show_default=True, help="Compute embeddings through the gateway.")
def ingest(corpus_id: str | None, embed: bool) -> None:
    """Re-index the live corpus and fixture packs (book §16)."""
    from app.genai import corpus as corpus_store
    from app.genai.ingestion import ingest as ingest_one

    session = get_session_factory()()
    try:
        for cid in [corpus_id] if corpus_id else corpus_store.corpus_ids():
            run = ingest_one(session, cid, embed=embed)
            click.echo(
                f"{run.ingestion_id} {cid}: {run.stats['documents_indexed']}/{run.stats['documents_in_manifest']} "
                f"documents, {run.stats['chunks']} chunks, {run.stats['errors']} errors, embeddings {run.stats['embedding']}"
            )
    finally:
        session.close()


@cli.command("usage")
@click.option("--from", "date_from", default=None, help="First day, YYYY-MM-DD (display timezone). Default: today.")
@click.option("--to", "date_to", default=None, help="Last day, YYYY-MM-DD, inclusive. Default: same as --from.")
@click.option("--csv", "as_csv", is_flag=True, help="Print every metered call as CSV instead of the per-candidate summary.")
def usage(date_from: str | None, date_to: str | None, as_csv: bool) -> None:
    """Model tokens per candidate over a period (billing)."""
    from app.genai import usage_report

    session = get_session_factory()()
    try:
        start, end, label = usage_report.window(date_from, date_to)
        if as_csv:
            click.echo(usage_report.calls_csv(session, start, end), nl=False)
            return
        click.echo(usage_report.summary_csv(session, start, end), nl=False)
    finally:
        session.close()


@cli.command("usage-export")
@click.option("--date", "day", default=None, help="Day to export, YYYY-MM-DD (display timezone). Default: yesterday.")
@click.option("--out", "out_dir", default=None, help="Directory. Default: BP_USAGE_EXPORT_DIR.")
@click.option("--force", is_flag=True, help="Overwrite an existing export for that day.")
def usage_export(day: str | None, out_dir: str | None, force: bool) -> None:
    """Write one day's billing files: per-candidate summary, every call, and checksums.

    Run it daily from cron after midnight (display timezone). An export that already
    exists is never overwritten without --force, so files sent to billing stay as sent."""
    import hashlib
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from app import clock
    from app.genai import usage_report

    settings = get_settings()
    if day is None:
        day = (clock.wall_now().astimezone(ZoneInfo(settings.timezone)).date() - timedelta(days=1)).isoformat()
    directory = Path(out_dir or settings.usage_export_dir)
    directory.mkdir(parents=True, exist_ok=True)
    files = {directory / f"usage-summary-{day}.csv": "summary", directory / f"usage-calls-{day}.csv": "calls"}
    if not force and any(path.exists() for path in files):
        click.echo(f"export for {day} already exists in {directory}; use --force to overwrite")
        sys.exit(1)
    session = get_session_factory()()
    try:
        start, end, _ = usage_report.window(day, day)
        lines = []
        for path, kind in files.items():
            body = usage_report.summary_csv(session, start, end) if kind == "summary" else usage_report.calls_csv(session, start, end)
            path.write_text(body, encoding="utf-8")
            lines.append(f"{hashlib.sha256(body.encode('utf-8')).hexdigest()}  {path.name}")
        (directory / f"usage-{day}.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")
    finally:
        session.close()
    click.echo(f"exported {day} to {directory}")


@cli.command("quota")
@click.option("--user", "who", default=None, help="Username or user id. Omit to list everyone's quota.")
@click.option("--daily", type=int, default=None, help="Tokens per day for this person (0 = unlimited).")
@click.option("--total", type=int, default=None, help="Tokens in total for this person (0 = unlimited).")
@click.option("--clear", is_flag=True, help="Remove this person's override; the environment default applies.")
def quota(who: str | None, daily: int | None, total: int | None, clear: bool) -> None:
    """Show or set per-candidate token quotas (defaults: BP_QUOTA_TOKENS_PER_DAY / _TOTAL)."""
    from sqlalchemy import or_, select

    from app.genai import metering
    from app.models import User

    session = get_session_factory()()
    try:
        if who is None:
            settings = get_settings()
            click.echo(f"environment: daily {settings.quota_tokens_per_day or 'unlimited'}, total {settings.quota_tokens_total or 'unlimited'}, exempt roles {sorted(settings.quota_exempt)}")
            for user in session.execute(select(User).order_by(User.user_id)).scalars():
                st = metering.quota_status(user.user_id, session)
                limit = "exempt" if st["exempt"] else f"daily {st['daily'] or '∞'} total {st['total'] or '∞'} ({st['source']})"
                click.echo(f"{user.user_id} {user.username:10} {limit}" + (f"  REACHED ({st['exceeded']})" if st["exceeded"] else ""))
            return
        user = session.execute(select(User).where(or_(User.username == who, User.user_id == who.upper()))).scalar_one_or_none()
        if user is None:
            click.echo(f"no user {who!r}")
            sys.exit(1)
        if clear:
            metering.set_quota(session, user.user_id, daily=None, total=None, by="bp quota")
        elif daily is not None or total is not None:
            current = metering.limits(session, user.user_id)
            metering.set_quota(
                session, user.user_id, by="bp quota",
                daily=current["daily"] if daily is None else daily,
                total=current["total"] if total is None else total,
            )
        st = metering.quota_status(user.user_id, session)
        click.echo(json.dumps({k: st[k] for k in ("user_id", "daily", "total", "source", "exempt", "daily_used", "total_used", "exceeded")}))
    finally:
        session.close()


@cli.command("testgen-limit")
@click.argument("who")
@click.argument("n", type=int, required=False)
@click.option("--clear", is_flag=True, help="Remove this person's override; the environment default applies.")
def testgen_limit(who: str, n: int | None, clear: bool) -> None:
    """Show or set the test-case generation limit for one person."""
    from sqlalchemy import or_, select

    from app.genai import testgen
    from app.models import User

    session = get_session_factory()()
    try:
        user = session.execute(select(User).where(or_(User.username == who, User.user_id == who.upper()))).scalar_one_or_none()
        if user is None:
            click.echo(f"no user {who!r}")
            sys.exit(1)
        if clear:
            testgen.set_limit(session, user.user_id, None)
        elif n is not None:
            testgen.set_limit(session, user.user_id, n)
        click.echo(json.dumps({"user_id": user.user_id, **testgen.budget(session, user.user_id, user.role)}))
    finally:
        session.close()


@cli.command("set-password")
@click.option("--user", "who", required=True, help="Username or user id.")
@click.option("--password", default=None, help="The new password. Default: generate one.")
def set_password(who: str, password: str | None) -> None:
    """Issue a new password for one account, and record it in the credentials file."""
    from sqlalchemy import or_, select

    from app import credentials
    from app.auth import hash_password
    from app.models import User

    session = get_session_factory()()
    try:
        user = session.execute(select(User).where(or_(User.username == who, User.user_id == who.upper()))).scalar_one_or_none()
        if user is None:
            click.echo(f"no user {who!r}")
            sys.exit(1)
        password = password or credentials.new_password()
        user.password_hash = hash_password(password)
        session.commit()
        rows = credentials.load()
        rows[user.username] = {"username": user.username, "user_id": user.user_id, "display_name": user.display_name, "role": user.role, "password": password}
        path = credentials.save(rows)
    finally:
        session.close()
    click.echo(f"new password for {user.username} recorded in {path}; existing sessions stay signed in until they expire.")


@cli.command("readiness")
@click.option("--repeat", default=3, show_default=True, help="Runs per check; a check passes at its min_rate (default 2 of 3).")
@click.option("--only", multiple=True, help="A check id or workbook surface (repeatable). Default: all.")
@click.option("--json", "json_out", default=None, help="Also write the full report to this file.")
def readiness(repeat: int, only: tuple[str, ...], json_out: str | None) -> None:
    """Run the model-dependent exercises against the configured model before a course."""
    from app.genai import readiness as ready

    settings = get_settings()
    if settings.mode == "conventional":
        click.echo("readiness needs BP_MODE=rag, agent or multi_agent")
        sys.exit(2)

    def progress(check, n, result):
        mark = "skipped" if result.get("skipped") else ("pass" if result["passed"] else "FAIL")
        click.echo(f"  {check['id']:18} run {n}: {mark} {result['ms'] / 1000:.1f}s" + (f"  {result['error']}" if result["error"] else ""))

    session = get_session_factory()()
    try:
        click.echo(f"readiness against {settings.llm_provider} {settings.llm_model} ({settings.llm_base_url or 'in-process'}), {repeat} run(s) per check")
        report = ready.run(session, repeat=repeat, only=list(only) or None, mode=settings.mode, progress=progress)
    finally:
        session.close()
    click.echo("")
    for c in report["checks"]:
        if c.get("skipped"):
            click.echo(f"SKIPPED   {c['id']:18} {c['title']} — {c['skipped']}")
            continue
        click.echo(f"{'READY ' if c['ready'] else 'NOT READY'} {c['id']:18} {c['pass_rate']:.0%} (need {c['min_rate']:.0%})  {c['title']}")
        if not c["ready"]:
            for r in c["runs"]:
                for f in r["failures"] or ([r["error"]] if r["error"] else []):
                    click.echo(f"           run {r['run_id']}: {f}")
    if json_out:
        Path(json_out).write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    click.echo("\n" + ("course ready" if report["ready"] else "NOT READY: fix the model, prompt or exercise notes before the course"))
    sys.exit(0 if report["ready"] else 1)


@cli.command("eval-dataset")
@click.option("--set", "set_id", default=None, help="Question set to run, e.g. policy-qa-v1 or agent-goals-v1.")
@click.option("--user", "who", default=None, help="Whose workspace to run it in (username); billed to them.")
@click.option("--id", "dataset_id", default=None, help="Export an existing dataset instead of building one.")
@click.option("--out", default=None, help="Write the rows here (default: print).")
@click.option("--format", "fmt", type=click.Choice(["jsonl", "csv"]), default="jsonl", show_default=True)
def eval_dataset_cmd(set_id: str | None, who: str | None, dataset_id: str | None, out: str | None, fmt: str) -> None:
    """Build an evaluation dataset in a participant's workspace, or export one."""
    from sqlalchemy import or_, select

    from app.auth import SessionUser
    from app.genai import eval_dataset
    from app.models import User
    from app.services.errors import ServiceError

    settings = get_settings()
    session = get_session_factory()()
    try:
        trainer = SessionUser(user_id="CLI", username="cli", display_name="CLI", role="team_lead", business_lines=(), jurisdictions=())
        if dataset_id is None:
            if not (set_id and who):
                click.echo("give --set and --user to build, or --id to export")
                sys.exit(2)
            user = session.execute(select(User).where(or_(User.username == who, User.user_id == who.upper()))).scalar_one_or_none()
            if user is None:
                click.echo(f"no user {who!r}")
                sys.exit(1)
            try:
                dataset_id = eval_dataset.start_build(session, SessionUser.from_model(user), set_id, request_id=f"cli-eval-{set_id}", mode=settings.mode, wait=True)
            except ServiceError as exc:
                click.echo(f"{exc.code}: {exc.message}")
                sys.exit(1)
            session.expire_all()
        record = eval_dataset.visible(session, trainer, dataset_id)
        if record is None:
            click.echo(f"no dataset {dataset_id}")
            sys.exit(1)
        meta = eval_dataset.meta(record)
        body = eval_dataset.to_csv(record) if fmt == "csv" else eval_dataset.to_jsonl(record)
        if out:
            Path(out).write_text(body, encoding="utf-8")
            click.echo(f"{meta['dataset_id']}: {meta['rows']} rows ({meta['status']}), faults {meta['faults_active'] or 'none'} -> {out}")
            for error in meta["errors"]:
                click.echo(f"  {error['item']}: {error['code']} {error['message']}")
        else:
            click.echo(body, nl=False)
    finally:
        session.close()


@cli.command("eval-run")
@click.option("--dataset", "dataset_id", required=True, help="Dataset id (RUN-…).")
@click.option("--tool", required=True, help="judge-check, ragas, …")
@click.option("--metric", "metrics", multiple=True, help="Ragas metric (repeatable). Default: all.")
@click.option("--limit", type=int, default=None, help="Score only the first N rows.")
def eval_run_cmd(dataset_id: str, tool: str, metrics: tuple[str, ...], limit: int | None) -> None:
    """Run an evaluation tool on a dataset, wait, and print the summary (trainer demos).
    Billed to the dataset's owner, like a run started from the Lab."""
    import time

    from app.auth import SessionUser
    from app.genai import eval_jobs
    from app.models import RunRecord, User
    from app.services.errors import ServiceError

    session = get_session_factory()()
    try:
        dataset = session.get(RunRecord, dataset_id.upper())
        if dataset is None or dataset.kind != "eval-dataset":
            click.echo(f"no dataset {dataset_id}")
            sys.exit(1)
        owner = SessionUser.from_model(session.get(User, dataset.user_id))
        options: dict = {}
        if metrics:
            options["metrics"] = list(metrics)
        if limit:
            options["limit"] = limit
        try:
            record = eval_jobs.start(session, owner, dataset.run_id, tool, options=options, request_id=f"cli-{tool}", mode=get_settings().mode)
        except ServiceError as exc:
            click.echo(f"{exc.code}: {exc.message}")
            sys.exit(1)
        click.echo(f"{record.run_id} started for {owner.username}")
        last = None
        while True:
            session.expire_all()
            payload = session.get(RunRecord, record.run_id).payload
            progress = payload.get("progress") or {}
            if progress != last and progress:
                click.echo(f"  {progress.get('done')}/{progress.get('total')}")
                last = progress
            if payload["status"] in ("complete", "failed"):
                break
            time.sleep(3)
        if payload["status"] == "failed":
            click.echo(f"failed: {payload.get('error')}")
            sys.exit(1)
        click.echo(json.dumps(payload["result"]["summary"], indent=2))
    finally:
        session.close()


@cli.command("eval-runner")
def eval_runner_cmd() -> None:
    """Is the evaluation runner reachable, and which tools does it offer?"""
    from app.genai import eval_jobs

    click.echo(json.dumps(eval_jobs.runner_status(), indent=2))


@cli.command("snapshot")
@click.argument("action", type=click.Choice(["save", "restore", "list", "delete"]))
@click.argument("name", required=False, default="demo")
@click.option("--note", default="", help="save: a note stored with the snapshot.")
def snapshot(action: str, name: str, note: str) -> None:
    """Save or restore the whole application state by name (default: demo).

    \b
    bp snapshot save demo       after preparing a healthy demo state
    bp snapshot restore demo    after a demo changed things (seconds)
    bp snapshot list
    bp snapshot delete demo

    The billing ledger is never saved or restored, and quota overrides stay as they
    are. Everyone signs in again after a restore."""
    from app import snapshots

    engine = get_engine()
    try:
        with engine.begin() as conn:
            if action == "save":
                meta = snapshots.save(conn, name, note=note)
                rows = sum(meta["rows"].values())
                click.echo(f"saved snapshot {name!r}: {rows} rows in {len(meta['rows'])} tables, migration {meta['revision']}")
            elif action == "restore":
                meta = snapshots.restore(conn, name)
                click.echo(f"restored snapshot {name!r} (saved {meta['saved_at'][:19]} UTC): {sum(meta['rows'].values())} rows; billing ledger and quotas untouched")
                click.echo("note: everyone must sign in again.")
            elif action == "list":
                found = snapshots.listing(conn)
                for meta in found:
                    click.echo(f"{meta['name']:20} saved {meta['saved_at'][:19]} UTC  {sum(meta['rows'].values()):>6} rows  migration {meta['revision']}  {meta.get('note') or ''}")
                if not found:
                    click.echo("no snapshots")
            else:
                click.echo(f"deleted snapshot {name!r}" if snapshots.delete(conn, name) else f"no snapshot named {name!r}")
    except ValueError as exc:
        click.echo(str(exc))
        sys.exit(1)


@cli.command("capabilities")
def capabilities() -> None:
    """Print package.yaml as JSON, with live mode and active training defects."""
    from app.config import get_settings
    from app.defects import capabilities_payload

    path = Path("package.yaml")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    settings = get_settings()
    data["runtime"] = {
        "mode": settings.mode,
        "state": settings.state,
        "needs_model_gateway": settings.mode != "conventional",
        "training_defects": capabilities_payload(),
    }
    if settings.mode != "conventional":
        from app.genai import faults, gateway

        data["runtime"]["model_gateway"] = gateway.ping()
        data["runtime"]["training_fault_switches"] = len(faults.REGISTRY)
    click.echo(json.dumps(data, indent=2))


@cli.command("export-requirements")
@click.option("--out", default="aut/requirements.json", show_default=True)
def export_requirements(out: str) -> None:
    """Write requirements.json: stories US-1..US-5 with their criteria, the business rules
    and book policies each criterion traces to, and the book's FR/NFR set (spec 9.2)."""
    from app.requirements_export import build

    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(build(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    click.echo(f"wrote {out_path}")


@cli.command("db-ping")
def db_ping() -> None:
    """Verify database connectivity."""
    engine = get_engine()
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    click.echo("database ok")


@cli.command("ho551-expected")
@click.option("--user", "who", required=True, help="Participant username or user id (e.g. p01).")
@click.option("--k", default=5, show_default=True, help="Retrieval depth (Input A uses 5).")
def ho551_expected(who: str, k: int) -> None:
    """Print HO-5.5.1 Solution §3.3 slice tables (healthy vs pack ING+RET-01) for one login.

    The login's switches, selected exercise and index are put back afterwards.
    """
    from sqlalchemy import or_, select

    from app.genai import kb_index
    from app.models import User

    session = get_session_factory()()
    try:
        user = session.execute(
            select(User).where(or_(User.username == who, User.user_id == who.upper()))
        ).scalar_one_or_none()
        if user is None:
            click.echo(f"no user {who!r}")
            sys.exit(1)
        tables = kb_index.expected_tables(session, user.user_id, k=k)
    finally:
        session.close()

    click.echo(
        f"HO-5.5.1 expected · {tables['set_version']} · k={tables['k']} · "
        f"{tables['score_type']} / embed {tables['embedding_model']} · user {tables['user_id']}"
    )
    for label, block in (("healthy", tables["healthy"]), ("pack_on", tables["pack_on"])):
        metrics = block["metrics"]
        click.echo(f"\n=== {label} ===")
        click.echo(f"{'slice':24} {'hit':>8} {'p@5':>8} {'r@5':>8} {'mrr':>8} {'n':>4}")
        for name, row in metrics["slices"].items():
            click.echo(
                f"{name:24} {row['hit']:8.4f} {row['precision']:8.4f} "
                f"{row['recall']:8.4f} {row['mrr']:8.4f} {row['n']:4d}"
            )
        overall = metrics["overall"]
        click.echo(
            f"{'Overall':24} {overall['hit']:8.4f} {overall['precision']:8.4f} "
            f"{overall['recall']:8.4f} {overall['mrr']:8.4f} {overall['n']:4d}"
        )
    click.echo(f"\n{tables['user_id']}: switches, selected exercise and index restored as they were.")


if __name__ == "__main__":
    cli()
