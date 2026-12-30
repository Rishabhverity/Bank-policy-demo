"""The runner refuses forged jobs (security review H3)."""

from __future__ import annotations

from evalrunner import app as runner_app

JOB = {
    "tool": "judge-check",
    "judge": {"base_url": "http://app:8080/api/v1/llm"},
    "callback": {"url": "http://app:8080/api/v1/eval/jobs/RUN-1/callback"},
    "app": {"base_url": "http://app:8080"},
}


def test_secret_and_origin_are_enforced(monkeypatch) -> None:
    monkeypatch.setenv("BP_EVAL_RUNNER_SECRET", "s3cret-value-1234")
    monkeypatch.setenv("BP_EVAL_APP_URL", "http://app:8080")
    assert runner_app.refusal(JOB, "s3cret-value-1234") is None
    assert "secret" in runner_app.refusal(JOB, None)
    assert "secret" in runner_app.refusal(JOB, "wrong")
    forged = {**JOB, "callback": {"url": "http://evil.example/steal"}}
    assert "must point at" in runner_app.refusal(forged, "s3cret-value-1234")
    lookalike = {**JOB, "judge": {"base_url": "http://app:8080.evil.example/api/v1/llm"}}
    assert "must point at" in runner_app.refusal(lookalike, "s3cret-value-1234")
    assert "unknown tool" in runner_app.refusal({**JOB, "tool": "rm-rf"}, "s3cret-value-1234")


def test_checks_are_off_when_not_configured(monkeypatch) -> None:
    monkeypatch.delenv("BP_EVAL_RUNNER_SECRET", raising=False)
    monkeypatch.delenv("BP_EVAL_APP_URL", raising=False)
    assert runner_app.refusal(JOB, None) is None
