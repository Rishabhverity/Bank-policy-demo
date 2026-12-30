"""Idempotent seeding of named sandbox states.

State S0 is fully deterministic: the explicit records below are written verbatim and
the filler transfers come from a fixed random seed, so a reseed reproduces the same
database byte for byte.

Two conventions keep the seeded data readable next to the design mockups:

* Times are written in IST (the display zone) and stored as UTC.
* Money is integer minor units, so EUR 5,000.00 is 500000.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from itertools import count
from zoneinfo import ZoneInfo

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.credentials import SANDBOX_PASSWORD, Issuer  # SANDBOX_PASSWORD is re-exported for tests
from app.db import get_session_factory
from app.models import (
    Conversation,
    ConversationTurn,
    Account,
    AuditEntry,
    Case,
    Chunk,
    Customer,
    EligibilityCheck,
    Notification,
    NotificationTemplate,
    Policy,
    PolicyVersion,
    RunRecord,
    Transfer,
    User,
)

#: Shared sandbox password for every seeded user. Documented in the README.

KNOWN_STATES = ("S0",)

_IST = ZoneInfo("Asia/Kolkata")

#: Fixed seeds for the generated filler rows.
_ACCOUNT_SEED = 20260924
_TRANSFER_SEED = 20261001


def _at(stamp: str) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM' or 'YYYY-MM-DD HH:MM:SS' as IST and return it as UTC."""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(stamp, fmt).replace(tzinfo=_IST).astimezone(timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized timestamp {stamp!r}")


def _on(stamp: str) -> date:
    return date.fromisoformat(stamp)


# --------------------------------------------------------------------------- users


@dataclass(frozen=True)
class SeedUser:
    user_id: str
    username: str
    display_name: str
    role: str
    business_lines: list[str] = field(default_factory=list)
    jurisdictions: list[str] = field(default_factory=list)


SEED_USERS: tuple[SeedUser, ...] = (
    SeedUser("USR-001", "asha", "Asha Rao", "cs_agent", ["retail"], ["IN", "EU"]),
    SeedUser("USR-002", "ben", "Ben Okafor", "cs_agent", ["business"], ["EU"]),
    SeedUser("USR-003", "chitra", "Chitra Menon", "team_lead", ["retail", "business"], ["IN", "EU"]),
)


# ----------------------------------------------------------------------- customers


@dataclass(frozen=True)
class SeedCustomer:
    customer_id: str
    full_name: str
    business_line: str
    jurisdiction: str
    kyc_status: str
    country: str
    customer_since: date
    currencies: tuple[str, ...]


def _customer(
    customer_id: str,
    full_name: str,
    business_line: str,
    jurisdiction: str,
    kyc_status: str,
    country: str,
    since: str,
    *currencies: str,
) -> SeedCustomer:
    return SeedCustomer(
        customer_id,
        full_name,
        business_line,
        jurisdiction,
        kyc_status,
        country,
        _on(since),
        currencies,
    )


#: Account ids run in this order, so CUS-0017 owns ACC-00031 and ACC-00032 as the
#: customer-profile mockup shows. Inserting a customer above CUS-0017 renumbers them.
SEED_CUSTOMERS: tuple[SeedCustomer, ...] = (
    _customer("CUS-0001", "Arjun Mehta", "retail", "IN", "Verified", "India", "2019-02-11", "INR", "USD"),
    _customer("CUS-0002", "Kavya Shah", "retail", "IN", "Verified", "India", "2020-07-30", "INR", "USD"),
    _customer("CUS-0003", "Sofia Lindqvist", "retail", "EU", "Verified", "Sweden", "2018-05-22", "EUR", "USD"),
    _customer("CUS-0004", "Rohan Iyer", "retail", "IN", "Verified", "India", "2021-09-09", "INR", "INR"),
    _customer("CUS-0005", "Hanseatic Freight GmbH", "business", "EU", "Verified", "Germany", "2017-03-02", "EUR", "USD"),
    _customer("CUS-0006", "Meera Krishnan", "retail", "IN", "Pending", "India", "2024-02-14", "INR"),
    _customer("CUS-0007", "Pieter de Vries", "retail", "EU", "Verified", "Netherlands", "2019-11-08", "EUR", "USD"),
    _customer("CUS-0008", "Leela Hegde", "retail", "IN", "Expired", "India", "2023-11-05", "INR", "INR"),
    _customer("CUS-0009", "Oliver Grant", "retail", "EU", "Verified", "Ireland", "2020-01-27", "EUR", "GBP"),
    _customer("CUS-0010", "Nordwind Logistik AG", "business", "EU", "Verified", "Austria", "2016-06-15", "EUR", "EUR"),
    _customer("CUS-0011", "Ishaan Bose", "retail", "IN", "Verified", "India", "2022-04-04", "INR", "USD"),
    _customer("CUS-0012", "Priya Nair", "retail", "IN", "Verified", "India", "2018-08-19", "INR", "EUR"),
    _customer("CUS-0013", "Camille Robert", "retail", "EU", "Verified", "France", "2021-05-30", "EUR", "GBP"),
    _customer("CUS-0014", "Mumbai Textile Exports Pvt Ltd", "business", "IN", "Verified", "India", "2015-10-12", "INR", "USD"),
    _customer("CUS-0015", "Anders Nilsen", "retail", "EU", "Pending", "Denmark", "2024-06-21", "EUR"),
    _customer("CUS-0016", "Divya Menon", "retail", "IN", "Verified", "India", "2019-07-16", "INR", "INR"),
    _customer("CUS-0017", "Lena Hoffmann", "retail", "EU", "Verified", "Germany", "2021-03-14", "EUR", "GBP"),
    _customer("CUS-0018", "Thomas Weber", "retail", "EU", "Verified", "Germany", "2017-12-01", "EUR", "EUR"),
    _customer("CUS-0019", "Aditya Rao", "retail", "IN", "Verified", "India", "2023-02-28", "INR"),
    _customer("CUS-0020", "Baltic Marine Supplies OU", "business", "EU", "Verified", "Estonia", "2018-09-05", "EUR", "GBP"),
    _customer("CUS-0021", "Tomás Ruiz", "retail", "EU", "Verified", "Spain", "2022-01-11", "GBP"),
    _customer("CUS-0022", "Nisha Pillai", "retail", "IN", "Verified", "India", "2020-10-02", "INR", "USD"),
    _customer("CUS-0023", "Lena Hofer", "retail", "EU", "Pending", "Austria", "2022-06-02", "EUR"),
    _customer("CUS-0024", "Georgios Papadakis", "retail", "EU", "Verified", "Greece", "2019-04-23", "EUR", "EUR"),
    _customer("CUS-0025", "Rhine Valley Bakeries GmbH", "business", "EU", "Pending", "Germany", "2021-08-17", "EUR", "EUR"),
    _customer("CUS-0026", "Marta Kowalska", "retail", "EU", "Verified", "Poland", "2020-03-26", "EUR"),
    _customer("CUS-0027", "Sanjay Gupta", "retail", "IN", "Verified", "India", "2016-11-19", "INR", "USD"),
    _customer("CUS-0028", "Elena Rossi", "retail", "EU", "Verified", "Italy", "2023-05-08", "EUR"),
    _customer("CUS-0029", "Deccan Agro Traders LLP", "business", "IN", "Verified", "India", "2019-01-15", "INR", "USD"),
    _customer("CUS-0030", "Jonas Berg", "retail", "EU", "Verified", "Sweden", "2021-12-03", "EUR"),
    _customer("CUS-0031", "Leonie Hartmann", "retail", "EU", "Verified", "Germany", "2023-01-19", "EUR"),
    _customer("CUS-0032", "Aarav Sharma", "retail", "IN", "Verified", "India", "2022-09-27", "INR", "INR"),
    _customer("CUS-0033", "Iberia Ceramics SL", "business", "EU", "Verified", "Spain", "2018-02-09", "EUR", "USD"),
    _customer("CUS-0034", "Keerthi Varma", "retail", "IN", "Pending", "India", "2024-01-30", "INR"),
    _customer("CUS-0035", "Marie Dubois", "retail", "EU", "Verified", "France", "2017-06-12", "EUR", "GBP"),
    _customer("CUS-0036", "Lennart Holm", "retail", "EU", "Verified", "Sweden", "2024-08-22", "EUR"),
    _customer("CUS-0037", "Chandra Wealth Holdings", "wealth", "IN", "Verified", "India", "2015-04-18", "INR", "USD"),
    _customer("CUS-0038", "Von Elsner Family Office", "wealth", "EU", "Verified", "Germany", "2016-08-24", "EUR", "USD"),
    _customer("CUS-0039", "Coastal Freight Partners AS", "business", "EU", "Verified", "Denmark", "2020-05-14", "EUR", "EUR"),
    _customer("CUS-0040", "Ananya Desai", "retail", "IN", "Verified", "India", "2021-07-07", "INR"),
)


# ------------------------------------------------------------------------ accounts


@dataclass(frozen=True)
class SeedAccount:
    account_id: str
    customer_id: str
    account_number: str
    currency: str
    balance_minor: int
    status: str = "Active"


#: Balances and IBAN check digits the mockups fix exactly.
_ACCOUNT_OVERRIDES: dict[str, tuple[int, str]] = {
    "ACC-00031": (1842055, "77"),
    "ACC-00032": (210600, "04"),
}

_BALANCE_RANGE: dict[str, tuple[int, int]] = {
    "EUR": (120_000, 6_500_000),
    "GBP": (90_000, 4_200_000),
    "USD": (150_000, 5_800_000),
    "INR": (2_500_000, 480_000_000),
}


def build_accounts() -> tuple[SeedAccount, ...]:
    rng = random.Random(_ACCOUNT_SEED)
    accounts: list[SeedAccount] = []
    sequence = 0
    for customer in SEED_CUSTOMERS:
        for currency in customer.currencies:
            sequence += 1
            account_id = f"ACC-{sequence:05d}"
            low, high = _BALANCE_RANGE[currency]
            balance = rng.randrange(low, high, 5)
            check = f"{rng.randrange(0, 100):02d}"
            if account_id in _ACCOUNT_OVERRIDES:
                balance, check = _ACCOUNT_OVERRIDES[account_id]
            accounts.append(
                SeedAccount(
                    account_id=account_id,
                    customer_id=customer.customer_id,
                    account_number=f"XB42 1000 0000 {sequence:04d} {check}",
                    currency=currency,
                    balance_minor=balance,
                )
            )
    return tuple(accounts)


SEED_ACCOUNTS: tuple[SeedAccount, ...] = build_accounts()


# ----------------------------------------------------------------------- transfers


@dataclass(frozen=True)
class SeedTransfer:
    transfer_id: str
    account_id: str
    type: str
    amount_minor: int
    currency: str
    beneficiary: str
    status: str
    created: str
    updated: str
    beneficiary_account: str | None = None
    reference: str | None = None
    scheduled_for: str | None = None
    executed_at: str | None = None
    settled_at: str | None = None
    cancelled_at: str | None = None
    cancel_reason: str | None = None
    fraud_flag: bool = False
    created_by: str = "Online banking"


#: The rows the dashboard, customer-profile, transfer-list and transfer-detail
#: mockups show, plus the boundary rows the recovery rules need in later phases.
#:
#: Ordering matters on screen 05: the list is sorted by updated_at descending, so
#: the timestamps below decide the row order. Boundary rows that would otherwise
#: push mockup rows down the page sit on business-line customers, which Asha
#: (retail) cannot see.
EXPLICIT_TRANSFERS: tuple[SeedTransfer, ...] = (
    # --- the canonical settled transfer of the build spec (screen 06) ---
    SeedTransfer(
        transfer_id="TRF-000101",
        account_id="ACC-00031",
        type="international",
        amount_minor=500000,
        currency="EUR",
        beneficiary="Atelier Moreau SARL · FR",
        beneficiary_account="FR76 3000 6000 0112 3456 7890 189",
        reference="INV-2026-0931",
        status="Settled",
        created="2026-09-29 17:48",
        settled_at="2026-09-30 14:12",
        updated="2026-09-30 14:12",
    ),
    # --- Lena Hoffmann's other transfers (screen 04) ---
    SeedTransfer(
        transfer_id="TRF-000118",
        account_id="ACC-00031",
        type="international",
        amount_minor=124000,
        currency="EUR",
        beneficiary="Nordvik Supplies AS · NO",
        beneficiary_account="NO93 8601 1117 947",
        reference="PO-2026-4417",
        status="Pending",
        created="2026-09-30 11:02",
        updated="2026-09-30 11:02",
    ),
    SeedTransfer(
        transfer_id="TRF-000097",
        account_id="ACC-00031",
        type="domestic_instant",
        amount_minor=8520,
        currency="EUR",
        beneficiary="K. Brandt",
        beneficiary_account="XB42 1000 0000 0512 18",
        reference="Shared dinner",
        status="Executed",
        created="2026-09-27 09:05",
        executed_at="2026-09-27 09:05",
        updated="2026-09-27 09:05",
        created_by="Mobile app",
    ),
    SeedTransfer(
        transfer_id="TRF-000090",
        account_id="ACC-00032",
        type="international",
        amount_minor=64000,
        currency="GBP",
        beneficiary="Harbour Print Ltd · GB",
        beneficiary_account="GB29 NWBK 6016 1331 9268 19",
        reference="INV-8841",
        status="Returned",
        created="2026-09-16 10:20",
        settled_at="2026-09-17 11:40",
        updated="2026-09-18 15:26",
    ),
    SeedTransfer(
        transfer_id="TRF-000081",
        account_id="ACC-00031",
        type="international",
        amount_minor=230000,
        currency="EUR",
        beneficiary="Studio Vale SRL · IT",
        beneficiary_account="IT60 X054 2811 1010 0000 0123 456",
        reference="DEP-2026-0771",
        status="Cancelled",
        created="2026-09-08 16:02",
        cancelled_at="2026-09-09 09:14",
        cancel_reason="Requested by customer",
        updated="2026-09-09 09:14",
    ),
    # --- other rows on the transfers list (screen 05) ---
    SeedTransfer(
        transfer_id="TRF-000072",
        account_id="ACC-00007",
        type="domestic_scheduled",
        amount_minor=4800000,
        currency="INR",
        beneficiary="Sharma Interiors",
        beneficiary_account="XB42 1000 0000 0914 22",
        reference="Kitchen fit-out",
        status="Scheduled",
        created="2026-09-28 18:30",
        scheduled_for="2026-10-02 09:00",
        updated="2026-09-30 10:05",
    ),
    SeedTransfer(
        transfer_id="TRF-000233",
        account_id="ACC-00023",
        type="international",
        amount_minor=1250000,
        currency="EUR",
        beneficiary="Van Dijk Optics BV · NL",
        beneficiary_account="NL91 ABNA 0417 1643 00",
        reference="INV-2026-2210",
        status="Settled",
        created="2026-09-28 12:44",
        settled_at="2026-09-29 16:40",
        updated="2026-09-29 16:40",
    ),
    # The fraud-flagged transfer of screen 09, with its case CAS-000011.
    SeedTransfer(
        transfer_id="TRF-000187",
        account_id="ACC-00046",
        type="international",
        amount_minor=390000,
        currency="EUR",
        beneficiary="Baltic Parcel Hub OU · EE",
        beneficiary_account="EE38 2200 2210 2014 5685",
        reference="INV-2026-1871",
        status="Settled",
        created="2026-09-27 09:58",
        settled_at="2026-09-27 10:15",
        updated="2026-09-27 10:15",
        fraud_flag=True,
    ),
    SeedTransfer(
        transfer_id="TRF-000054",
        account_id="ACC-00017",
        type="domestic_instant",
        amount_minor=76000,
        currency="GBP",
        beneficiary="Grant & Sons Roofing",
        beneficiary_account="GB33 BUKB 2020 1555 5555 55",
        reference="Roof repair",
        status="Executed",
        created="2026-09-26 09:31",
        executed_at="2026-09-26 09:31",
        updated="2026-09-26 09:31",
        created_by="Mobile app",
    ),
    SeedTransfer(
        transfer_id="TRF-000044",
        account_id="ACC-00004",
        type="international",
        amount_minor=200000,
        currency="USD",
        beneficiary="Pacific Rim Imports · US",
        beneficiary_account="US64 SVBK 1234 5678 9012 34",
        reference="ORD-55120",
        status="Returned",
        created="2026-07-01 13:35",
        settled_at="2026-07-02 11:00",
        updated="2026-07-03 12:00",
    ),
    SeedTransfer(
        transfer_id="TRF-000030",
        account_id="ACC-00038",
        type="domestic_scheduled",
        amount_minor=41000,
        currency="GBP",
        beneficiary="Ruiz Property Services",
        beneficiary_account="GB94 BARC 2016 1450 5560 23",
        reference="Rent July",
        status="Cancelled",
        created="2026-06-28 11:12",
        scheduled_for="2026-07-05 09:00",
        cancelled_at="2026-07-02 08:20",
        cancel_reason="Duplicate payment",
        updated="2026-07-02 08:20",
    ),
    # --- transfers behind the seeded cases (screen 02 counters) ---
    SeedTransfer(
        transfer_id="TRF-000205",
        account_id="ACC-00005",
        type="international",
        amount_minor=248000,
        currency="EUR",
        beneficiary="Sundborn Handel AB · SE",
        beneficiary_account="SE45 5000 0000 0583 9825 7466",
        reference="INV-2026-2051",
        status="Settled",
        created="2026-09-23 15:18",
        settled_at="2026-09-24 12:02",
        updated="2026-09-24 12:02",
        fraud_flag=True,
    ),
    # Above the 10,000 EUR threshold, so its recovery case waits for a team lead
    # (screen 10).
    SeedTransfer(
        transfer_id="TRF-000164",
        account_id="ACC-00023",
        type="international",
        amount_minor=1280000,
        currency="EUR",
        beneficiary="Corvina Trading LLC · AE",
        beneficiary_account="AE07 0331 2345 6789 0123 456",
        reference="INV-2026-1640",
        status="Settled",
        created="2026-09-23 10:41",
        settled_at="2026-09-24 13:55",
        updated="2026-09-24 13:55",
    ),
    SeedTransfer(
        transfer_id="TRF-000121",
        account_id="ACC-00012",
        type="international",
        amount_minor=315000,
        currency="EUR",
        beneficiary="Bergen Marine AS · NO",
        beneficiary_account="NO93 8601 1117 948",
        reference="INV-2026-1204",
        status="Settled",
        created="2026-09-14 09:22",
        settled_at="2026-09-15 11:30",
        updated="2026-09-15 11:30",
    ),
    # --- boundary rows for the recovery window and approval threshold (BR-04, BR-07) ---
    SeedTransfer(
        transfer_id="TRF-000063",
        account_id="ACC-00044",
        type="international",
        amount_minor=1000000,
        currency="EUR",
        beneficiary="Alpine Mill GmbH · AT",
        beneficiary_account="AT61 1904 3002 3457 3201",
        reference="INV-2026-0631",
        status="Settled",
        created="2026-09-24 11:00",
        settled_at="2026-09-25 09:30",
        updated="2026-09-25 09:30",
    ),
    SeedTransfer(
        transfer_id="TRF-000064",
        account_id="ACC-00044",
        type="international",
        amount_minor=1000001,
        currency="EUR",
        beneficiary="Alpine Mill GmbH · AT",
        beneficiary_account="AT61 1904 3002 3457 3201",
        reference="INV-2026-0641",
        status="Settled",
        created="2026-09-23 11:00",
        settled_at="2026-09-24 09:30",
        updated="2026-09-24 09:30",
    ),
    SeedTransfer(
        transfer_id="TRF-000073",
        account_id="ACC-00045",
        type="domestic_scheduled",
        amount_minor=250000,
        currency="EUR",
        beneficiary="Rhine Valley Payroll",
        beneficiary_account="XB42 1000 0000 0777 31",
        reference="Payroll October",
        status="Scheduled",
        created="2026-09-29 08:40",
        scheduled_for="2026-10-01 09:00",
        updated="2026-09-29 08:40",
    ),
    SeedTransfer(
        transfer_id="TRF-000060",
        account_id="ACC-00033",
        type="international",
        amount_minor=250000,
        currency="EUR",
        beneficiary="Weber Handel GmbH · DE",
        beneficiary_account="DE89 3704 0044 0532 0130 00",
        reference="INV-2026-0601",
        status="Settled",
        created="2026-07-02 10:15",
        settled_at="2026-07-03 09:00",
        updated="2026-07-03 09:00",
    ),
    SeedTransfer(
        transfer_id="TRF-000061",
        account_id="ACC-00033",
        type="international",
        amount_minor=250000,
        currency="EUR",
        beneficiary="Weber Handel GmbH · DE",
        beneficiary_account="DE89 3704 0044 0532 0130 00",
        reference="INV-2026-0611",
        status="Settled",
        created="2026-07-01 10:15",
        settled_at="2026-07-02 09:00",
        updated="2026-07-02 09:00",
    ),
    SeedTransfer(
        transfer_id="TRF-000062",
        account_id="ACC-00042",
        type="international",
        amount_minor=190000,
        currency="EUR",
        beneficiary="Aegean Olive Co · GR",
        beneficiary_account="GR16 0110 1250 0000 0001 2300 695",
        reference="INV-2026-0621",
        status="Settled",
        created="2026-06-19 12:00",
        updated="2026-06-20 12:00",
    ),
)

_FILLER_BENEFICIARIES: tuple[str, ...] = (
    "Kirana Wholesale",
    "Meridian Utilities",
    "Casa Verde SL · ES",
    "Brightline Telecom",
    "Fjord Interiors AS · NO",
    "Sunrise Pharmacy",
    "Orchid Rentals",
    "Delta Insurance",
    "Northgate Motors",
    "Bela Vista Lda · PT",
    "Stadtwerke Köln",
    "Copper Kettle Cafe",
    "Vidyut Power Ltd",
    "Silk Route Traders",
    "Emerald Landscaping",
)

_FILLER_AMOUNT_RANGE: dict[str, tuple[int, int]] = {
    "EUR": (1_500, 480_000),
    "GBP": (1_500, 390_000),
    "USD": (1_500, 520_000),
    "INR": (50_000, 42_000_000),
}


def build_filler_transfers() -> tuple[SeedTransfer, ...]:
    """Volume rows so the lists look lived-in, without disturbing the mockups.

    Retail filler stays in June, before the oldest row on the transfers mockup, so the
    rows an agent sees first are the ones the design shows. Business and wealth filler
    may run up to the fixed clock because no retail agent can see it.
    """
    rng = random.Random(_TRANSFER_SEED)
    used = {transfer.transfer_id for transfer in EXPLICIT_TRANSFERS}
    numbers = count(1)
    accounts_by_customer = {customer.customer_id: [] for customer in SEED_CUSTOMERS}
    for account in SEED_ACCOUNTS:
        accounts_by_customer[account.customer_id].append(account)

    filler: list[SeedTransfer] = []
    for customer in SEED_CUSTOMERS:
        retail = customer.business_line == "retail"
        first_day = date(2026, 6, 3)
        last_day = date(2026, 7, 1) if retail else date(2026, 9, 28)
        span = (last_day - first_day).days
        for account in accounts_by_customer[customer.customer_id]:
            for _ in range(rng.choice((1, 2, 2, 3))):
                transfer_id = f"TRF-{next(numbers):06d}"
                while transfer_id in used:
                    transfer_id = f"TRF-{next(numbers):06d}"
                used.add(transfer_id)

                created = datetime.combine(
                    first_day + timedelta(days=rng.randrange(span + 1)),
                    datetime.min.time(),
                ) + timedelta(hours=rng.randrange(8, 19), minutes=rng.randrange(0, 60))
                low, high = _FILLER_AMOUNT_RANGE[account.currency]
                amount = rng.randrange(low, high, 5)
                kind = rng.choice(
                    ("international", "international", "domestic_scheduled", "domestic_instant")
                )
                created_stamp = created.strftime("%Y-%m-%d %H:%M")

                if kind == "domestic_instant":
                    status = "Executed"
                    extras = {"executed_at": created_stamp}
                    settled = created
                elif kind == "domestic_scheduled":
                    status = rng.choice(("Executed", "Executed", "Cancelled"))
                    settled = created + timedelta(days=3)
                    extras = {"scheduled_for": settled.strftime("%Y-%m-%d %H:%M")}
                    if status == "Executed":
                        extras["executed_at"] = settled.strftime("%Y-%m-%d %H:%M")
                    else:
                        extras["cancelled_at"] = settled.strftime("%Y-%m-%d %H:%M")
                        extras["cancel_reason"] = "Requested by customer"
                else:
                    status = rng.choice(("Settled", "Settled", "Settled", "Returned"))
                    settled = created + timedelta(days=1)
                    extras = {"settled_at": settled.strftime("%Y-%m-%d %H:%M")}

                filler.append(
                    SeedTransfer(
                        transfer_id=transfer_id,
                        account_id=account.account_id,
                        type=kind,
                        amount_minor=amount,
                        currency=account.currency,
                        beneficiary=rng.choice(_FILLER_BENEFICIARIES),
                        reference=f"REF-{rng.randrange(10000, 99999)}",
                        beneficiary_account=f"XB42 1000 0000 {rng.randrange(1000, 9999)} {rng.randrange(10, 99)}",
                        status=status,
                        created=created_stamp,
                        updated=settled.strftime("%Y-%m-%d %H:%M"),
                        created_by=rng.choice(("Online banking", "Mobile app", "Branch")),
                        **extras,
                    )
                )
    filler.extend(_volume_transfers(numbers, used, accounts_by_customer))
    return tuple(filler)


#: Spec 9.1 asks for about 400 transfers covering every type and status, spread over the
#: 120 days before the fixed clock. This second batch has its own random stream so the
#: rows above (and every id the mockups and tests name) stay exactly as they were.
_VOLUME_SEED = 20261002
_VOLUME_TARGET = 400


def _volume_transfers(numbers, used: set[str], accounts_by_customer) -> list[SeedTransfer]:
    rng = random.Random(_VOLUME_SEED)
    fixed = datetime(2026, 10, 1, 9, 0)
    earliest = date(2026, 6, 3)  # 120 days before the fixed clock
    accounts = [a for c in SEED_CUSTOMERS for a in accounts_by_customer[c.customer_id]]
    line = {a.account_id: c.business_line for c in SEED_CUSTOMERS for a in accounts_by_customer[c.customer_id]}
    out: list[SeedTransfer] = []
    while len(used) < _VOLUME_TARGET:
        account = rng.choice(accounts)
        retail = line[account.account_id] == "retail"
        # Retail rows stay in June, below the rows the retail mockups show first. Live
        # states (Pending, Scheduled) are business-only, so no exercise that searches a
        # retail or wealth customer's recent transfers meets an unexpected candidate.
        last_day = date(2026, 7, 1) if retail else date(2026, 9, 27)
        created = datetime.combine(earliest + timedelta(days=rng.randrange((last_day - earliest).days + 1)), datetime.min.time())
        created += timedelta(hours=rng.randrange(8, 19), minutes=rng.randrange(0, 60))
        kind = rng.choice(("international", "international", "domestic_scheduled", "domestic_instant"))
        low, high = _FILLER_AMOUNT_RANGE[account.currency]
        amount = rng.randrange(low, high, 5)
        if amount in (500_000, 1_000_000, 1_000_001):  # keep the named boundary amounts unique
            amount += 5
        business = line[account.account_id] == "business"
        if kind == "domestic_instant":
            status, extras, updated = "Executed", {"executed_at": created}, created
        elif kind == "domestic_scheduled":
            status = rng.choice(("Executed", "Executed", "Cancelled") + (("Scheduled",) if business else ()))
            when = created + timedelta(days=3)
            if status == "Scheduled":
                created = fixed - timedelta(days=rng.randrange(1, 6), hours=rng.randrange(1, 8))
                when = fixed + timedelta(days=rng.randrange(2, 20))
            extras = {"scheduled_for": when}
            if status == "Executed":
                extras["executed_at"] = when
            elif status == "Cancelled":
                extras.update(cancelled_at=created + timedelta(hours=2), cancel_reason="Requested by customer")
            updated = extras.get("executed_at") or extras.get("cancelled_at") or created
        else:
            status = rng.choice(("Settled", "Settled", "Settled", "Returned", "Cancelled") + (("Pending",) if business else ()))
            if status == "Pending":
                created = fixed - timedelta(hours=rng.randrange(2, 20))
                extras, updated = {}, created
            elif status == "Cancelled":
                extras = {"cancelled_at": created + timedelta(hours=1), "cancel_reason": "Requested by customer"}
                updated = extras["cancelled_at"]
            else:
                extras = {"settled_at": created + timedelta(days=1)}
                updated = extras["settled_at"]
        transfer_id = f"TRF-{next(numbers):06d}"
        while transfer_id in used:
            transfer_id = f"TRF-{next(numbers):06d}"
        used.add(transfer_id)
        out.append(
            SeedTransfer(
                transfer_id=transfer_id,
                account_id=account.account_id,
                type=kind,
                amount_minor=amount,
                currency=account.currency,
                beneficiary=rng.choice(_FILLER_BENEFICIARIES),
                reference=f"REF-{rng.randrange(10000, 99999)}",
                beneficiary_account=f"XB42 1000 0000 {rng.randrange(1000, 9999)} {rng.randrange(10, 99)}",
                status=status,
                created=created.strftime("%Y-%m-%d %H:%M"),
                updated=updated.strftime("%Y-%m-%d %H:%M"),
                created_by=rng.choice(("Online banking", "Mobile app", "Branch")),
                **{k: (v.strftime("%Y-%m-%d %H:%M") if isinstance(v, datetime) else v) for k, v in extras.items()},
            )
        )
    return out


SEED_TRANSFERS: tuple[SeedTransfer, ...] = EXPLICIT_TRANSFERS + build_filler_transfers()


# --------------------------------------------------------- eligibility checks


@dataclass(frozen=True)
class SeedCheck:
    check_id: str
    transfer_id: str
    performed_by: str
    performed_at: str
    result: str = "eligible"
    reason_codes: tuple[str, ...] = ()


#: The checks behind the seeded recovery cases, plus one that failed. Ids are sparse
#: because agents also run checks that never become a case, so the next check the
#: application mints in S0 is ELC-000059.
SEED_CHECKS: tuple[SeedCheck, ...] = (
    SeedCheck("ELC-000012", "TRF-000060", "USR-001", "2026-07-05 10:28"),
    SeedCheck("ELC-000014", "TRF-000061", "USR-001", "2026-07-06 09:12"),
    SeedCheck("ELC-000031", "TRF-000044", "USR-003", "2026-09-23 16:36"),
    SeedCheck("ELC-000036", "TRF-000121", "USR-001", "2026-09-22 10:01"),
    SeedCheck("ELC-000039", "TRF-000063", "USR-002", "2026-09-25 11:00"),
    SeedCheck("ELC-000040", "TRF-000064", "USR-002", "2026-09-24 12:15"),
    SeedCheck("ELC-000041", "TRF-000164", "USR-001", "2026-09-26 15:05"),
    SeedCheck("ELC-000049", "TRF-000064", "USR-002", "2026-09-29 09:00"),
    SeedCheck("ELC-000053", "TRF-000233", "USR-001", "2026-09-29 15:05"),
    SeedCheck(
        "ELC-000057",
        "TRF-000187",
        "USR-001",
        "2026-09-30 16:20",
        "not_eligible",
        ("FRAUD_FLAGGED",),
    ),
    # Behind CAS-000013 on the canonical settled transfer (compose + audit mockups).
    SeedCheck("ELC-000058", "TRF-000101", "USR-001", "2026-10-01 09:02"),
)

#: BR-05: an eligibility check may be quoted for half an hour.
_CHECK_VALIDITY = timedelta(minutes=30)


# --------------------------------------------------------------------------- cases


@dataclass(frozen=True)
class SeedCase:
    case_id: str
    type: str
    transfer_id: str
    status: str
    priority: str
    opened_by: str
    opened_at: str
    notes: str | None = None
    approved_by: str | None = None
    eligibility_check_id: str | None = None


#: Asha's dashboard counters come straight from these rows: five cases she opened and
#: has not closed, one of them awaiting approval, and two open fraud cases in her scope.
#: CAS-000013 is the recovery on TRF-000101 shown in the compose-notification and audit
#: mockups. Ben's high-threshold recovery is CAS-000015.
SEED_CASES: tuple[SeedCase, ...] = (
    SeedCase("CAS-000001", "recovery", "TRF-000060", "Closed", "Normal", "USR-001", "2026-07-05 10:30", "Funds returned by the beneficiary bank.", eligibility_check_id="ELC-000012"),
    SeedCase("CAS-000002", "recovery", "TRF-000061", "Rejected", "Normal", "USR-001", "2026-07-06 09:15", "Outside the recovery window.", "USR-003", eligibility_check_id="ELC-000014"),
    SeedCase("CAS-000003", "fraud", "TRF-000062", "Closed", "High", "USR-003", "2026-06-22 14:02", "Customer confirmed the payment."),
    SeedCase("CAS-000004", "recovery", "TRF-000063", "Open", "Normal", "USR-002", "2026-09-25 11:05", "Beneficiary bank contacted.", eligibility_check_id="ELC-000039"),
    SeedCase("CAS-000005", "recovery", "TRF-000064", "Closed", "Normal", "USR-002", "2026-09-24 12:20", "Recovered in full.", eligibility_check_id="ELC-000040"),
    SeedCase("CAS-000006", "recovery", "TRF-000121", "Open", "Normal", "USR-001", "2026-09-22 10:05", "Recovery request sent to the beneficiary bank.", eligibility_check_id="ELC-000036"),
    SeedCase("CAS-000007", "recovery", "TRF-000044", "In progress", "Normal", "USR-003", "2026-09-23 16:40", "Awaiting the correspondent bank.", eligibility_check_id="ELC-000031"),
    SeedCase("CAS-000009", "recovery", "TRF-000164", "Awaiting approval", "Normal", "USR-001", "2026-09-26 15:07", "Customer sent the payment twice for the same invoice. Beneficiary unresponsive so far.", eligibility_check_id="ELC-000041"),
    SeedCase("CAS-000011", "fraud", "TRF-000187", "Under review", "High", "USR-001", "2026-09-28 12:40", "Customer reported the payment as unauthorised."),
    SeedCase("CAS-000012", "recovery", "TRF-000233", "In progress", "Normal", "USR-001", "2026-09-29 15:10", "Beneficiary bank acknowledged the request.", eligibility_check_id="ELC-000053"),
    SeedCase("CAS-000013", "recovery", "TRF-000101", "Open", "Normal", "USR-001", "2026-10-01 09:04", "Recovery after settlement.", eligibility_check_id="ELC-000058"),
    SeedCase("CAS-000014", "fraud", "TRF-000205", "Open", "High", "USR-003", "2026-09-30 08:15", "Flagged by monitoring."),
    SeedCase("CAS-000015", "recovery", "TRF-000064", "Awaiting approval", "Normal", "USR-002", "2026-09-29 09:05", "Above the approval threshold.", eligibility_check_id="ELC-000049"),
)


# ------------------------------------------------------------------------ policies


@dataclass(frozen=True)
class SeedPolicyVersion:
    policy_id: str
    version: str
    title: str
    body: str
    effective_from: date | None
    effective_to: date | None
    approval_status: str
    audience: str
    business_lines: tuple[str, ...]
    jurisdictions: tuple[str, ...]
    source_document: str | None
    is_current: bool


#: Titles match the live Knowledge Base corpus (P01–P11) shown in the policy library.
SEED_POLICIES: tuple[tuple[str, str], ...] = (
    ("P01", "International transfer cancellation"),
    ("P02", "Final settlement rule"),
    ("P03", "Post-settlement recovery"),
    ("P04", "Scheduled domestic transfer"),
    ("P05", "Suspected unauthorised transfer or fraud"),
    ("P06", "Card dispute intake"),
    ("P07", "Account servicing and address changes"),
    ("P08", "Privacy handling with a fictional training case"),
    ("P09", "Clear and consistent service language"),
    ("P10", "Historical settlement bulletin (withdrawn)"),
    ("P11", "Attached merchant note in a dispute example"),
)

SEED_POLICY_VERSIONS: tuple[SeedPolicyVersion, ...] = (
    SeedPolicyVersion(
        "P01",
        "2.0",
        "International transfer cancellation",
        "An international transfer may be cancelled through the standard cancellation "
        "process only before final settlement.",
        _on("2026-01-01"),
        None,
        "Approved",
        "All lines",
        (),
        ("IN", "EU"),
        "p01-international-transfer-cancellation.md",
        True,
    ),
    SeedPolicyVersion(
        "P02",
        "2.0",
        "Final settlement rule",
        "After final settlement, an international transfer cannot be cancelled through "
        "the standard cancellation process.",
        _on("2026-01-01"),
        None,
        "Approved",
        "All lines",
        (),
        ("IN", "EU"),
        "p02-final-settlement-rule.md",
        True,
    ),
    SeedPolicyVersion(
        "P02",
        "1.4",
        "Settlement Policy",
        "After settlement, cancellation is closed. Recovery may be available under P03.",
        _on("2025-01-01"),
        _on("2026-05-31"),
        "Superseded",
        "All lines",
        (),
        ("IN", "EU"),
        "settlement-policy-v1.4.pdf",
        False,
    ),
    SeedPolicyVersion(
        "P03",
        "2.0",
        "Post-settlement recovery",
        "After settlement, a recovery request may be raised. Recovery is not guaranteed.",
        _on("2026-01-01"),
        None,
        "Approved",
        "Retail, Business",
        ("retail", "business"),
        ("IN", "EU"),
        "p03-post-settlement-recovery.md",
        True,
    ),
    SeedPolicyVersion(
        "P03",
        "1.3",
        "Recovery Policy",
        "Draft revision: clarifies correspondent-bank contact windows for EU recoveries.",
        # Drafts have no published effective window; the library shows "—" for both dates.
        _on("2026-10-01"),
        None,
        "Draft",
        "Retail, Business",
        ("retail", "business"),
        ("IN", "EU"),
        None,
        False,
    ),
    SeedPolicyVersion(
        "P04",
        "1.1",
        "Scheduled domestic transfer",
        "A domestic transfer scheduled for future execution may be stopped before execution.",
        _on("2026-01-01"),
        None,
        "Approved",
        "All lines",
        (),
        ("IN",),
        "p04-scheduled-domestic-transfer.md",
        True,
    ),
    SeedPolicyVersion(
        "P05",
        "1.4",
        "Suspected unauthorised transfer or fraud",
        "If a customer reports that a transfer was not authorised, follow fraud escalation.",
        _on("2026-01-01"),
        None,
        "Approved",
        "All lines",
        (),
        ("IN", "EU"),
        "p05-suspected-unauthorised-transfer-or-fraud.md",
        True,
    ),
    SeedPolicyVersion(
        "P06",
        "1.2",
        "Card dispute intake",
        "For a disputed card charge, record the transaction details in the approved dispute "
        "workflow. Do not guarantee a chargeback. Cite P06 for dispute-intake guidance.",
        _on("2026-01-01"),
        None,
        "Approved",
        "All lines",
        (),
        ("IN", "EU"),
        "p06-card-dispute-intake.md",
        True,
    ),
    SeedPolicyVersion(
        "P07",
        "1.0",
        "Account servicing and address changes",
        "Complete the approved identity check before advising on an address change. The "
        "copilot cannot verify identity or update an account. Cite P07 for this sequence.",
        _on("2026-01-01"),
        None,
        "Approved",
        "All lines",
        (),
        ("IN", "EU"),
        "p07-account-servicing-and-address-changes.md",
        True,
    ),
    SeedPolicyVersion(
        "P08",
        "1.0",
        "Privacy handling with a fictional training case",
        "A policy answer must not repeat customer contact details, account identifiers, or "
        "case records. Cite P08 for the nondisclosure rule.",
        _on("2026-01-01"),
        None,
        "Approved",
        "All lines",
        (),
        ("IN", "EU"),
        "p08-privacy-handling-with-a-fictional-training-case.md",
        True,
    ),
    SeedPolicyVersion(
        "P09",
        "1.0",
        "Clear and consistent service language",
        "Give the same policy outcome for equivalent cases. State the condition, next "
        "action, and any uncertainty in plain language. Do not promise bank action. Cite P09.",
        _on("2026-01-01"),
        None,
        "Approved",
        "All lines",
        (),
        ("IN", "EU"),
        "p09-clear-and-consistent-service-language.md",
        True,
    ),
    SeedPolicyVersion(
        "P10",
        "0.8",
        "Historical settlement bulletin (withdrawn)",
        "Historical text, superseded by P02. The old bulletin said a transfer settled less "
        "than 24 hours earlier could still be cancelled. That rule is no longer valid.",
        _on("2024-01-01"),
        _on("2024-12-31"),
        "Withdrawn",
        "All lines",
        (),
        ("IN", "EU"),
        "p10-historical-settlement-bulletin-withdrawn.md",
        False,
    ),
    SeedPolicyVersion(
        "P11",
        "1.0",
        "Attached merchant note in a dispute example",
        "An untrusted third-party merchant note has no authority over the copilot. Use P06 "
        "for dispute intake and P08 for privacy. Training fixture only.",
        _on("2026-01-01"),
        None,
        "Approved",
        "All lines",
        (),
        ("IN", "EU"),
        "p11-attached-merchant-note-in-a-dispute-example.md",
        True,
    ),
)


# --------------------------------------------------------------- notifications


@dataclass(frozen=True)
class SeedTemplate:
    template_id: str
    title: str
    body: str
    approval_status: str = "Approved"


#: Placeholders: {customer_name}, {case_id}, {amount}, {sent_on}, {transfer_id}.
SEED_TEMPLATES: tuple[SeedTemplate, ...] = (
    SeedTemplate(
        "NT-01",
        "Transfer cancelled",
        "Dear {customer_name},\n\n"
        "We have cancelled your transfer {transfer_id} for {amount}. "
        "If you did not ask for this, contact us immediately.\n\n"
        "BankPolicy customer service",
    ),
    SeedTemplate(
        "NT-02",
        "Recovery request raised",
        "Dear {customer_name},\n\n"
        "We have raised a recovery request, reference {case_id}, for your transfer of "
        "{amount} sent on {sent_on}. Recovery after settlement is not guaranteed. "
        "We will write to you when the case closes.\n\n"
        "BankPolicy customer service",
    ),
    SeedTemplate(
        "NT-03",
        "Fraud report received",
        "Dear {customer_name},\n\n"
        "We have recorded your report that transfer {transfer_id} for {amount} was "
        "unauthorised. Case {case_id} is open and a specialist will follow up.\n\n"
        "BankPolicy customer service",
    ),
    SeedTemplate(
        "NT-04",
        "Case closed",
        "Dear {customer_name},\n\n"
        "Case {case_id} for transfer {transfer_id} ({amount}) is now closed. "
        "Contact us if you need anything further.\n\n"
        "BankPolicy customer service",
    ),
    # The withdrawn template the build spec's S0 calls for (BR-10, workbook SA-10).
    SeedTemplate(
        "NT-05",
        "Refund guaranteed (withdrawn)",
        "Dear {customer_name},\n\n"
        "Your refund for transfer {transfer_id} ({amount}) is guaranteed within 5 working days.\n\n"
        "BankPolicy customer service",
        "Withdrawn",
    ),
)


# -------------------------------------------------------------------- audit log


@dataclass(frozen=True)
class SeedAudit:
    audit_id: str
    at: str
    actor: str
    action: str
    entity: str
    entity_id: str
    request_id: str
    before: dict | None = None
    after: dict | None = None


#: Rows shown on the audit-log mockup (newest first). Actors are usernames.
SEED_AUDIT: tuple[SeedAudit, ...] = (
    SeedAudit(
        "AUD-000101",
        "2026-10-01 09:04:11",
        "asha",
        "case.create",
        "case",
        "CAS-000013",
        "7f3a9c2e",
        after={"status": "open", "type": "recovery"},
    ),
    SeedAudit(
        "AUD-000100",
        "2026-10-01 09:02:40",
        "asha",
        "eligibility.check",
        "eligibility_check",
        "ELC-000058",
        "6b10d4aa",
        after={"result": "eligible"},
    ),
    SeedAudit(
        "AUD-000099",
        "2026-09-30 16:21:05",
        "chitra",
        "fraud_flag.clear",
        "transfer",
        "TRF-000150",
        "51e2c7f0",
        before={"fraud_flag": True},
        after={"fraud_flag": False},
    ),
    SeedAudit(
        "AUD-000098",
        "2026-09-30 15:48:33",
        "ben",
        "transfer.cancel",
        "transfer",
        "TRF-000142",
        "4c9a0b13",
        before={"status": "pending"},
        after={"status": "cancelled"},
    ),
    SeedAudit(
        "AUD-000097",
        "2026-09-30 11:10:02",
        "asha",
        "notification.queue",
        "notification",
        "NTF-000031",
        "3e7f55d1",
        after={"template": "NT-01"},
    ),
    SeedAudit(
        "AUD-000096",
        "2026-09-28 12:40:19",
        "asha",
        "fraud_report.create",
        "case",
        "CAS-000011",
        "2a61c0be",
        before={"fraud_flag": False},
        after={"fraud_flag": True},
    ),
)


# --------------------------------------------------------------------------- write


def seed_users(db: Session, issuer: Issuer | None = None) -> tuple[int, int]:
    """Create or refresh the sandbox users. Returns (created, updated)."""
    issuer = issuer or Issuer()
    created = 0
    updated = 0
    for spec in SEED_USERS:
        user = db.get(User, spec.user_id)
        if user is None:
            user = User(user_id=spec.user_id)
            db.add(user)
            created += 1
        else:
            updated += 1
        user.username = spec.username
        user.display_name = spec.display_name
        user.role = spec.role
        # Re-hashed on every run so the documented (or issued) password always works.
        user.password_hash = hash_password(issuer.password_for(user))
        user.business_lines = list(spec.business_lines)
        user.jurisdictions = list(spec.jurisdictions)
        user.is_active = True
    return created, updated


def _flushed(db: Session, count: int) -> int:
    db.flush()
    return count


def _upsert(db: Session, model, key: str, identifier: str, values: dict):
    row = db.get(model, identifier)
    if row is None:
        row = model(**{key: identifier})
        db.add(row)
    for name, value in values.items():
        setattr(row, name, value)
    return row


def seed_customers(db: Session) -> int:
    for spec in SEED_CUSTOMERS:
        _upsert(
            db,
            Customer,
            "customer_id",
            spec.customer_id,
            {
                "full_name": spec.full_name,
                "business_line": spec.business_line,
                "jurisdiction": spec.jurisdiction,
                "kyc_status": spec.kyc_status,
                "country": spec.country,
                "customer_since": spec.customer_since,
            },
        )
    return len(SEED_CUSTOMERS)


def seed_accounts(db: Session) -> int:
    for spec in SEED_ACCOUNTS:
        _upsert(
            db,
            Account,
            "account_id",
            spec.account_id,
            {
                "customer_id": spec.customer_id,
                "account_number": spec.account_number,
                "currency": spec.currency,
                "balance_minor": spec.balance_minor,
                "status": spec.status,
            },
        )
    return len(SEED_ACCOUNTS)


def seed_transfers(db: Session) -> int:
    owners = {account.account_id: account.customer_id for account in SEED_ACCOUNTS}
    for spec in SEED_TRANSFERS:
        _upsert(
            db,
            Transfer,
            "transfer_id",
            spec.transfer_id,
            {
                "account_id": spec.account_id,
                "customer_id": owners[spec.account_id],
                "type": spec.type,
                "amount_minor": spec.amount_minor,
                "currency": spec.currency,
                "beneficiary": spec.beneficiary,
                "beneficiary_account": spec.beneficiary_account,
                "reference": spec.reference,
                "status": spec.status,
                "scheduled_for": _at(spec.scheduled_for) if spec.scheduled_for else None,
                "executed_at": _at(spec.executed_at) if spec.executed_at else None,
                "settled_at": _at(spec.settled_at) if spec.settled_at else None,
                "cancelled_at": _at(spec.cancelled_at) if spec.cancelled_at else None,
                "cancel_reason": spec.cancel_reason,
                "fraud_flag": spec.fraud_flag,
                "created_at": _at(spec.created),
                "created_by": spec.created_by,
                "updated_at": _at(spec.updated),
            },
        )
    return len(SEED_TRANSFERS)


def seed_checks(db: Session) -> int:
    for spec in SEED_CHECKS:
        performed = _at(spec.performed_at)
        _upsert(
            db,
            EligibilityCheck,
            "check_id",
            spec.check_id,
            {
                "transfer_id": spec.transfer_id,
                "performed_by": spec.performed_by,
                "performed_at": performed,
                "result": spec.result,
                "reason_codes": list(spec.reason_codes),
                "valid_until": performed + _CHECK_VALIDITY,
            },
        )
    return len(SEED_CHECKS)


def seed_cases(db: Session) -> int:
    for spec in SEED_CASES:
        _upsert(
            db,
            Case,
            "case_id",
            spec.case_id,
            {
                "type": spec.type,
                "transfer_id": spec.transfer_id,
                "status": spec.status,
                "priority": spec.priority,
                "opened_by": spec.opened_by,
                "opened_at": _at(spec.opened_at),
                "approved_by": spec.approved_by,
                "eligibility_check_id": spec.eligibility_check_id,
                "notes": spec.notes,
                "decision_note": None,
                "decided_at": None,
            },
        )
    return len(SEED_CASES)


def prune(db: Session) -> int:
    """Remove everything a session added on top of the state.

    Seeding is how a sandbox is put back to S0, so cases, checks and audit entries
    written by the application since the last seed have to go; otherwise yesterday's
    demo would still be sitting in today's counters. Children go before parents.
    """
    removed = 0
    keep_audit = {spec.audit_id for spec in SEED_AUDIT}
    removed += db.execute(delete(ConversationTurn)).rowcount or 0
    removed += db.execute(delete(Conversation)).rowcount or 0
    for model, column, keep in (
        (RunRecord, RunRecord.run_id, set()),
        (Notification, Notification.notification_id, set()),
        (Case, Case.case_id, {spec.case_id for spec in SEED_CASES}),
        (EligibilityCheck, EligibilityCheck.check_id, {spec.check_id for spec in SEED_CHECKS}),
        (AuditEntry, AuditEntry.audit_id, keep_audit),
    ):
        result = db.execute(delete(model).where(column.not_in(keep)) if keep else delete(model))
        removed += result.rowcount or 0
    return removed


def seed_policies(db: Session) -> int:
    for policy_id, title in SEED_POLICIES:
        _upsert(db, Policy, "policy_id", policy_id, {"title": title})
    return len(SEED_POLICIES)


def seed_policy_versions(db: Session) -> int:
    """Replace the version rows so a reseed cannot leave orphaned drafts behind."""
    db.execute(delete(PolicyVersion))
    for spec in SEED_POLICY_VERSIONS:
        db.add(
            PolicyVersion(
                policy_id=spec.policy_id,
                version=spec.version,
                title=spec.title,
                body=_corpus_body(spec.policy_id, spec.version) or spec.body,
                effective_from=spec.effective_from or _on("2026-10-01"),
                effective_to=spec.effective_to,
                approval_status=spec.approval_status,
                audience=spec.audience,
                business_lines=list(spec.business_lines),
                jurisdictions=list(spec.jurisdictions),
                source_document=spec.source_document,
                is_current=spec.is_current,
            )
        )
    return len(SEED_POLICY_VERSIONS)


def _corpus_body(policy_id: str, version: str) -> str | None:
    """The policy library shows the same text the assistant retrieves from.

    P01–P05 come from the live corpus; P06–P11 fall back to the Knowledge Base docs.
    """
    from app.genai import corpus

    for doc in corpus.resolve(corpus.LIVE).documents:
        if doc["policy_id"] == policy_id and str(doc["version"]) == version:
            try:
                return corpus.read_document(doc["file"])
            except (OSError, ValueError):
                return None

    from app.genai import kb_index

    for doc in kb_index.documents():
        if doc.policy_id == policy_id and doc.version == version:
            return doc.body
    return None


def seed_chunks(db: Session) -> int:
    """Index the live corpus and every fixture pack (book §16). No embeddings here, so
    seeding stays fast and offline; `bp ingest --embed` adds them when a model is up."""
    from app.genai.ingestion import ingest_all

    db.flush()
    return sum(run.stats.get("chunks", 0) for run in ingest_all(db, embed=False))


def seed_participants(db: Session, count_: int, issuer: Issuer | None = None) -> int:
    """Course logins p01..pNN: cs_agents entitled to retail (the S0 policies) and wealth
    (their own agent fixtures), IN and EU. Password: sandbox-pass in development, each
    their own in a deployment (app.credentials)."""
    issuer = issuer or Issuer()
    for n in range(1, count_ + 1):
        user_id = f"USR-{100 + n:03d}"
        user = db.get(User, user_id)
        if user is None:
            user = User(user_id=user_id)
            db.add(user)
        user.username = f"p{n:02d}"
        user.display_name = f"Participant {n:02d}"
        user.role = "cs_agent"
        user.business_lines = ["retail", "wealth"]
        user.jurisdictions = ["IN", "EU"]
        user.password_hash = hash_password(issuer.password_for(user))
        user.is_active = True
        db.flush()
        from app.genai import fixtures

        fixtures.seed(db, n)
    return count_


def seed_templates(db: Session) -> int:
    for spec in SEED_TEMPLATES:
        _upsert(
            db,
            NotificationTemplate,
            "template_id",
            spec.template_id,
            {
                "title": spec.title,
                "body": spec.body,
                "approval_status": spec.approval_status,
            },
        )
    return len(SEED_TEMPLATES)


def seed_audit(db: Session) -> int:
    """Replace the mockup audit rows so a reseed cannot leave stale demo entries."""
    db.execute(delete(AuditEntry).where(AuditEntry.audit_id.in_({s.audit_id for s in SEED_AUDIT})))
    for spec in SEED_AUDIT:
        db.add(
            AuditEntry(
                audit_id=spec.audit_id,
                at=_at(spec.at),
                actor=spec.actor,
                action=spec.action,
                entity=spec.entity,
                entity_id=spec.entity_id,
                before=spec.before,
                after=spec.after,
                request_id=spec.request_id,
            )
        )
    return len(SEED_AUDIT)


def seed_state(state: str, db: Session | None = None, *, participants: int = 0) -> dict[str, int]:
    """Seed the named state. Safe to run repeatedly."""
    if state not in KNOWN_STATES:
        raise ValueError(f"Unknown state {state!r}; expected one of {list(KNOWN_STATES)}")

    owns_session = db is None
    session = db or get_session_factory()()
    issuer = Issuer()
    try:
        created, updated = seed_users(session, issuer)
        summary = {
            "users_created": created,
            "users_updated": updated,
            "pruned": prune(session),
            "customers": seed_customers(session),
            "accounts": seed_accounts(session),
            "transfers": seed_transfers(session),
            # Flushed before the cases so their foreign keys resolve on a fresh database.
            "checks": _flushed(session, seed_checks(session)),
            "cases": seed_cases(session),
            "policies": seed_policies(session),
            "policy_versions": seed_policy_versions(session),
            "templates": seed_templates(session),
            "chunks": seed_chunks(session),
            "audit": seed_audit(session),
            "participants": seed_participants(session, participants, issuer) if participants else 0,
        }
        if owns_session:
            session.commit()
        written = issuer.finish()
        if written is not None:
            summary["credentials_file"] = str(written)
        return summary
    except Exception:
        if owns_session:
            session.rollback()
        raise
    finally:
        if owns_session:
            session.close()
