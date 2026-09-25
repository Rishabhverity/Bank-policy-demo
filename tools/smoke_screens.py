"""Manual smoke test for screens 02 to 06 over HTTP.

Usage: python tools/smoke_screens.py [base_url]
"""

from __future__ import annotations

import re
import sys

import httpx

CSRF = re.compile(r'name="csrf_token" value="([^"]+)"')


def check(label: str, condition: bool, detail: str = "") -> bool:
    print(f"{'PASS' if condition else 'FAIL'}  {label}{(' — ' + detail) if detail else ''}")
    return condition


def sign_in(client: httpx.Client, username: str) -> None:
    token = CSRF.search(client.get("/login").text).group(1)
    client.post(
        "/login",
        data={"username": username, "password": "sandbox-pass", "csrf_token": token},
    )


def main(base: str) -> int:
    ok = True
    with httpx.Client(base_url=base, follow_redirects=False, timeout=10.0) as client:
        sign_in(client, "asha")

        dash = client.get("/dashboard")
        ok &= check("02 dashboard renders", dash.status_code == 200)
        ok &= check("02 greeting", "Good morning, Asha" in dash.text)
        ok &= check("02 open case counter is 5", 'data-testid="counter-my-open-cases">5<' in dash.text)
        ok &= check("02 awaiting approval is 1", 'data-testid="counter-awaiting-approval">1<' in dash.text)
        ok &= check("02 fraud counter is 2", 'data-testid="counter-fraud-open">2<' in dash.text)
        ok &= check("02 case queue", "CAS-000013" in dash.text and "TRF-000101" in dash.text)

        search = client.get("/customers", params={"q": "le h"})
        ok &= check("03 search renders", search.status_code == 200)
        ok &= check("03 finds Lena Hoffmann", "Lena Hoffmann" in search.text)
        ok &= check("03 five results", "5 results · at most 50 per page" in search.text)
        ok &= check(
            "03 entitlement notice",
            "Results are limited to your entitlement: Retail business line, India and EU."
            in search.text,
        )
        ok &= check("03 kyc badges", 'class="badge badge--expired"' in search.text)

        profile = client.get("/customers/CUS-0017")
        ok &= check("04 profile renders", profile.status_code == 200)
        ok &= check("04 customer since", "customer since 14 Mar 2021" in profile.text)
        ok &= check("04 accounts", "XB42 1000 0000 0031 77" in profile.text)
        ok &= check("04 balances", "€18,420.55" in profile.text and "£2,106.00" in profile.text)
        ok &= check("04 recent transfers", "Atelier Moreau SARL · FR" in profile.text)

        transfers = client.get("/transfers")
        ok &= check("05 list renders", transfers.status_code == 200)
        ok &= check("05 canonical row", "TRF-000101" in transfers.text)
        ok &= check("05 inr amount", "₹48,000.00" in transfers.text)
        ok &= check("05 fraud badge", 'data-testid="fraud-flag-badge"' in transfers.text)
        filtered = client.get("/transfers", params={"status": "Pending"})
        ok &= check("05 status filter", "TRF-000118" in filtered.text)

        detail = client.get("/transfers/TRF-000101")
        ok &= check("06 detail renders", detail.status_code == 200)
        ok &= check(
            "06 settled badge",
            'data-testid="transfer-status-badge">Settled</span>' in detail.text,
        )
        ok &= check(
            "06 cancellation message",
            'data-testid="cancellation-unavailable-message"' in detail.text
            and "Standard cancellation is not available after settlement." in detail.text,
        )
        ok &= check("06 policy link", 'href="/policies/P02">P02 Settlement Policy</a>' in detail.text)
        ok &= check("06 amount", "€5,000.00" in detail.text)
        ok &= check("06 actions", 'data-testid="action-check-recovery-eligibility"' in detail.text)
        ok &= check("06 no cancel on settled", 'data-testid="action-cancel"' not in detail.text)
        ok &= check("06 timeline", "30 Sep 2026 14:12" in detail.text)

        pending = client.get("/transfers/TRF-000118")
        ok &= check("06 pending offers cancel", 'data-testid="action-cancel"' in pending.text)

        notify = client.get("/notifications", params={"customer_id": "CUS-0017", "transfer_id": "TRF-000101"})
        ok &= check("11 compose renders", notify.status_code == 200)
        ok &= check("11 templates", 'data-testid="template-NT-02"' in notify.text)
        ok &= check("11 no free text", "There is no free-text body." in notify.text)
        ok &= check("11 recovery case", "CAS-000013 · Recovery · TRF-000101" in notify.text)

        policies = client.get("/policies")
        ok &= check("12 policy library", policies.status_code == 200 and "Policy library" in policies.text)
        ok &= check("12 agents hide drafts", "Draft" not in policies.text)
        ok &= check("12 default detail is P02", "P02 Settlement Policy · version 2.0" in policies.text)

        ok &= check(
            "entitlement: business customer hidden from asha",
            client.get("/customers/CUS-0005").status_code == 404,
        )
        ok &= check(
            "entitlement: business transfer hidden from asha",
            client.get("/transfers/TRF-000063").status_code == 404,
        )

    with httpx.Client(base_url=base, follow_redirects=False, timeout=10.0) as lead:
        sign_in(lead, "chitra")
        audit = lead.get("/audit")
        ok &= check("13 audit for team lead", audit.status_code == 200 and "Audit log" in audit.text)
        ok &= check("13 seeded case.create", "case.create" in audit.text and "CAS-000013" in audit.text)
        pol = lead.get("/policies", params={"show_all": "1"})
        ok &= check("12 team lead sees drafts", "Draft" in pol.text and "Superseded" in pol.text)

    with httpx.Client(base_url=base, follow_redirects=False, timeout=10.0) as ben:
        sign_in(ben, "ben")
        ok &= check(
            "entitlement: ben sees his business customer",
            "Hanseatic Freight GmbH" in ben.get("/customers", params={"q": "Hanseatic"}).text,
        )
        ok &= check(
            "entitlement: ben cannot see a retail customer",
            ben.get("/customers/CUS-0017").status_code == 404,
        )
        ok &= check(
            "audit redirect for cs_agent",
            ben.get("/audit").headers.get("location") == "/dashboard",
        )

    with httpx.Client(base_url=base, follow_redirects=False, timeout=10.0) as anon:
        for path in ("/dashboard", "/customers", "/transfers", "/transfers/TRF-000101", "/notifications", "/policies"):
            ok &= check(
                f"{path} redirects when signed out",
                anon.get(path).headers.get("location") == "/login",
            )
        for path in ("/healthz", "/readyz", "/version"):
            ok &= check(f"{path} still works", anon.get(path).status_code == 200)

    print("\nALL CHECKS PASSED" if ok else "\nSOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8081"))
