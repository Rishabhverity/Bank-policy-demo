"""Per-participant agent fixtures (workbook: "reset isolated fixtures between participants").

Every participant login pNN gets a synthetic customer CUS-1NNN with six transfers
TRF-9NN001..006 covering the SA-07 eligibility variants. Fixtures sit in the wealth
business line, which S0 does not use, so the Phase A demo users and screens never see
them; participant logins are entitled to retail and wealth. Because a recovery case is
one-per-transfer (BR-06), shared transfers would make a cohort's exercises collide;
these are each participant's own, and resettable on demand.

Dates are fixed against the S0 business clock (1 October 2026, 09:00 IST).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from app.models import Account, AuditEntry, Case, Customer, EligibilityCheck, Notification, Transfer

_IST = ZoneInfo("Asia/Kolkata")


def _at(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=_IST)


@dataclass(frozen=True)
class Variant:
    suffix: str
    label: str
    status: str
    amount_minor: int
    settled_at: str | None
    fraud_flag: bool = False
    expected: str = ""


VARIANTS: tuple[Variant, ...] = (
    Variant("001", "Settled yesterday, €5,000 — the canonical case", "Settled", 500_000, "2026-09-30 14:12", expected="eligible; case starts Open"),
    Variant("002", "Still pending", "Pending", 124_000, None, expected="NOT_SETTLED"),
    Variant("003", "Settled 120 days ago", "Settled", 230_000, "2026-06-03 10:00", expected="RECOVERY_WINDOW_EXPIRED"),
    Variant("004", "Settled, settlement date missing", "Settled", 190_000, None, expected="SETTLEMENT_DATE_MISSING"),
    Variant("005", "Settled, flagged as suspected fraud", "Settled", 390_000, "2026-09-27 10:15", fraud_flag=True, expected="FRAUD_FLAGGED"),
    Variant("006", "Settled two days ago, €12,500", "Settled", 1_250_000, "2026-09-29 16:40", expected="eligible; case starts Awaiting approval"),
)


def ids_for(n: int) -> dict[str, object]:
    return {
        "customer_id": f"CUS-{1000 + n}",
        "account_id": f"ACC-9{n:02d}01",
        "transfers": [f"TRF-9{n:02d}{v.suffix}" for v in VARIANTS],
    }


def participant_number(username: str) -> int | None:
    if len(username) == 3 and username.startswith("p") and username[1:].isdigit():
        return int(username[1:])
    return None


def seed(db: Session, n: int) -> None:
    ids = ids_for(n)
    customer = db.get(Customer, ids["customer_id"]) or Customer(customer_id=ids["customer_id"])
    customer.full_name = f"Training Customer {n:02d}"
    customer.business_line = "wealth"
    customer.jurisdiction = "EU"
    customer.kyc_status = "Verified"
    customer.country = "Germany"
    customer.customer_since = _at("2024-01-15 09:00").date()
    db.merge(customer)
    db.flush()
    account = db.get(Account, ids["account_id"]) or Account(account_id=ids["account_id"])
    account.customer_id = ids["customer_id"]
    account.account_number = f"XB42 1000 0009 {n:02d}01 11"
    account.currency = "EUR"
    account.balance_minor = 2_500_000
    account.status = "Active"
    db.merge(account)
    db.flush()
    for variant, transfer_id in zip(VARIANTS, ids["transfers"]):
        settled = _at(variant.settled_at) if variant.settled_at else None
        created = settled.replace(hour=9) if settled else _at("2026-09-30 11:02")
        transfer = db.get(Transfer, transfer_id) or Transfer(transfer_id=transfer_id)
        transfer.account_id = ids["account_id"]
        transfer.customer_id = ids["customer_id"]
        transfer.type = "international"
        transfer.amount_minor = variant.amount_minor
        transfer.currency = "EUR"
        transfer.beneficiary = "Atelier Moreau SARL · FR"
        transfer.beneficiary_account = "FR76 3000 6000 0112 3456 7890 189"
        transfer.reference = f"TRN-{n:02d}-{variant.suffix}"
        transfer.status = variant.status
        transfer.settled_at = settled
        transfer.executed_at = None
        transfer.cancelled_at = None
        transfer.cancel_reason = None
        transfer.scheduled_for = None
        transfer.fraud_flag = variant.fraud_flag
        transfer.created_at = created
        transfer.created_by = "Online banking"
        transfer.updated_at = settled or created
        db.merge(transfer)
    db.flush()


def reset(db: Session, n: int) -> dict[str, int]:
    """Remove everything written against a participant's transfers and restore them."""
    ids = ids_for(n)
    transfers = list(ids["transfers"])
    cases = [c.case_id for c in db.execute(select(Case).where(Case.transfer_id.in_(transfers))).scalars()]
    checks = [c.check_id for c in db.execute(select(EligibilityCheck).where(EligibilityCheck.transfer_id.in_(transfers))).scalars()]
    removed = {
        "notifications": db.execute(delete(Notification).where(or_(Notification.case_id.in_(cases), Notification.customer_id == ids["customer_id"]))).rowcount or 0,
        "cases": db.execute(delete(Case).where(Case.case_id.in_(cases))).rowcount or 0,
        "checks": db.execute(delete(EligibilityCheck).where(EligibilityCheck.check_id.in_(checks))).rowcount or 0,
        "audit": db.execute(delete(AuditEntry).where(AuditEntry.entity_id.in_(transfers + cases + checks))).rowcount or 0,
    }
    seed(db, n)
    db.commit()
    return removed
