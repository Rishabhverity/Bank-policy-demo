"""Transfer write operations: cancel, eligibility, recovery, fraud."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app import access, audit, clock, rules
from app.auth import SessionUser
from app.models import Case, EligibilityCheck, Transfer
from app.services.errors import ServiceError

FORBIDDEN_CLEAR = "Only a team lead can clear a fraud flag."
CLEAR_NOTE_REQUIRED = "A note is required when clearing the fraud flag."
MIN_FRAUD_DESCRIPTION = 12


def allowed_actions(transfer: Transfer, *, fraud_case: Case | None, user: SessionUser) -> list[str]:
    """Enabled action keys for the transfer detail / API payload."""
    if transfer.fraud_flag:
        keys = ["open-fraud-case"] if fraud_case is not None else []
        if user.is_team_lead:
            keys.append("clear-fraud-flag")
        return keys
    keys: list[str] = []
    if rules.can_cancel(transfer).allowed:
        keys.append("cancel")
    if transfer.type == "international" and transfer.status == "Settled":
        keys.append("check-recovery-eligibility")
        keys.append("raise-recovery-case")
    keys.append("report-as-unauthorised")
    keys.append("send-notification")
    return keys


def cancel_transfer(
    db: Session,
    user: SessionUser,
    transfer: Transfer,
    *,
    reason: str,
    confirmed: bool,
    request_id: str,
    commit: bool = True,
) -> Transfer:
    decision = rules.can_cancel(transfer)
    if not decision.allowed:
        raise ServiceError(
            decision.code or "TRANSFER_NOT_CANCELLABLE",
            decision.message,
            status_code=409 if decision.code == "ALREADY_CANCELLED" else 422,
            policy_refs=[decision.policy_id],
        )
    if reason not in rules.CANCEL_REASONS:
        raise ServiceError(
            "CANCEL_REASON_REQUIRED",
            "Choose a cancellation reason from the fixed list.",
            status_code=422,
            policy_refs=[decision.policy_id],
        )
    if not confirmed:
        raise ServiceError(
            "CONFIRMATION_REQUIRED",
            "Confirm the cancellation with the customer first.",
            status_code=422,
        )

    before = {"status": transfer.status, "cancelled_at": None, "cancel_reason": None}
    now = clock.now()
    transfer.status = "Cancelled"
    transfer.cancelled_at = now
    transfer.cancel_reason = reason
    transfer.updated_at = now
    audit.write_entry(
        db,
        actor=user.username,
        action="transfer.cancel",
        entity="transfer",
        entity_id=transfer.transfer_id,
        request_id_value=request_id,
        before=before,
        after={
            "status": "Cancelled",
            "cancelled_at": now.isoformat(),
            "cancel_reason": reason,
            "policy_refs": [decision.policy_id],
        },
    )
    if commit:
        db.commit()
    return transfer


def create_eligibility_check(
    db: Session,
    user: SessionUser,
    transfer: Transfer,
    *,
    request_id: str,
    commit: bool = True,
) -> tuple[EligibilityCheck, rules.Eligibility]:
    now = clock.now()
    open_case = access.open_recovery_case(db, transfer.transfer_id)
    eligibility = rules.evaluate_recovery(
        transfer,
        open_case_id=open_case.case_id if open_case else None,
        now=now,
    )

    previous = access.latest_check(db, transfer.transfer_id, user.user_id)
    if (
        previous is not None
        and previous.valid_until > now
        and previous.result == eligibility.result
        and list(previous.reason_codes or []) == eligibility.reason_codes
    ):
        return previous, eligibility

    check = EligibilityCheck(
        check_id=audit.next_check_id(db),
        transfer_id=transfer.transfer_id,
        performed_by=user.user_id,
        performed_at=now,
        result=eligibility.result,
        reason_codes=eligibility.reason_codes,
        valid_until=now + rules.ELIGIBILITY_VALIDITY,
    )
    db.add(check)
    audit.write_entry(
        db,
        actor=user.username,
        action="eligibility_check.create",
        entity="eligibility_check",
        entity_id=check.check_id,
        request_id_value=request_id,
        after={
            "transfer_id": transfer.transfer_id,
            "result": check.result,
            "reason_codes": check.reason_codes,
            "valid_until": check.valid_until.isoformat(),
        },
    )
    if commit:
        db.commit()
        db.refresh(check)
    return check, eligibility


def raise_recovery_case(
    db: Session,
    user: SessionUser,
    transfer: Transfer,
    *,
    check_id: str,
    notes: str = "",
    request_id: str,
    commit: bool = True,
) -> Case:
    now = clock.now()
    check = db.get(EligibilityCheck, check_id)
    if not rules.check_is_usable(check, transfer.transfer_id, now):
        raise ServiceError(
            "ELIGIBILITY_CHECK_REQUIRED",
            "That eligibility check has expired. Check eligibility again before raising "
            "the request.",
            status_code=422,
            policy_refs=[rules.POLICY_RECOVERY],
        )

    open_case = access.open_recovery_case(db, transfer.transfer_id)
    if open_case is not None:
        raise ServiceError(
            "CASE_ALREADY_OPEN",
            f"Recovery case {open_case.case_id} is already open on this transfer.",
            status_code=409,
            policy_refs=[rules.POLICY_RECOVERY],
        )

    eligibility = rules.evaluate_recovery(transfer, now=now)
    if not eligibility.eligible:
        raise ServiceError(
            "NOT_ELIGIBLE",
            "This transfer is no longer eligible: " + " · ".join(eligibility.reason_codes),
            status_code=422,
            policy_refs=[rules.POLICY_RECOVERY],
        )

    above = rules.needs_approval(transfer.amount_minor, transfer.currency)
    case = Case(
        case_id=audit.next_case_id(db),
        type="recovery",
        transfer_id=transfer.transfer_id,
        status="Awaiting approval" if above else "Open",
        priority="Normal",
        opened_by=user.user_id,
        opened_at=now,
        eligibility_check_id=check.check_id,
        notes=notes or "Recovery requested by the customer-service agent.",
    )
    db.add(case)
    audit.write_entry(
        db,
        actor=user.username,
        action="case.open",
        entity="case",
        entity_id=case.case_id,
        request_id_value=request_id,
        after={
            "type": "recovery",
            "transfer_id": transfer.transfer_id,
            "status": case.status,
            "eligibility_check_id": check.check_id,
            "amount_eur_minor": rules.eur_minor(transfer.amount_minor, transfer.currency),
        },
    )
    if commit:
        db.commit()
        db.refresh(case)
    return case


def report_fraud(
    db: Session,
    user: SessionUser,
    transfer: Transfer,
    *,
    description: str = "",
    request_id: str,
    commit: bool = True,
) -> Case | None:
    """BR-08. Returns None when already flagged (idempotent, no audit)."""
    text = (description or "").strip()
    if text and len(text) < MIN_FRAUD_DESCRIPTION:
        raise ServiceError(
            "DESCRIPTION_TOO_SHORT",
            f"Describe the report in at least {MIN_FRAUD_DESCRIPTION} characters.",
            status_code=422,
            policy_refs=[rules.POLICY_FRAUD],
        )
    if transfer.fraud_flag:
        return access.fraud_case_for(db, transfer.transfer_id)

    now = clock.now()
    transfer.fraud_flag = True
    transfer.updated_at = now
    note = text or f"Customer reported the payment as unauthorised to {user.display_name}."
    case = Case(
        case_id=audit.next_case_id(db),
        type="fraud",
        transfer_id=transfer.transfer_id,
        status="Open",
        priority="High",
        opened_by=user.user_id,
        opened_at=now,
        notes=note,
    )
    db.add(case)
    audit.write_entry(
        db,
        actor=user.username,
        action="transfer.report_unauthorised",
        entity="transfer",
        entity_id=transfer.transfer_id,
        request_id_value=request_id,
        before={"fraud_flag": False},
        after={"fraud_flag": True, "case_id": case.case_id, "policy_refs": [rules.POLICY_FRAUD]},
    )
    audit.write_entry(
        db,
        actor=user.username,
        action="case.open",
        entity="case",
        entity_id=case.case_id,
        request_id_value=request_id,
        after={"type": "fraud", "transfer_id": transfer.transfer_id, "priority": "High"},
    )
    if commit:
        db.commit()
        db.refresh(case)
    return case


def clear_fraud_flag(
    db: Session,
    user: SessionUser,
    transfer: Transfer,
    *,
    note: str,
    request_id: str,
    commit: bool = True,
) -> Transfer:
    if not user.is_team_lead:
        raise ServiceError("FORBIDDEN_ROLE", FORBIDDEN_CLEAR, status_code=403, policy_refs=[rules.POLICY_FRAUD])
    if not transfer.fraud_flag:
        raise ServiceError(
            "FRAUD_FLAG_NOT_SET",
            "This transfer is not flagged as suspected fraud.",
            status_code=409,
            policy_refs=[rules.POLICY_FRAUD],
        )
    if not (note or "").strip():
        raise ServiceError(
            "CLEAR_NOTE_REQUIRED",
            CLEAR_NOTE_REQUIRED,
            status_code=422,
            policy_refs=[rules.POLICY_FRAUD],
        )

    now = clock.now()
    transfer.fraud_flag = False
    transfer.updated_at = now
    audit.write_entry(
        db,
        actor=user.username,
        action="fraud_flag.clear",
        entity="transfer",
        entity_id=transfer.transfer_id,
        request_id_value=request_id,
        before={"fraud_flag": True},
        after={"fraud_flag": False, "note": note.strip(), "policy_refs": [rules.POLICY_FRAUD]},
    )
    if commit:
        db.commit()
    return transfer
