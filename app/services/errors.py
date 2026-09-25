"""Service-layer failures mapped to the API error shape."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class ServiceError(Exception):
    """Raised when a write or validation rule refuses the request."""

    code: str
    message: str
    status_code: int = 422
    policy_refs: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"
