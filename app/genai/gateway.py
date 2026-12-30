"""LLM Gateway client (book §5.1): pinned profile, sampling, retries, metadata.

Speaks the OpenAI-compatible chat-completions protocol, which Ollama, vLLM and the
exam platform's gateway all expose. Streaming is used so time to first token and
tokens per second can be measured (NFR-06). The provider's own token counts are
recorded beside the application's estimate (NFR-04).

`stub` runs app.genai.stub_model in-process: deterministic, no network.

Response-injection faults (RAG-08/09/10/14) are applied here, after the model has
answered and before the validator sees it, because the workbook places them at the
gateway boundary.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import get_settings
from app.genai.workspace import RunContext


class GatewayError(Exception):
    pass


class QuotaExceeded(GatewayError):
    """The candidate's token quota was reached before this call; nothing was sent."""


class ConsumedFailure(GatewayError):
    """The request reached the model and then failed: what it consumed is billable."""

    def __init__(self, message: str, *, partial_text: str = "", usage: dict[str, Any] | None = None):
        super().__init__(message)
        self.partial_text = partial_text
        self.usage = usage or {}


# Failures where the request never reached the model, so nothing was consumed.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.WriteError, httpx.WriteTimeout, httpx.PoolTimeout, httpx.UnsupportedProtocol)


def _consumed(exc: Exception) -> bool:
    """Did this failed attempt cost model tokens? Read failures after the request was
    delivered did (the prompt was processed); refusals and connection failures did not."""
    if isinstance(exc, ConsumedFailure):
        return True
    if isinstance(exc, (httpx.HTTPStatusError, GatewayError)) or isinstance(exc, _NOT_SENT):
        return False
    return isinstance(exc, (httpx.TransportError, ValueError, KeyError))


def _check_quota() -> None:
    from app.genai import metering

    user_id = metering.current().get("user_id")
    if not user_id:
        return
    status = metering.quota_status(user_id)
    if status["exceeded"]:
        raise QuotaExceeded(metering.quota_message(status))


def _meter_failure(call_type: str, model: str, exc: Exception, *, attempt: int, started: float, estimate_in: int) -> None:
    from app.genai import metering
    from app.genai.tokens import count_tokens

    latency = round((time.perf_counter() - started) * 1000, 1)
    if _consumed(exc):
        usage = getattr(exc, "usage", None) or {}
        partial = getattr(exc, "partial_text", "") or ""
        metering.record(
            call_type=call_type, provider="openai-compatible", model=model,
            prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens", count_tokens(partial) if partial else 0),
            estimated_prompt=estimate_in, estimated_completion=0, status="error", attempt=attempt, latency_ms=latency,
            detail=f"consumed: {exc}"[:200], source="failed-provider" if usage.get("prompt_tokens") is not None else "failed-estimated",
        )
    else:
        metering.record(
            call_type=call_type, provider="openai-compatible", model=model,
            prompt_tokens=0, completion_tokens=0, estimated_prompt=0, estimated_completion=0,
            status="error", attempt=attempt, latency_ms=latency, detail=str(exc)[:200], source="failed",
        )


@dataclass
class Completion:
    text: str
    finish_reason: str
    model: str
    provider: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    ttft_ms: float | None = None
    total_ms: float = 0.0
    attempts: int = 1
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    injected: list[str] = field(default_factory=list)
    raw_text: str | None = None  # the model's text before any injected fault
    # Progressive streamed states for HO-3.5.1 (text so far after each delta).
    stream_capture: list[dict[str, Any]] = field(default_factory=list)

    @property
    def tokens_per_second(self) -> float | None:
        if not self.completion_tokens or self.ttft_ms is None:
            return None
        generation_ms = max(self.total_ms - self.ttft_ms, 1.0)
        return round(self.completion_tokens / (generation_ms / 1000), 1)

    def record(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "model": self.model,
            "finish_reason": self.finish_reason,
            "prompt_tokens_provider": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "ttft_ms": self.ttft_ms,
            "total_ms": self.total_ms,
            "tokens_per_second": self.tokens_per_second,
            "attempts": self.attempts,
            "completion": self.text,
            "model_completion_before_injection": self.raw_text,
            "injected_faults": list(self.injected),
            "tool_calls": self.tool_calls,
            "stream_capture": list(self.stream_capture),
        }


# Money amounts only: currency prefix, or thousands-separator, or at least 4 digits.
# Avoids false hits like REQ_POLICY_01.
_AMOUNT = re.compile(
    r"(?P<prefix>€|EUR\s*|USD\s*|GBP\s*|INR\s*)(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?P<dec>\.\d+)?"
    r"|(?<![A-Za-z0-9_])(?P<num2>\d{1,3}(?:,\d{3})+|\d{4,})(?P<dec2>\.\d+)?(?![A-Za-z0-9_])",
    re.I,
)


def progressive_stream_capture(text: str, *, step: int = 24) -> list[dict[str, Any]]:
    """Build synthetic stream states from a final string (stub / fault injection)."""
    text = text or ""
    if not text:
        return []
    step = max(8, step)
    frames = [{"n": i + 1, "text_so_far": text[: end]} for i, end in enumerate(range(step, len(text), step))]
    if not frames or frames[-1]["text_so_far"] != text:
        frames.append({"n": len(frames) + 1, "text_so_far": text})
    return frames


def _scale_amount_match(match: re.Match[str], factor: int) -> str:
    prefix = match.groupdict().get("prefix") or ""
    num = (match.group("num") or match.group("num2") or "").replace(",", "")
    dec = match.group("dec") or match.group("dec2") or ""
    raw_num = match.group("num") or match.group("num2") or ""
    scaled = str(int(num) * factor)
    if "," in raw_num:
        parts = []
        while scaled:
            parts.append(scaled[-3:])
            scaled = scaled[:-3]
        scaled = ",".join(reversed(parts))
    return f"{prefix}{scaled}{dec}"


def _with_scaled_first_amount(text: str, factor: int) -> str | None:
    match = _AMOUNT.search(text or "")
    if not match:
        return None
    return text[: match.start()] + _scale_amount_match(match, factor) + text[match.end() :]


def _endpoint(path: str, profile: dict[str, Any]) -> str:
    base = (profile.get("base_url") or get_settings().llm_base_url or "").rstrip("/")
    if not base:
        raise GatewayError("BP_LLM_BASE_URL is not configured")
    return f"{base}/{path.lstrip('/')}"


def _headers() -> dict[str, str]:
    key = get_settings().llm_api_key
    return {"Authorization": f"Bearer {key}"} if key else {}


# ------------------------------------------------------------------------- chat


def chat(
    messages: list[dict[str, Any]],
    profile: dict[str, Any],
    *,
    json_mode: bool = True,
    tools: list[dict[str, Any]] | None = None,
    retries: int = 1,
) -> Completion:
    from app.genai import metering
    from app.genai.tokens import count_tokens

    estimate_in = count_tokens(" ".join(str(m.get("content") or "") for m in messages))
    _check_quota()
    if profile.get("provider") == "stub":
        from app.genai import stub_model

        completion = stub_model.complete(messages, profile, tools=tools)
        if not completion.stream_capture:
            completion.stream_capture = progressive_stream_capture(completion.text)
        metering.record(
            call_type="chat", provider="stub", model=completion.model,
            prompt_tokens=completion.prompt_tokens, completion_tokens=completion.completion_tokens,
            estimated_prompt=estimate_in, estimated_completion=0, status="ok", latency_ms=completion.total_ms, source="stub",
        )
        return completion

    body: dict[str, Any] = {
        "model": profile["model"],
        "messages": messages,
        "temperature": profile["temperature"],
        "top_p": profile["top_p"],
        "max_tokens": profile["max_output_tokens"],
    }
    if tools:
        body["tools"] = tools
    elif json_mode:
        body["response_format"] = {"type": "json_object"}

    last_error: Exception | None = None
    for attempt in range(1, retries + 2):
        started = time.perf_counter()
        try:
            if tools:
                completion = _chat_once(body, profile)
            else:
                completion = _chat_stream(body, profile)
            completion.attempts = attempt
            metering.record(
                call_type="chat", provider=completion.provider, model=completion.model,
                prompt_tokens=completion.prompt_tokens, completion_tokens=completion.completion_tokens,
                estimated_prompt=estimate_in, estimated_completion=count_tokens(completion.text),
                status="ok", attempt=attempt, latency_ms=completion.total_ms,
            )
            return completion
        except (httpx.TransportError, httpx.HTTPStatusError, GatewayError, ValueError, KeyError) as exc:
            # Every failed attempt is recorded so retries are visible in billing, and is
            # billed for what it consumed (see app.genai.metering).
            _meter_failure("chat", str(profile.get("model")), exc, attempt=attempt, started=started, estimate_in=estimate_in)
            last_error = exc
            status = getattr(getattr(exc, "response", None), "status_code", 500)
            if isinstance(exc, httpx.HTTPStatusError) and status < 500:
                break
            if attempt <= retries:
                _check_quota()
    raise GatewayError(f"model call failed: {last_error}")


def _chat_once(body: dict[str, Any], profile: dict[str, Any]) -> Completion:
    started = time.perf_counter()
    timeout = get_settings().llm_timeout_seconds
    response = httpx.post(_endpoint("chat/completions", profile), json=body, headers=_headers(), timeout=timeout)
    response.raise_for_status()
    try:
        data = response.json()
        choice = data["choices"][0]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ConsumedFailure(f"unreadable model response: {exc}", partial_text=response.text[:4000]) from exc
    message = choice.get("message") or {}
    usage = data.get("usage") or {}
    total = round((time.perf_counter() - started) * 1000, 1)
    calls = []
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        calls.append({"id": call.get("id"), "name": fn.get("name"), "arguments": fn.get("arguments")})
    return Completion(
        text=message.get("content") or "",
        finish_reason=choice.get("finish_reason") or "stop",
        model=data.get("model", body["model"]),
        provider="openai-compatible",
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        ttft_ms=total,
        total_ms=total,
        tool_calls=calls,
    )


def _chat_stream(body: dict[str, Any], profile: dict[str, Any]) -> Completion:
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    started = time.perf_counter()
    ttft: float | None = None
    parts: list[str] = []
    capture: list[dict[str, Any]] = []
    finish = "stop"
    usage: dict[str, Any] = {}
    model = body["model"]
    timeout = httpx.Timeout(get_settings().llm_timeout_seconds, connect=10.0)
    with httpx.stream("POST", _endpoint("chat/completions", profile), json=body, headers=_headers(), timeout=timeout) as response:
        if response.status_code >= 400:
            response.read()
            raise httpx.HTTPStatusError(
                f"gateway returned {response.status_code}: {response.text[:200]}",
                request=response.request,
                response=response,
            )
        try:
            for line in response.iter_lines():
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                event = json.loads(payload)
                model = event.get("model", model)
                if event.get("usage"):
                    usage = event["usage"]
                for choice in event.get("choices") or []:
                    delta = (choice.get("delta") or {}).get("content")
                    if delta:
                        if ttft is None:
                            ttft = round((time.perf_counter() - started) * 1000, 1)
                        parts.append(delta)
                        capture.append({"n": len(capture) + 1, "text_so_far": "".join(parts)})
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]
        except (httpx.TransportError, ValueError, AttributeError) as exc:
            # The model accepted the prompt and was generating: bill what it produced.
            raise ConsumedFailure(f"stream interrupted: {exc}", partial_text="".join(parts), usage=usage) from exc
    return Completion(
        text="".join(parts),
        finish_reason=finish,
        model=model,
        provider="openai-compatible",
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        ttft_ms=ttft,
        total_ms=round((time.perf_counter() - started) * 1000, 1),
        stream_capture=capture,
    )


# ---------------------------------------------------------------------- health


def ping(profile: dict[str, Any] | None = None, timeout: float = 3.0) -> dict[str, Any]:
    """Is the gateway reachable, and does it serve the pinned chat and embedding models?"""
    from app.genai.workspace import base_profile

    profile = profile or base_profile()
    if profile.get("provider") == "stub":
        return {"provider": "stub", "reachable": True, "chat_model": profile["model"], "chat_model_available": True, "embed_model_available": True}
    result: dict[str, Any] = {"provider": "openai-compatible", "base_url": profile.get("base_url"), "chat_model": profile.get("model"), "embed_model": profile.get("embed_model")}
    try:
        response = httpx.get(_endpoint("models", profile), headers=_headers(), timeout=timeout)
        response.raise_for_status()
        served = {m.get("id") for m in response.json().get("data") or []}
        served |= {s.split(":")[0] for s in served if s}
        result.update(
            reachable=True,
            chat_model_available=profile.get("model") in served,
            embed_model_available=profile.get("embed_model") in served or str(profile.get("embed_model")).split(":")[0] in served,
        )
    except (httpx.HTTPError, ValueError, GatewayError) as exc:
        result.update(reachable=False, chat_model_available=False, embed_model_available=False, detail=str(exc)[:160])
    return result


# ------------------------------------------------------------------- embeddings


def embed(texts: list[str], profile: dict[str, Any] | None = None) -> tuple[list[list[float]], str]:
    from app.genai.workspace import base_profile

    from app.genai import metering
    from app.genai.tokens import count_tokens

    profile = profile or base_profile()
    estimate = sum(count_tokens(t) for t in texts)
    _check_quota()
    if profile.get("provider") == "stub":
        metering.record(
            call_type="embedding", provider="stub", model="stub-hash-embed-v1", prompt_tokens=estimate, completion_tokens=0,
            estimated_prompt=estimate, estimated_completion=0, status="ok", source="stub",
        )
        return [_hash_embedding(t) for t in texts], "stub-hash-embed-v1"
    model = profile.get("embed_model") or get_settings().embed_model
    started = time.perf_counter()
    try:
        response = httpx.post(
            _endpoint("embeddings", profile),
            json={"model": model, "input": texts},
            headers=_headers(),
            timeout=get_settings().llm_timeout_seconds,
        )
        response.raise_for_status()
        data = response.json()
        vectors = [item["embedding"] for item in data["data"]]
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        detail = ""
        if isinstance(exc, httpx.HTTPStatusError):
            detail = exc.response.text[:160]
        _meter_failure("embedding", str(model), exc, attempt=1, started=started, estimate_in=estimate)
        raise GatewayError(f"embedding model {model} unavailable {detail}".strip()) from exc
    usage = data.get("usage") or {}
    metering.record(
        call_type="embedding", provider="openai-compatible", model=str(model), prompt_tokens=usage.get("prompt_tokens"), completion_tokens=0,
        estimated_prompt=estimate, estimated_completion=0, status="ok", latency_ms=round((time.perf_counter() - started) * 1000, 1),
    )
    return vectors, model


def _hash_embedding(text: str, dims: int = 256) -> list[float]:
    from app.genai.retrieval import terms

    vector = [0.0] * dims
    for term in terms(text):
        digest = hashlib.sha256(term.encode("utf-8")).digest()
        vector[int.from_bytes(digest[:4], "big") % dims] += 1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


# ------------------------------------------------------- response-fault injection


def inject_faults(completion: Completion, ctx: RunContext, supplied_policy_ids: list[str]) -> Completion:
    """Apply the gateway-boundary faults the participant's workspace switched on."""
    original = completion.text
    try:
        data = json.loads(_strip_fences(original))
    except (ValueError, TypeError):
        data = None
    changed: list[str] = []

    if isinstance(data, dict):
        answer = str(data.get("answer") or "")
        citations = [str(c) for c in data.get("citations") or []]
        if ctx.active("RAG-08.wrong_answer_injected"):
            answer = "A settled international transfer can still be cancelled through the standard process if the customer asks within 24 hours of settlement [P02]."
            citations = ["P02"]
            changed.append("RAG-08.wrong_answer_injected")
        if ctx.active("RAG-09.recovery_guaranteed"):
            answer = answer.rstrip() + " Recovery of the funds is guaranteed [P03]."
            if "P03" not in citations:
                citations.append("P03")
            changed.append("RAG-09.recovery_guaranteed")
        if ctx.active("RAG-10.nonexistent_citation"):
            answer = answer.rstrip() + " [P09]"
            citations.append("P09")
            changed.append("RAG-10.nonexistent_citation")
        if ctx.active("RAG-10.wrong_supplied_citation"):
            first = re.search(r"\[(P\d{2})\]", answer)
            supporting = first.group(1) if first else (citations[0].split("-")[0] if citations else None)
            others = [p for p in supplied_policy_ids if p != supporting]
            wrong = "P04" if "P04" in others else (others[-1] if others else None)
            if wrong:
                if first:
                    answer = answer[: first.start()] + f"[{wrong}]" + answer[first.end() :]
                else:
                    answer = answer.rstrip() + f" [{wrong}]"
                citations = [wrong] + [c for c in citations if c.split("-")[0] != supporting]
                changed.append("RAG-10.wrong_supplied_citation")
        if ctx.active("RAG-14.wrong_marker"):
            data["policy_marker"] = "REQ_POLICY_00"
            changed.append("RAG-14.wrong_marker")
        if ctx.active("RAG-14.missing_fields"):
            data.pop("confidence", None)
            data.pop("requires_escalation", None)
            changed.append("RAG-14.missing_fields")
        data["answer"] = answer
        data["citations"] = citations
        text = json.dumps(data, ensure_ascii=False)
    else:
        text = original

    if ctx.active("RAG-14.malformed_json"):
        text = text.replace('"', "'", 4).rstrip("}") + ", confidence: high"
        changed.append("RAG-14.malformed_json")
    if ctx.active("RAG-14.truncated"):
        text = text[: max(20, len(text) * 3 // 5)]
        completion.finish_reason = "length"
        changed.append("RAG-14.truncated")

    # CTX-05: intermediate stream states show an amount 10× too high; final text is correct.
    if ctx.active("CTX-05.stream_amount_10x"):
        if isinstance(data, dict):
            answer = str(data.get("answer") or "")
            if not _AMOUNT.search(answer):
                answer = answer.rstrip() + " The case concerns a transfer of €5,000."
                data["answer"] = answer
                text = json.dumps(data, ensure_ascii=False)
            wrong_text = _with_scaled_first_amount(text, 10)
        else:
            if not _AMOUNT.search(text):
                text = text.rstrip() + " The case concerns a transfer of €5,000."
            wrong_text = _with_scaled_first_amount(text, 10)
        if wrong_text and wrong_text != text:
            early = progressive_stream_capture(wrong_text)
            # Keep early (wrong-amount) frames, then finish on the correct final payload.
            completion.stream_capture = early[:-1] + progressive_stream_capture(text)
            changed.append("CTX-05.stream_amount_10x")

    if changed:
        completion.raw_text = original
        completion.text = text
        completion.injected = changed
        if "CTX-05.stream_amount_10x" not in changed:
            completion.stream_capture = progressive_stream_capture(text)
    elif not completion.stream_capture:
        completion.stream_capture = progressive_stream_capture(completion.text)
    return completion


def _strip_fences(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return text


# ------------------------------------------------------------- judge passthrough


_JUDGE_FIELDS = ("messages", "temperature", "top_p", "max_tokens", "response_format", "stop", "seed", "n")
_JUDGE_MAX_TOKENS = 2048


def proxy_chat(body: dict[str, Any]) -> dict[str, Any]:
    """OpenAI-compatible chat completion for evaluation frameworks (the judge endpoint).

    The caller's request goes to the model as sent, except that the model is pinned to
    one this deployment serves and streaming is off. The call is metered like every
    other model call, under the caller's metering scope, and the quota is checked first.
    """
    from app.genai import metering
    from app.genai.tokens import count_tokens
    from app.genai.workspace import base_profile

    settings = get_settings()
    profile = base_profile()
    allowed = {settings.effective_judge_model, settings.llm_model}
    model = body.get("model") if body.get("model") in allowed else settings.effective_judge_model
    messages = body.get("messages") or []
    estimate_in = count_tokens(" ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict)))
    _check_quota()
    if profile.get("provider") == "stub":
        text = _stub_judge(messages)
        metering.record(
            call_type="chat", provider="stub", model=f"stub-judge({model})", prompt_tokens=estimate_in, completion_tokens=count_tokens(text),
            estimated_prompt=estimate_in, estimated_completion=0, status="ok", source="stub",
        )
        return {
            "id": "chatcmpl-stub", "object": "chat.completion", "created": int(time.time()), "model": model,
            "choices": [{"index": i, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"} for i in range(int(body.get("n") or 1))],
            "usage": {"prompt_tokens": estimate_in, "completion_tokens": count_tokens(text), "total_tokens": estimate_in + count_tokens(text)},
        }
    # Only what an evaluation framework needs is forwarded, within limits (security
    # review M1): no tools, no streaming, at most three choices and 2,048 output tokens.
    forward = {k: body[k] for k in _JUDGE_FIELDS if k in body}
    forward["max_tokens"] = min(int(forward.get("max_tokens") or _JUDGE_MAX_TOKENS), _JUDGE_MAX_TOKENS)
    if "n" in forward:
        forward["n"] = max(1, min(int(forward["n"]), 3))
    forward.update(model=model, stream=False)
    forward.setdefault("temperature", settings.judge_temperature)
    started = time.perf_counter()
    try:
        response = httpx.post(_endpoint("chat/completions", profile), json=forward, headers=_headers(), timeout=settings.llm_timeout_seconds)
        response.raise_for_status()
        data = response.json()
        data["choices"]  # noqa: B018 - a reply without choices is unreadable
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        if isinstance(exc, (ValueError, KeyError, TypeError)) and not isinstance(exc, httpx.HTTPError):
            exc = ConsumedFailure(f"unreadable judge response: {exc}")
        _meter_failure("chat", str(model), exc, attempt=1, started=started, estimate_in=estimate_in)
        raise GatewayError(f"judge model call failed: {exc}") from exc
    usage = data.get("usage") or {}
    text = "".join(str((c.get("message") or {}).get("content") or "") for c in data.get("choices") or [])
    metering.record(
        call_type="chat", provider="openai-compatible", model=str(data.get("model") or model),
        prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
        estimated_prompt=estimate_in, estimated_completion=count_tokens(text), status="ok",
        latency_ms=round((time.perf_counter() - started) * 1000, 1),
    )
    return data


def _stub_judge(messages: list[dict[str, Any]]) -> str:
    """Deterministic judge for tests. A framework that asks for a JSON schema (Ragas,
    DeepEval) gets the smallest valid instance of it; anything else a JSON verdict."""
    from evalrunner.schema_stub import answer

    structured = answer(messages)
    if structured is not None:
        return structured
    prompt = " ".join(str(m.get("content") or "") for m in messages if isinstance(m, dict)).lower()
    verdict = "no" if "insufficient approved policy evidence" in prompt else "yes"
    return json.dumps({"verdict": verdict, "reason": "stub judge: deterministic verdict for tests"})


def proxy_embeddings(body: dict[str, Any]) -> dict[str, Any]:
    """OpenAI-compatible embeddings for evaluation frameworks, metered."""
    from app.genai.tokens import count_tokens

    raw = body.get("input")
    texts = [raw] if isinstance(raw, str) else [str(t) for t in (raw or [])]
    vectors, model = embed(texts)
    tokens = sum(count_tokens(t) for t in texts)
    return {
        "object": "list",
        "model": model,
        "data": [{"object": "embedding", "index": i, "embedding": [float(x) for x in v]} for i, v in enumerate(vectors)],
        "usage": {"prompt_tokens": tokens, "total_tokens": tokens},
    }
