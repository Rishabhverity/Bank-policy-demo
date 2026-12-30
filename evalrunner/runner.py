"""Runs one job and reports back to the app through the job's callback."""

from __future__ import annotations

import logging
import platform
import traceback
from typing import Any

import httpx

from evalrunner.tools import TOOLS

logger = logging.getLogger("evalrunner")


def versions() -> dict[str, str]:
    """The exact framework versions used, recorded with every result."""
    from importlib import metadata

    found = {"python": platform.python_version()}
    for package in ("ragas", "deepeval", "httpx"):
        try:
            found[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            pass
    found.update(_node_tools())
    return found


def _node_tools() -> dict[str, str]:
    """promptfoo and Node.js versions, when installed (they are npm, not pip)."""
    import shutil
    import subprocess

    out = {}
    for name, cmd in (("node", ["node", "--version"]), ("promptfoo", ["promptfoo", "--version"])):
        if shutil.which(cmd[0]):
            try:
                out[name] = subprocess.run(cmd, capture_output=True, text=True, timeout=30).stdout.strip().lstrip("v")
            except (OSError, subprocess.SubprocessError):
                pass
    return out


def run_job(job: dict[str, Any], client: httpx.Client | None = None) -> None:
    own = client is None
    client = client or httpx.Client(timeout=200.0)
    callback = job["callback"]
    headers = {"Authorization": f"Bearer {callback['token']}"}

    def report(**body: Any) -> None:
        try:
            client.post(callback["url"], json=body, headers=headers, timeout=30.0)
        except httpx.HTTPError:
            logger.exception("could not report to the app for job %s", job.get("job_id"))

    try:
        tool = TOOLS[job["tool"]]
        total = len(job["dataset"]["rows"])
        report(status="running", progress={"done": 0, "total": total})
        result = tool(job, client, lambda done, total, **extra: report(status="running", progress={"done": done, "total": total, **extra}))
        report(status="complete", result=result, versions=versions())
    except Exception as exc:  # reported to the app, which shows it on the job page
        logger.exception("job %s failed", job.get("job_id"))
        report(status="failed", error=f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}")
    finally:
        if own:
            client.close()
