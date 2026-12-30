"""Token counting for the prompt budget (NFR-01, NFR-04).

NFR-04 asks for the exact tokenizer of the configured deployment. The image bundles
no tokenizer files, so the application counts with a declared approximation and the
gateway records the provider's own prompt-token count beside it on every run. The
gap between the two is itself a teaching point for NFR-04.
"""

from __future__ import annotations

import re

TOKENIZER_ID = "bp-approx-v1"

_PIECE = re.compile(r"\w+|[^\w\s]", re.UNICODE)


def count_tokens(text: str) -> int:
    """Approximate BPE count: short words are one token, long words split every 6 chars."""
    total = 0
    for piece in _PIECE.findall(text or ""):
        if piece[0].isalnum() or piece[0] == "_":
            total += 1 + (len(piece) - 1) // 6
        else:
            total += 1
    return total


def tokenizer_for(model: str) -> str:
    """The tokenizer id used for a model profile; recorded on every run (NFR-04)."""
    return TOKENIZER_ID
