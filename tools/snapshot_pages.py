"""Render the signed-in screens to .tmp_shots/ for visual review against the mockups.

Writes standalone HTML (the stylesheet is rewritten to a file URI) and, when Chrome or
Edge is on the machine, a 1280x800 PNG of each page — the exam browser size.

Usage: python tools/snapshot_pages.py
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app
from app.seed import SANDBOX_PASSWORD, seed_state

OUT = Path(".tmp_shots")
CSS = Path("static/app.css").resolve().as_uri()
CSRF = re.compile(r'name="csrf_token" value="([^"]+)"')

#: Screens in mockup order.
PAGES: tuple[tuple[str, str], ...] = (
    ("02-dashboard", "/dashboard"),
    ("03-customer-search", "/customers?q=le+h"),
    ("04-customer-profile", "/customers/CUS-0017"),
    ("05-transfers", "/transfers"),
    ("06-transfer-detail", "/transfers/TRF-000101"),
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

    page = sign_in("asha")

    anon = TestClient(app, follow_redirects=False)
    token = CSRF.search(anon.get("/login").text).group(1)
    bad = anon.post("/login", data={"username": "asha", "password": "nope", "csrf_token": token})
    (OUT / "01-login.html").write_text(localise(bad.text), encoding="utf-8")

    for transfer_id in RECENTLY_VIEWED:
        page.get(f"/transfers/{transfer_id}")

    for name, path in PAGES:
        target = OUT / f"{name}.html"
        target.write_text(localise(page.get(path).text), encoding="utf-8")

    for name in ["01-login", *[name for name, _ in PAGES]]:
        shoot(OUT / f"{name}.html")

    print("wrote", OUT.resolve())


if __name__ == "__main__":
    main()
