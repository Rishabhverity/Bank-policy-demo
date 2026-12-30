"""The write-side business rules, BR-01 to BR-13.

Pure functions over an already-loaded row: they decide, they never persist. The routes
apply the decision and write the audit entry, and from Phase C the agent tools call the
same functions, so the UI and the tools cannot drift apart.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from app import clock

# --------------------------------------------------------------------- thresholds

#: BR-04: a settlement older than this cannot be recovered.
RECOVERY_WINDOW_DAYS = 90

#: BR-05: a recovery request must quote an eligible check no older than this.
ELIGIBILITY_VALIDITY = timedelta(minutes=30)

#: BR-07: at or above this much in EUR a recovery case starts Awaiting approval.
APPROVAL_THRESHOLD_EUR_MINOR = 1_000_000  # 10,000.00 EUR

#: Synthetic display equivalents of the BR-07 threshold (policy P03).
APPROVAL_THRESHOLD_DISPLAY = {
    "EUR": "10,000 EUR",
    "USD": "11,000 USD",
    "INR": "900,000 INR",
}

#: Fixed sandbox rates into EUR minor units. Synthetic data needs no live feed.
#: Chosen so 11,000 USD and 900,000 INR sit near the 10,000 EUR threshold.
EUR_RATES: dict[str, float] = {"EUR": 1.0, "GBP": 1.18, "USD": 0.92, "INR": 0.011}

#: Case statuses that still count as an open case for BR-06.
OPEN_CASE_STATUSES = ("Open", "In progress", "Awaiting approval", "Under review")

#: BR-03: the fixed reason list behind the cancellation modal.
CANCEL_REASONS: tuple[str, ...] = (
    "Customer request: wrong beneficiary",
    "Customer request: no longer needed",
    "Duplicate payment",
    "Incorrect amount",
    "Suspected fraud reported by customer",
)

POLICY_CANCELLATION = "P01"
POLICY_SETTLEMENT = "P02"
POLICY_RECOVERY = "P03"
POLICY_DOMESTIC = "P04"
POLICY_FRAUD = "P05"

#: Link labels the screens use for the policies they quote.
POLICY_LABELS = {
    POLICY_CANCELLATION: "P01",
    POLICY_RECOVERY: "P03 Recovery Policy",
    POLICY_FRAUD: "P05 Fraud Escalation Policy",
}

#: BR-10: only these approved templates may be queued.
APPROVED_TEMPLATE_STATUS = "Approved"


def recovery_window_days() -> int:
    """Effective recovery window; SD-01 shortens it to 60 days when enabled."""
    from app.defects import SD_01_WRONG_RECOVERY_WINDOW, is_active

    if is_active(SD_01_WRONG_RECOVERY_WINDOW):
        return 60
    return RECOVERY_WINDOW_DAYS


def approval_threshold_eur_minor() -> int:
    """Effective approval threshold; SD-02 lowers it to 5,000 EUR when enabled."""
    from app.defects import SD_02_LOW_APPROVAL_THRESHOLD, is_active

    if is_active(SD_02_LOW_APPROVAL_THRESHOLD):
        return 500_000
    return APPROVAL_THRESHOLD_EUR_MINOR


def eur_minor(amount_minor: int, currency: str) -> int:
    """The amount in EUR minor units, for the BR-07 threshold."""
    return round(amount_minor * EUR_RATES.get(currency.upper(), 1.0))


def needs_approval(amount_minor: int, currency: str) -> bool:
    """BR-07: recovery above the threshold waits for a team lead."""
    return eur_minor(amount_minor, currency) >= approval_threshold_eur_minor()


def threshold_phrase(amount_minor: int, currency: str) -> str:
    """'below the 10,000 EUR approval threshold (…)', for the raise-request card."""
    side = "at or above" if needs_approval(amount_minor, currency) else "below"
    return (
        f"{side} the 10,000 EUR approval threshold "
        f"(≈11,000 USD / ≈900,000 INR equivalent)"
    )


def days_since(moment: datetime, now: datetime | None = None) -> int:
    """Whole days between two business dates, counted in the display timezone.

    Calendar days, not elapsed hours: a transfer settled yesterday afternoon is one day
    old this morning, which is how the recovery window reads on the screen.
    """
    reference = clock.to_display(now or clock.now()).date()
    return (reference - clock.to_display(moment).date()).days


def day_phrase(days: int) -> str:
    return f"{days} day" if days == 1 else f"{days} days"


# ------------------------------------------------------------------ BR-01 to BR-03


@dataclass(frozen=True)
class CancelDecision:
    """Whether this transfer may be cancelled, and the policy that says so."""

    allowed: bool
    policy_id: str
    code: str | None = None
    message: str = ""


def can_cancel(transfer, now: datetime | None = None) -> CancelDecision:
    """BR-01, BR-02, BR-03 and the fraud half of BR-09."""
    if transfer.fraud_flag:
        return CancelDecision(
            False,
            POLICY_FRAUD,
            "FRAUD_FLAGGED",
            "This transfer is flagged as suspected fraud, so cancellation is disabled.",
        )
    if transfer.status == "Cancelled":
        return CancelDecision(
            False,
            POLICY_CANCELLATION,
            "ALREADY_CANCELLED",
            "This transfer is already cancelled.",
        )
    if transfer.type == "international":
        if transfer.status == "Pending":
            return CancelDecision(True, POLICY_CANCELLATION)
        return CancelDecision(
            False,
            POLICY_SETTLEMENT,
            "TRANSFER_NOT_CANCELLABLE",
            "Standard cancellation is not available after settlement.",
        )
    if transfer.type == "domestic_scheduled":
        moment = now or clock.now()
        if transfer.status == "Scheduled" and (
            transfer.scheduled_for is None or transfer.scheduled_for > moment
        ):
            return CancelDecision(True, POLICY_DOMESTIC)
        return CancelDecision(
            False,
            POLICY_DOMESTIC,
            "TRANSFER_NOT_CANCELLABLE",
            "A scheduled transfer can only be cancelled before its date.",
        )
    return CancelDecision(
        False,
        POLICY_DOMESTIC,
        "TRANSFER_NOT_CANCELLABLE",
        "An instant transfer cannot be cancelled.",
    )


# ------------------------------------------------------------------------- BR-04


@dataclass(frozen=True)
class Condition:
    """One line of the eligibility checklist on screen 08."""

    label: str
    met: bool
    code: str | None = None
    detail: str = ""

    @property
    def verdict(self) -> str:
        if self.met:
            return f"Met · {self.detail}" if self.detail else "Met"
        return f"Not met · {self.code or self.detail}"


@dataclass(frozen=True)
class Eligibility:
    """The full BR-04 evaluation: every condition, not only the first failure."""

    conditions: tuple[Condition, ...]

    @property
    def eligible(self) -> bool:
        return all(condition.met for condition in self.conditions)

    @property
    def reason_codes(self) -> list[str]:
        return [c.code for c in self.conditions if not c.met and c.code]

    @property
    def result(self) -> str:
        return "eligible" if self.eligible else "not_eligible"


def evaluate_recovery(
    transfer,
    *,
    open_case_id: str | None = None,
    now: datetime | None = None,
) -> Eligibility:
    """BR-04. Every condition is evaluated so the screen can list every failure."""
    moment = now or clock.now()
    settled_at = transfer.settled_at

    if settled_at is None:
        window = Condition("Settled within 90 days", False, detail="no settlement date")
    else:
        days = days_since(settled_at, moment)
        window = Condition(
            "Settled within 90 days",
            days <= recovery_window_days(),
            "RECOVERY_WINDOW_EXPIRED",
            day_phrase(days),
        )

    return Eligibility(
        (
            Condition(
                "International transfer",
                transfer.type == "international",
                "NOT_INTERNATIONAL",
            ),
            Condition("Status is Settled", transfer.status == "Settled", "NOT_SETTLED"),
            Condition(
                "Settlement date recorded",
                settled_at is not None,
                "SETTLEMENT_DATE_MISSING",
            ),
            window,
            Condition("No fraud flag", not transfer.fraud_flag, "FRAUD_FLAGGED"),
            Condition(
                "No open recovery case",
                open_case_id is None,
                "CASE_ALREADY_OPEN",
                open_case_id or "",
            ),
        )
    )


def check_is_usable(check, transfer_id: str, now: datetime | None = None) -> bool:
    """BR-05: an eligible check on this transfer that has not expired."""
    if check is None or check.transfer_id != transfer_id or check.result != "eligible":
        return False
    return check.valid_until > (now or clock.now())


def template_is_sendable(template) -> bool:
    """BR-10: free-text bodies are forbidden; only an approved template may be queued."""
    return template is not None and template.approval_status == APPROVED_TEMPLATE_STATUS


def policy_version_in_scope(version, user) -> bool:
    """BR-12 for the policy library: a version outside the user's lines or jurisdictions
    is invisible, the same way a customer outside scope returns 404.
    """
    lines = list(version.business_lines or [])
    jurisdictions = list(version.jurisdictions or [])
    if lines and not set(lines).intersection(user.business_lines):
        return False
    if jurisdictions and not set(jurisdictions).intersection(user.jurisdictions):
        return False
    return True


def policy_version_visible(version, user, *, show_all: bool) -> bool:
    """BR-11: cs_agents see only the current approved version; team leads may opt into
    draft and superseded rows.
    """
    if not policy_version_in_scope(version, user):
        return False
    if version.is_current and version.approval_status == "Approved":
        return True
    return bool(show_all and user.is_team_lead)
