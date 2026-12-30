"""Browser suite (build spec 12.3): Playwright for Python against a live server.

The server is started here on a free port, in conventional mode, against the test
database (tests/conftest.py), at the exam browser size of 1280 by 800. Tests skip
when Playwright or its Chromium build is not installed (pip install -r
requirements-dev.txt && playwright install chromium).
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from app.seed import SANDBOX_PASSWORD, seed_state

sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
VIEWPORT = {"width": 1280, "height": 800}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="session")
def base_url():
    seed_state("S0")
    port = _free_port()
    env = {**os.environ, "BP_MODE": "conventional", "BP_DEFECTS": ""}
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            if httpx.get(f"{url}/healthz", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.2)
    else:
        server.kill()
        pytest.fail("the app did not start for the browser suite")
    yield url
    server.terminate()
    server.wait(timeout=10)


@pytest.fixture(scope="session")
def browser():
    with sync_api.sync_playwright() as pw:
        try:
            instance = pw.chromium.launch()
        except Exception as exc:  # browser build not installed
            pytest.skip(f"Chromium for Playwright is not installed: {exc}")
        yield instance
        instance.close()


@pytest.fixture
def fresh_state():
    """Tests that change data start from, and leave behind, a clean S0."""
    seed_state("S0")
    yield
    seed_state("S0")


@pytest.fixture
def sign_in(browser, base_url):
    contexts = []

    def _sign_in(username: str):
        context = browser.new_context(viewport=VIEWPORT, base_url=base_url)
        contexts.append(context)
        page = context.new_page()
        page.goto("/login")
        page.get_by_test_id("login-username").fill(username)
        page.get_by_test_id("login-password").fill(SANDBOX_PASSWORD)
        page.get_by_test_id("login-submit").click()
        page.wait_for_url("**/dashboard")
        return page

    yield _sign_in
    for context in contexts:
        context.close()
