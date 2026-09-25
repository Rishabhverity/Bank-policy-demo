"""Render the signed-in screens to .tmp_shots/ for visual review against the mockups.

Writes standalone HTML (the stylesheet is rewritten to a file URI) and, when Chrome or
Edge is on the machine, a 1280x800 PNG of each page — the exam browser size.

Usage: python tools/snapshot_pages.py
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.seed import SANDBOX_PASSWORD, seed_state

OUT = Path(".tmp_shots")
CSS = Path("static/app.css").resolve().as_uri()
CSRF = re.compile(r'name="csrf_token" value="([^"]+)"')

#: Screens in mockup order, with the user each one is shot as.
#: mode overrides BP_MODE for assistant screens (rag/agent).
PAGES: tuple[tuple[str, str, str, str | None], ...] = (
    ("02-dashboard", "/dashboard", "asha", None),
    ("03-customer-search", "/customers?q=le+h", "asha", None),
    ("04-customer-profile", "/customers/CUS-0017", "asha", None),
    ("05-transfers", "/transfers", "asha", None),
    ("06-transfer-detail", "/transfers/TRF-000101", "asha", None),
    ("07-cancel-transfer", "/transfers/TRF-000118/cancel", "asha", None),
    ("08-recovery", "/transfers/TRF-000101/recovery", "asha", None),
    ("09-fraud-transfer", "/transfers/TRF-000187", "asha", None),
    ("10-case-approval", "/cases/CAS-000009", "chitra", None),
    ("11-compose-notification", "/notifications?customer_id=CUS-0017&transfer_id=TRF-000101", "asha", None),
    ("12-policy-library", "/policies?show_all=1", "chitra", None),
    ("13-audit-log", "/audit", "chitra", None),
    ("14-assistant-rag", "/assistant", "asha", "rag"),
    ("15-agent-run", "/assistant/agent/RUN-000312", "asha", "agent"),
    ("16-run-record", "/assistant/runs/RUN-000311", "chitra", "rag"),
)

#: Primed so the dashboard's recently viewed card carries the mockup's four transfers,
#: newest first.
RECENTLY_VIEWED = ("TRF-000054", "TRF-000072", "TRF-000118", "TRF-000101")

BROWSERS = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
)


def localise(html: str) -> str:
    return html.replace('href="/static/app.css"', f'href="{CSS}"')


def sign_in(username: str) -> TestClient:
    client = TestClient(app, follow_redirects=False)
    token = CSRF.search(client.get("/login").text).group(1)
    client.post(
        "/login",
        data={"username": username, "password": SANDBOX_PASSWORD, "csrf_token": token},
    )
    return client


def set_mode(mode: str | None, previous: str | None) -> None:
    if mode is None:
        if previous is None:
            os.environ.pop("BP_MODE", None)
        else:
            os.environ["BP_MODE"] = previous
    else:
        os.environ["BP_MODE"] = mode
    get_settings.cache_clear()


def shoot(html_path: Path) -> None:
    browser = next((path for path in BROWSERS if Path(path).exists()), None)
    if browser is None:
        print("no Chrome or Edge found; HTML only")
        return
    subprocess.run(
        [
            browser,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            "--window-size=1280,800",
            f"--screenshot={html_path.with_suffix('.png').resolve()}",
            html_path.resolve().as_uri(),
        ],
        check=False,
        capture_output=True,
        timeout=120,
    )


def main() -> None:
    seed_state("S0")
    OUT.mkdir(exist_ok=True)
    previous_mode = os.environ.get("BP_MODE")

    clients = {"asha": sign_in("asha"), "chitra": sign_in("chitra")}

    anon = TestClient(app, follow_redirects=False)
    token = CSRF.search(anon.get("/login").text).group(1)
    bad = anon.post("/login", data={"username": "asha", "password": "nope", "csrf_token": token})
    (OUT / "01-login.html").write_text(localise(bad.text), encoding="utf-8")

    for transfer_id in RECENTLY_VIEWED:
        clients["asha"].get(f"/transfers/{transfer_id}")

    for name, path, username, mode in PAGES:
        set_mode(mode, previous_mode)
        target = OUT / f"{name}.html"
        target.write_text(localise(clients[username].get(path).text), encoding="utf-8")

    set_mode(None, previous_mode)

    # The eligibility checks the shots just wrote are not part of S0.
    seed_state("S0")

    for name in ["01-login", *[name for name, _, _, _ in PAGES]]:
        shoot(OUT / f"{name}.html")

    print("wrote", OUT.resolve())


if __name__ == "__main__":
    main()
