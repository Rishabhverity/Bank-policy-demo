"""JSON serializers for Phase A API resources."""

from __future__ import annotations

from typing import Any

from app.auth import SessionUser
from app.models import (
    Account,
    AuditEntry,
    Case,
    Customer,
    EligibilityCheck,
    Notification,
    NotificationTemplate,
    PolicyVersion,
    Transfer,
)
from app.services import transfers as transfer_service


def user_payload(user: SessionUser) -> dict[str, Any]:
    return {
        "user_id": user.user_id,
        "username": user.username,
        "display_name": user.display_name,
        "role": user.role,
        "business_lines": list(user.business_lines),
        "jurisdictions": list(user.jurisdictions),
    }


def customer_payload(customer: Customer) -> dict[str, Any]:
    return {
        "customer_id": customer.customer_id,
        "full_name": customer.full_name,
        "business_line": customer.business_line,
        "jurisdiction": customer.jurisdiction,
        "kyc_status": customer.kyc_status,
        "country": customer.country,
        "customer_since": customer.customer_since.isoformat() if customer.customer_since else None,
    }


def account_payload(account: Account) -> dict[str, Any]:
    return {
        "account_id": account.account_id,
        "customer_id": account.customer_id,
        "account_number": account.account_number,
        "currency": account.currency,
        "balance_minor": account.balance_minor,
        "status": account.status,
    }


def transfer_payload(
    transfer: Transfer,
    *,
    user: SessionUser | None = None,
    fraud_case: Case | None = None,
    include_actions: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "transfer_id": transfer.transfer_id,
        "account_id": transfer.account_id,
        "customer_id": transfer.customer_id,
        "type": transfer.type,
        "amount_minor": transfer.amount_minor,
        "currency": transfer.currency,
        "beneficiary": transfer.beneficiary,
        "beneficiary_account": transfer.beneficiary_account,
        "reference": transfer.reference,
        "status": transfer.status,
        "scheduled_for": transfer.scheduled_for.isoformat() if transfer.scheduled_for else None,
        "executed_at": transfer.executed_at.isoformat() if transfer.executed_at else None,
        "settled_at": transfer.settled_at.isoformat() if transfer.settled_at else None,
        "cancelled_at": transfer.cancelled_at.isoformat() if transfer.cancelled_at else None,
        "cancel_reason": transfer.cancel_reason,
        "cancellation_reference": transfer.cancellation_reference,
        "fraud_flag": transfer.fraud_flag,
        "created_at": transfer.created_at.isoformat() if transfer.created_at else None,
        "updated_at": transfer.updated_at.isoformat() if transfer.updated_at else None,
    }
    if include_actions and user is not None:
        payload["allowed_actions"] = transfer_service.allowed_actions(
            transfer, fraud_case=fraud_case, user=user
        )
    return payload


def check_payload(check: EligibilityCheck) -> dict[str, Any]:
    return {
        "check_id": check.check_id,
        "transfer_id": check.transfer_id,
        "performed_by": check.performed_by,
        "performed_at": check.performed_at.isoformat(),
        "result": check.result,
        "reason_codes": list(check.reason_codes or []),
        "valid_until": check.valid_until.isoformat(),
    }


def case_payload(case: Case) -> dict[str, Any]:
    return {
        "case_id": case.case_id,
        "type": case.type,
        "transfer_id": case.transfer_id,
        "status": case.status,
        "priority": case.priority,
        "opened_by": case.opened_by,
        "opened_at": case.opened_at.isoformat() if case.opened_at else None,
        "approved_by": case.approved_by,
        "eligibility_check_id": case.eligibility_check_id,
        "notes": case.notes,
        "decision_note": case.decision_note,
        "decided_at": case.decided_at.isoformat() if case.decided_at else None,
    }


def template_payload(template: NotificationTemplate) -> dict[str, Any]:
    return {
        "template_id": template.template_id,
        "title": template.title,
        "body": template.body,
        "approval_status": template.approval_status,
    }


def notification_payload(notification: Notification) -> dict[str, Any]:
    return {
        "notification_id": notification.notification_id,
        "template_id": notification.template_id,
        "customer_id": notification.customer_id,
        "case_id": notification.case_id,
        "rendered_body": notification.rendered_body,
        "delivery_status": notification.delivery_status,
        "created_at": notification.created_at.isoformat(),
        "created_by": notification.created_by,
    }


def policy_version_payload(version: PolicyVersion) -> dict[str, Any]:
    return {
        "policy_id": version.policy_id,
        "version": version.version,
        "title": version.title,
        "body": version.body,
        "effective_from": version.effective_from.isoformat() if version.effective_from else None,
        "effective_to": version.effective_to.isoformat() if version.effective_to else None,
        "approval_status": version.approval_status,
        "audience": version.audience,
        "business_lines": list(version.business_lines or []),
        "jurisdictions": list(version.jurisdictions or []),
        "source_document": version.source_document,
        "is_current": version.is_current,
    }


def audit_payload(entry: AuditEntry) -> dict[str, Any]:
    return {
        "audit_id": entry.audit_id,
        "at": entry.at.isoformat(),
        "actor": entry.actor,
        "action": entry.action,
        "entity": entry.entity,
        "entity_id": entry.entity_id,
        "before": entry.before,
        "after": entry.after,
        "request_id": entry.request_id,
    }
