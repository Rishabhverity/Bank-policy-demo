"""Entitlement scoping and the read queries behind the screens.

BR-12: a user sees only customers and transfers inside their business lines and
jurisdictions, and a record outside that scope is indistinguishable from one that does
not exist. Every query on a signed-in page goes through one of these helpers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.auth import SessionUser
from app.formatting import JURISDICTION_LABELS
from app.models import (
    Account,
    AuditEntry,
    Case,
    Customer,
    EligibilityCheck,
    NotificationTemplate,
    PolicyVersion,
    Transfer,
    User,
)
from app.rules import OPEN_CASE_STATUSES, policy_version_visible

#: Case statuses that no longer need an agent's attention.
CLOSED_CASE_STATUSES = ("Closed", "Rejected")

#: Every list page caps at 50 rows, as the build spec requires.
PAGE_SIZE = 50


def customer_scope(user: SessionUser) -> ColumnElement[bool]:
    return and_(
        Customer.business_line.in_(list(user.business_lines)),
        Customer.jurisdiction.in_(list(user.jurisdictions)),
    )


def entitlement_notice(user: SessionUser) -> str:
    """The blue banner on the customer search screen."""
    return (
        f"Results are limited to your entitlement: {business_lines_phrase(user)}, "
        f"{jurisdictions_phrase(user)}. Customers outside it are not shown."
    )


def business_lines_phrase(user: SessionUser) -> str:
    lines = [line.title() for line in user.business_lines]
    if not lines:
        return "no business lines"
    if len(lines) == 1:
        return f"{lines[0]} business line"
    return f"{_join(lines)} business lines"


def jurisdictions_phrase(user: SessionUser) -> str:
    labels = [JURISDICTION_LABELS.get(code, code) for code in user.jurisdictions]
    return _join(labels) if labels else "no jurisdictions"


def _join(values: list[str]) -> str:
    if len(values) == 1:
        return values[0]
    return f"{', '.join(values[:-1])} and {values[-1]}"


# ----------------------------------------------------------------------- customers


def search_customers(db: Session, user: SessionUser, query: str) -> list[tuple[Customer, int]]:
    """Customers matching the query, each with its account count.

    A multi-word query matches word prefixes, so 'le h' finds Lena Hoffmann and
    Leela Hegde. A single token also matches a customer id or an account number.
    """
    account_count = (
        select(func.count(Account.account_id))
        .where(Account.customer_id == Customer.customer_id)
        .correlate(Customer)
        .scalar_subquery()
    )
    stmt: Select = select(Customer, account_count).where(customer_scope(user))

    tokens = [token for token in query.split() if token]
    if tokens:
        name_match = and_(*[_word_prefix(token) for token in tokens])
        stmt = stmt.where(or_(name_match, _identifier_match(query.strip())))

    # Longest-standing customers first; the name keeps the order stable.
    stmt = stmt.order_by(Customer.customer_since.asc(), Customer.full_name.asc()).limit(PAGE_SIZE)
    return [(row[0], row[1]) for row in db.execute(stmt).all()]


def _word_prefix(token: str) -> ColumnElement[bool]:
    escaped = _escape_like(token)
    return or_(
        Customer.full_name.ilike(f"{escaped}%", escape="\\"),
        Customer.full_name.ilike(f"% {escaped}%", escape="\\"),
    )


def _identifier_match(query: str) -> ColumnElement[bool]:
    escaped = _escape_like(query)
    compact = _escape_like(query.replace(" ", ""))
    return or_(
        Customer.customer_id.ilike(f"%{escaped}%", escape="\\"),
        Customer.customer_id.in_(
            select(Account.customer_id).where(
                or_(
                    Account.account_id.ilike(f"%{escaped}%", escape="\\"),
                    func.replace(Account.account_number, " ", "").ilike(
                        f"%{compact}%", escape="\\"
                    ),
                )
            )
        ),
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def visible_customer(db: Session, user: SessionUser, customer_id: str) -> Customer | None:
    stmt = select(Customer).where(Customer.customer_id == customer_id, customer_scope(user))
    return db.execute(stmt).scalar_one_or_none()


def customer_accounts(db: Session, customer_id: str) -> list[Account]:
    stmt = (
        select(Account)
        .where(Account.customer_id == customer_id)
        .order_by(Account.account_id.asc())
    )
    return list(db.execute(stmt).scalars())


# ----------------------------------------------------------------------- transfers


def transfer_query(user: SessionUser) -> Select:
    return (
        select(Transfer)
        .join(Customer, Transfer.customer_id == Customer.customer_id)
        .where(customer_scope(user))
    )


def visible_transfer(db: Session, user: SessionUser, transfer_id: str) -> Transfer | None:
    stmt = (
        transfer_query(user)
        .where(Transfer.transfer_id == transfer_id)
        .options(joinedload(Transfer.customer), joinedload(Transfer.account))
    )
    return db.execute(stmt).unique().scalar_one_or_none()


def list_transfers(
    db: Session,
    user: SessionUser,
    *,
    status: str | None = None,
    kind: str | None = None,
    customer_id: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    min_amount: int | None = None,
    max_amount: int | None = None,
    reference: str | None = None,
) -> list[Transfer]:
    stmt = transfer_query(user).options(joinedload(Transfer.customer))
    if status:
        stmt = stmt.where(Transfer.status == status)
    if kind:
        stmt = stmt.where(Transfer.type == kind)
    if customer_id:
        stmt = stmt.where(Transfer.customer_id == customer_id.upper())
    if date_from is not None:
        stmt = stmt.where(Transfer.updated_at >= date_from)
    if date_to is not None:
        stmt = stmt.where(Transfer.updated_at <= date_to)
    if min_amount is not None:
        stmt = stmt.where(Transfer.amount_minor >= min_amount)
    if max_amount is not None:
        stmt = stmt.where(Transfer.amount_minor <= max_amount)
    if reference:
        escaped = _escape_like(reference.strip())
        stmt = stmt.where(
            or_(
                Transfer.transfer_id.ilike(f"%{escaped}%", escape="\\"),
                Transfer.reference.ilike(f"%{escaped}%", escape="\\"),
            )
        )
    stmt = stmt.order_by(Transfer.updated_at.desc(), Transfer.transfer_id.desc()).limit(PAGE_SIZE)
    return list(db.execute(stmt).unique().scalars())


def customer_transfers(db: Session, customer_id: str, limit: int = 5) -> list[Transfer]:
    stmt = (
        select(Transfer)
        .where(Transfer.customer_id == customer_id)
        .order_by(Transfer.updated_at.desc(), Transfer.transfer_id.desc())
        .limit(limit)
    )
    return list(db.execute(stmt).scalars())


def transfers_by_id(db: Session, user: SessionUser, transfer_ids: list[str]) -> list[Transfer]:
    """Visible transfers for the given ids, in the order the ids were given."""
    if not transfer_ids:
        return []
    stmt = transfer_query(user).where(Transfer.transfer_id.in_(transfer_ids))
    found = {transfer.transfer_id: transfer for transfer in db.execute(stmt).unique().scalars()}
    return [found[key] for key in transfer_ids if key in found]


# --------------------------------------------------------------------------- cases


def case_query(user: SessionUser) -> Select:
    return (
        select(Case)
        .join(Transfer, Case.transfer_id == Transfer.transfer_id)
        .join(Customer, Transfer.customer_id == Customer.customer_id)
        .where(customer_scope(user))
    )


def open_cases_for(db: Session, user: SessionUser, limit: int = 5) -> list[Case]:
    stmt = (
        case_query(user)
        .where(Case.opened_by == user.user_id, Case.status.not_in(CLOSED_CASE_STATUSES))
        .order_by(Case.opened_at.desc())
        .limit(limit)
    )
    return list(db.execute(stmt).unique().scalars())


def _count(db: Session, stmt: Select) -> int:
    return db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()


def dashboard_counters(db: Session, user: SessionUser) -> dict[str, int]:
    mine = case_query(user).where(
        Case.opened_by == user.user_id, Case.status.not_in(CLOSED_CASE_STATUSES)
    )
    awaiting = case_query(user).where(Case.status == "Awaiting approval")
    fraud = case_query(user).where(
        Case.type == "fraud", Case.status.not_in(CLOSED_CASE_STATUSES)
    )
    return {
        "my_open_cases": _count(db, mine),
        "awaiting_approval": _count(db, awaiting),
        "fraud_open": _count(db, fraud),
    }


@dataclass(frozen=True)
class TimelineStep:
    """One dot on the transfer status timeline."""

    label: str
    at: datetime | None = None
    note: str = ""
    #: A step that has not happened yet, drawn in grey.
    pending: bool = False


#: How long after creation an international transfer is expected to settle.
SETTLEMENT_LEAD_TIME = timedelta(days=2)


def status_timeline(
    transfer: Transfer,
    fraud_report: tuple[datetime, str] | None = None,
) -> list[TimelineStep]:
    """The steps shown on the transfer detail page, oldest first."""
    steps = [TimelineStep("Created", transfer.created_at)]
    if transfer.type == "international":
        steps.append(TimelineStep("Pending", transfer.created_at))
        if transfer.settled_at is not None:
            steps.append(TimelineStep("Settled", transfer.settled_at))
        elif transfer.status == "Pending":
            expected = transfer.created_at + SETTLEMENT_LEAD_TIME
            steps.append(
                TimelineStep("Settled", note=f"expected {expected:%d %b %Y}", pending=True)
            )
        if transfer.status == "Returned":
            steps.append(TimelineStep("Returned", transfer.updated_at))
    elif transfer.type == "domestic_scheduled":
        steps.append(TimelineStep("Scheduled", transfer.scheduled_for or transfer.created_at))
        if transfer.executed_at is not None:
            steps.append(TimelineStep("Executed", transfer.executed_at))
    elif transfer.executed_at is not None:
        steps.append(TimelineStep("Executed", transfer.executed_at))
    if transfer.cancelled_at is not None:
        steps.append(TimelineStep("Cancelled", transfer.cancelled_at))
    if fraud_report is not None:
        at, actor = fraud_report
        steps.append(TimelineStep("Reported unauthorised", at, note=f"by {actor}"))
    return steps


def open_case_count(db: Session, user: SessionUser, customer_id: str) -> int:
    stmt = case_query(user).where(
        Customer.customer_id == customer_id, Case.status.not_in(CLOSED_CASE_STATUSES)
    )
    return _count(db, stmt)


def visible_case(db: Session, user: SessionUser, case_id: str) -> Case | None:
    stmt = case_query(user).where(Case.case_id == case_id).options(joinedload(Case.transfer))
    return db.execute(stmt).unique().scalar_one_or_none()


def list_cases(
    db: Session,
    user: SessionUser,
    *,
    status: str | None = None,
    kind: str | None = None,
) -> list[Case]:
    stmt = case_query(user).options(joinedload(Case.transfer))
    if status:
        stmt = stmt.where(Case.status == status)
    if kind:
        stmt = stmt.where(Case.type == kind)
    stmt = stmt.order_by(Case.opened_at.desc(), Case.case_id.desc()).limit(PAGE_SIZE)
    return list(db.execute(stmt).unique().scalars())


def open_recovery_case(db: Session, transfer_id: str) -> Case | None:
    """BR-06: the recovery case that blocks another one on this transfer, if any.

    Deliberately unscoped by entitlement: a case someone else opened still blocks.
    """
    stmt = (
        select(Case)
        .where(
            Case.transfer_id == transfer_id,
            Case.type == "recovery",
            Case.status.in_(OPEN_CASE_STATUSES),
        )
        .order_by(Case.opened_at.desc())
    )
    return db.execute(stmt).scalars().first()


def fraud_case_for(db: Session, transfer_id: str) -> Case | None:
    """The live fraud case a flagged transfer points at."""
    stmt = (
        select(Case)
        .where(Case.transfer_id == transfer_id, Case.type == "fraud")
        .order_by(Case.opened_at.desc())
    )
    return db.execute(stmt).scalars().first()


def latest_check(db: Session, transfer_id: str, performed_by: str) -> EligibilityCheck | None:
    """This user's most recent eligibility check on the transfer."""
    stmt = (
        select(EligibilityCheck)
        .where(
            EligibilityCheck.transfer_id == transfer_id,
            EligibilityCheck.performed_by == performed_by,
        )
        .order_by(EligibilityCheck.performed_at.desc(), EligibilityCheck.check_id.desc())
    )
    return db.execute(stmt).scalars().first()


def display_names(db: Session) -> dict[str, str]:
    """user_id to display name, for 'opened by Asha Rao'."""
    rows = db.execute(select(User.user_id, User.display_name)).all()
    return {user_id: name for user_id, name in rows}


def username_display_names(db: Session) -> dict[str, str]:
    """username to display name, for the audit log actor column."""
    rows = db.execute(select(User.username, User.display_name)).all()
    return {username: name for username, name in rows}


# -------------------------------------------------------------------- policies


def list_policy_versions(
    db: Session,
    user: SessionUser,
    *,
    show_all: bool = False,
) -> list[PolicyVersion]:
    """Policy versions visible under BR-11 and BR-12, newest policy first."""
    rows = list(
        db.execute(
            select(PolicyVersion).order_by(
                PolicyVersion.policy_id.asc(),
                PolicyVersion.is_current.desc(),
                PolicyVersion.version.desc(),
            )
        ).scalars()
    )
    return [row for row in rows if policy_version_visible(row, user, show_all=show_all)]


def current_policy_version(
    db: Session, user: SessionUser, policy_id: str
) -> PolicyVersion | None:
    """The current approved version of a policy inside the user's entitlement."""
    for version in list_policy_versions(db, user, show_all=False):
        if version.policy_id == policy_id.upper():
            return version
    return None


def policy_version_by_id(
    db: Session,
    user: SessionUser,
    policy_id: str,
    version: str | None = None,
    *,
    show_all: bool = False,
) -> PolicyVersion | None:
    """A specific version, or the current approved one, when visible to the user."""
    versions = [
        row
        for row in list_policy_versions(db, user, show_all=show_all)
        if row.policy_id == policy_id.upper()
    ]
    if not versions:
        return None
    if version:
        for row in versions:
            if row.version == version:
                return row
        return None
    for row in versions:
        if row.is_current and row.approval_status == "Approved":
            return row
    return versions[0]


def applies_to_label(version: PolicyVersion) -> str:
    """'All lines · IN, EU' for the policy library table (codes, as in the mockup)."""
    codes = list(version.jurisdictions or [])
    jurisdiction_text = ", ".join(codes) if codes else "all jurisdictions"
    return f"{version.audience} · {jurisdiction_text}"


# --------------------------------------------------------------- notifications


def approved_templates(db: Session) -> list[NotificationTemplate]:
    stmt = (
        select(NotificationTemplate)
        .where(NotificationTemplate.approval_status == "Approved")
        .order_by(NotificationTemplate.template_id.asc())
    )
    return list(db.execute(stmt).scalars())


def cases_for_customer(db: Session, user: SessionUser, customer_id: str) -> list[Case]:
    stmt = (
        case_query(user)
        .where(Customer.customer_id == customer_id)
        .options(joinedload(Case.transfer))
        .order_by(Case.opened_at.desc())
        .limit(PAGE_SIZE)
    )
    return list(db.execute(stmt).unique().scalars())


def customers_for_notification(db: Session, user: SessionUser) -> list[Customer]:
    """Customers the compose screen can address, newest-standing first."""
    stmt = (
        select(Customer)
        .where(customer_scope(user))
        .order_by(Customer.full_name.asc())
        .limit(PAGE_SIZE)
    )
    return list(db.execute(stmt).scalars())


# ---------------------------------------------------------------------- audit


def list_audit_entries(
    db: Session,
    *,
    entity: str | None = None,
    actor: str | None = None,
    entity_id: str | None = None,
) -> list[AuditEntry]:
    stmt = select(AuditEntry)
    if entity:
        stmt = stmt.where(AuditEntry.entity == entity)
    if actor:
        stmt = stmt.where(AuditEntry.actor == actor)
    if entity_id:
        stmt = stmt.where(AuditEntry.entity_id.ilike(f"%{_escape_like(entity_id)}%", escape="\\"))
    stmt = stmt.order_by(AuditEntry.at.desc(), AuditEntry.audit_id.desc()).limit(PAGE_SIZE)
    return list(db.execute(stmt).scalars())


def audit_filter_options(db: Session) -> tuple[list[str], list[tuple[str, str]]]:
    """Distinct entity types and (username, display name) actor pairs."""
    entities = [
        row[0]
        for row in db.execute(
            select(AuditEntry.entity).distinct().order_by(AuditEntry.entity.asc())
        ).all()
        if row[0]
    ]
    names = username_display_names(db)
    actors = [
        (row[0], names.get(row[0], row[0]))
        for row in db.execute(
            select(AuditEntry.actor).distinct().order_by(AuditEntry.actor.asc())
        ).all()
        if row[0]
    ]
    return entities, actors
