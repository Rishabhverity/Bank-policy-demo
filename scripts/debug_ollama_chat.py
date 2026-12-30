"""Debug Ollama chat from inside the app container."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from app.config import get_settings
from app.rag.generate import _extract_json_object, _gateway_generate


def main() -> None:
    s = get_settings()
    base = (s.llm_base_url or "").rstrip("/")
    print("base", base, "model", s.chat_model)
    body = {
        "model": s.chat_model,
        "temperature": 0,
        "messages": [
            {
                "role": "user",
                "content": (
                    'Reply with JSON object only: '
                    '{"answer":"x","citations":["P02"],"confidence":"high",'
                    '"requires_escalation":false,"policy_marker":"REQ_POLICY_01",'
                    '"insufficient_evidence":false}'
                ),
            }
        ],
    }
    req = urllib.request.Request(
        f"{base}/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {s.llm_api_key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode())
        content = data["choices"][0]["message"]["content"]
        print("content", content[:400])
        print("parsed", _extract_json_object(content))
    except Exception as exc:  # noqa: BLE001
        print("ERR", type(exc).__name__, exc)
        if isinstance(exc, urllib.error.HTTPError):
            print(exc.read().decode()[:500])

    print("gateway_generate", _gateway_generate("Say hi as PolicyAnswer JSON with marker REQ_POLICY_01"))


if __name__ == "__main__":
    main()
