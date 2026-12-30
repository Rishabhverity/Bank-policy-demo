"""Embeddings: optional gateway, deterministic local vectors for offline sandbox."""

from __future__ import annotations

import hashlib
import json
import math
import re
import urllib.error
import urllib.request

from app.config import get_settings

DIM = 64
_TOKEN = re.compile(r"[a-z0-9]+")


def local_embed(text: str, *, dim: int = DIM) -> list[float]:
    """Bag-of-hashed-tokens vector; stable across runs, no egress."""
    vec = [0.0] * dim
    for tok in _TOKEN.findall((text or "").lower()):
        digest = hashlib.sha256(tok.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:2], "big") % dim
        sign = 1.0 if digest[2] % 2 == 0 else -1.0
        vec[idx] += sign
    return _l2_normalize(vec)


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True))


def _embeddings_request(base: str, key: str, model: str, texts: list[str]) -> list[list[float]] | None:
    payload = json.dumps({"model": model, "input": texts}).encode("utf-8")
    req = urllib.request.Request(
        f"{base}/embeddings",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return None
    items = data.get("data") or []
    if len(items) != len(texts):
        return None
    out: list[list[float]] = []
    for item in sorted(items, key=lambda row: int(row.get("index", 0))):
        emb = item.get("embedding")
        if not isinstance(emb, list):
            return None
        out.append(_l2_normalize([float(x) for x in emb]))
    return out


def gateway_embed(texts: list[str]) -> list[list[float]] | None:
    """Call OpenAI-compatible /v1/embeddings when BP_LLM_* is configured.

    Ollama sometimes rejects batched inputs; fall back to one text at a time.
    """
    settings = get_settings()
    base = (settings.llm_base_url or "").rstrip("/")
    key = settings.llm_api_key or ""
    if not base or not key or not texts:
        return None
    model = settings.embedding_model

    batched = _embeddings_request(base, key, model, texts)
    if batched is not None:
        return batched

    # Per-item requests (more reliable with Ollama embed models).
    out: list[list[float]] = []
    for text in texts:
        one = _embeddings_request(base, key, model, [text])
        if one is None:
            return None
        out.extend(one)
    return out


def embed_texts(
    texts: list[str],
    *,
    prefer_local: bool = False,
) -> tuple[list[list[float]], str]:
    """Return vectors and method name (`gateway` or `local`).

    prefer_local skips the remote embed call (useful for query-time scoring so
    Ollama does not unload the chat model to load an embed model).
    """
    if prefer_local:
        return [local_embed(t) for t in texts], "local"
    remote = gateway_embed(texts)
    if remote is not None:
        return remote, "gateway"
    return [local_embed(t) for t in texts], "local"
