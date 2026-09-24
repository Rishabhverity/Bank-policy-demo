"""Manual smoke test: sign in over HTTP with a real cookie jar.

Usage: python tools/smoke_login.py [base_url]
"""

from __future__ import annotations

import re
import sys

import httpx

CSRF = re.compile(r'name="csrf_token" value="([^"]+)"')


def check(label: str, condition: bool, detail: str = "") -> bool:
    print(f"{'PASS' if condition else 'FAIL'}  {label}{(' — ' + detail) if detail else ''}")
    return condition


def main(base: str) -> int:
    ok = True
    with httpx.Client(base_url=base, follow_redirects=False, timeout=10.0) as client:
        root = client.get("/")
        ok &= check("/ redirects to /login when signed out", root.headers.get("location") == "/login")

        guarded = client.get("/dashboard")
        ok &= check(
            "/dashboard redirects to /login when signed out",
            guarded.headers.get("location") == "/login",
            f"status {guarded.status_code}",
        )

        page = client.get("/login")
        ok &= check("GET /login renders", page.status_code == 200)
        for testid in ("login-username", "login-password", "login-submit"):
            ok &= check(f"login page has {testid}", f'data-testid="{testid}"' in page.text)
        token = CSRF.search(page.text).group(1)

        bad = client.post(
            "/login",
            data={"username": "asha", "password": "nope", "csrf_token": token},
        )
        ok &= check("bad password shows login-error", 'data-testid="login-error"' in bad.text)

        token = CSRF.search(client.get("/login").text).group(1)
        good = client.post(
            "/login",
            data={"username": "asha", "password": "sandbox-pass", "csrf_token": token},
        )
        ok &= check(
            "good password redirects to /dashboard",
            good.status_code == 303 and good.headers.get("location") == "/dashboard",
            f"status {good.status_code}",
        )
        ok &= check("session cookie issued", "bp_session" in client.cookies)

        dash = client.get("/dashboard")
        ok &= check("dashboard renders with shell", dash.status_code == 200)
        ok &= check("nav present", 'data-testid="nav-transfers"' in dash.text)
        ok &= check("entitlement line", "cs_agent · Retail · IN, EU" in dash.text)
        ok &= check("audit hidden for cs_agent", 'data-testid="nav-audit"' not in dash.text)
        ok &= check("/ now redirects to dashboard", client.get("/").headers.get("location") == "/dashboard")

        token = CSRF.search(dash.text).group(1)
        out = client.post("/logout", data={"csrf_token": token})
        ok &= check("sign out redirects to /login", out.headers.get("location") == "/login")
        ok &= check(
            "dashboard blocked after sign out",
            client.get("/dashboard").headers.get("location") == "/login",
        )

    with httpx.Client(base_url=base, follow_redirects=False, timeout=10.0) as lead:
        token = CSRF.search(lead.get("/login").text).group(1)
        lead.post(
            "/login",
            data={"username": "chitra", "password": "sandbox-pass", "csrf_token": token},
        )
        dash = lead.get("/dashboard")
        ok &= check("audit visible for team_lead", 'data-testid="nav-audit"' in dash.text)
        ok &= check("team lead entitlement", "team_lead · All lines · IN, EU" in dash.text)

    with httpx.Client(base_url=base, follow_redirects=False, timeout=10.0) as anon:
        for path in ("/healthz", "/readyz", "/version"):
            ok &= check(f"{path} still works", anon.get(path).status_code == 200)

    print("\nALL CHECKS PASSED" if ok else "\nSOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8081"))
