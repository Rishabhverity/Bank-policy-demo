"""Smoke: JSON extract + offline generate (no DB / no Ollama required)."""

from app.rag.generate import _extract_json_object, generate_answer
from app.rag.retrieve import RetrievedChunk

parsed = _extract_json_object(
    '```json\n{"answer":"hi","citations":["P02"],"policy_marker":"REQ_POLICY_01",'
    '"insufficient_evidence":false,"confidence":"high","requires_escalation":false}\n```'
)
assert parsed and parsed["citations"] == ["P02"]

empty, trace = generate_answer("anything", [])
assert empty.insufficient_evidence
assert trace["generation_source"] == "offline"

chunks = [
    RetrievedChunk("P02-v2.0-01", "P02", "2.0", "After settlement cancel is closed.", 1, 4.0)
]
ans, tr = generate_answer("Can settled transfer be cancelled?", chunks)
assert not ans.insufficient_evidence
assert "P02" in ans.citations
print("smoke ok", tr["generation_source"], ans.citations)
