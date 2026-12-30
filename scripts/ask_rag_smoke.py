"""POST a policy question to the running assistant (expects BP_MODE=rag)."""

from __future__ import annotations

import json
import urllib.request

BASE = "http://127.0.0.1:8080"


def main() -> None:
    token_req = urllib.request.Request(
        f"{BASE}/api/v1/auth/token",
        data=json.dumps({"username": "asha", "password": "sandbox-pass"}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(token_req, timeout=30) as resp:
        token = json.loads(resp.read().decode())["access_token"]

    ask_req = urllib.request.Request(
        f"{BASE}/api/v1/assistant/ask",
        data=json.dumps(
            {
                "question": (
                    "A customer sent an international transfer that shows settled. "
                    "Can it still be cancelled?"
                )
            }
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    with urllib.request.urlopen(ask_req, timeout=180) as resp:
        body = json.loads(resp.read().decode())
    print(
        json.dumps(
            {
                "model": body.get("model"),
                "citations": body.get("citations"),
                "finish_reason": body.get("finish_reason"),
                "answer_prefix": (body.get("answer") or "")[:160],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
