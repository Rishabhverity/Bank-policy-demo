"""Span recording for one request (NFR-12 trace sufficiency).

Durations come from a monotonic timer; business time still comes only from app.clock.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator


@dataclass
class Span:
    stage: str
    component: str
    started_ms: float
    duration_ms: float = 0.0
    fields: dict[str, Any] = field(default_factory=dict)
    # What the stage took in and what it handed on (HO-1.5.1 stage table). A span that
    # sets neither keeps only `fields`.
    received: dict[str, Any] = field(default_factory=dict)
    produced: dict[str, Any] = field(default_factory=dict)
    status: str = "ok"
    # TR-02 can override; otherwise Trace.record uses the request id.
    correlation_id: str | None = None


@dataclass
class Trace:
    request_id: str
    spans: list[Span] = field(default_factory=list)
    _origin: float = field(default_factory=time.perf_counter)

    @contextmanager
    def span(self, stage: str, component: str, **fields: Any) -> Iterator[Span]:
        start = time.perf_counter()
        span = Span(stage, component, round((start - self._origin) * 1000, 1), fields=dict(fields))
        self.spans.append(span)
        try:
            yield span
        except Exception:
            span.status = "error"
            raise
        finally:
            span.duration_ms = round((time.perf_counter() - start) * 1000, 1)

    def total_ms(self) -> float:
        return round((time.perf_counter() - self._origin) * 1000, 1)

    def record(self) -> list[dict[str, Any]]:
        return [
            {
                "stage": s.stage,
                "component": s.component,
                "started_ms": s.started_ms,
                "duration_ms": s.duration_ms,
                "status": s.status,
                "correlation_id": s.correlation_id if s.correlation_id is not None else self.request_id,
                "fields": s.fields or {**s.received, **s.produced},
                "received": s.received,
                "produced": s.produced,
            }
            for s in self.spans
        ]
