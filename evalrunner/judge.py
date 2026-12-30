"""The judge model, reached only through the app's metered /api/v1/llm endpoint."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx


class JudgeError(Exception):
    pass


def chat(client: httpx.Client, judge: dict[str, Any], messages: list[dict[str, str]], *, json_mode: bool = True, timeout: float = 180.0) -> str:
    body: dict[str, Any] = {"model": judge["model"], "messages": messages, "temperature": judge.get("temperature", 0.0)}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    response = client.post(
        f"{judge['base_url'].rstrip('/')}/chat/completions",
        json=body,
        headers={"Authorization": f"Bearer {judge['api_key']}"},
        timeout=timeout,
    )
    if response.status_code >= 400:
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = response.text[:300]
        raise JudgeError(f"judge endpoint returned {response.status_code}: {message}")
    return response.json()["choices"][0]["message"]["content"] or ""


def parse_json(text: str) -> dict[str, Any] | None:
    """Lenient: small judges wrap JSON in prose or code fences."""
    text = (text or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text)
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except ValueError:
        match = re.search(r"\{.*\}", text, re.S)
        if match:
            try:
                data = json.loads(match.group(0))
                return data if isinstance(data, dict) else None
            except ValueError:
                return None
    return None
