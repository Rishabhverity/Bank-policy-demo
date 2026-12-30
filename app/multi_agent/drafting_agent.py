"""Drafting specialist: answer only from supplied evidence (no retrieve tools)."""

from __future__ import annotations

from typing import Any

from app.multi_agent.roster import REMITS
from app.multi_agent.state import Blackboard
from app.rag.generate import generate_answer
from app.rag.retrieve import RetrievedChunk
from app.rag.schemas import MARKER


def run_drafting(board: Blackboard) -> dict[str, Any]:
    remit = REMITS["drafting"]
    board.current_agent = "drafting"
    retrieved = [
        RetrievedChunk(
            chunk_id=c["chunk_id"],
            policy_id=c["policy_id"],
            policy_version=c.get("policy_version") or "",
            body=c.get("body") or "",
            rank=int(c.get("rank") or i + 1),
            score=float(c.get("score") or 0.0),
        )
        for i, c in enumerate(board.chunks)
    ]
    try:
        answer, gen_trace = generate_answer(board.goal, retrieved)
        cite_ok = all(c in {x.policy_id for x in retrieved} for c in answer.citations)
        board.draft_answer = answer.answer or ""
        board.citations = list(answer.citations or [])
        board.policy_marker = answer.policy_marker or MARKER
        board.insufficient_evidence = bool(answer.insufficient_evidence)
        board.claims_verified = cite_ok
        board.generation = dict(gen_trace or {})
        ok = True
        err = None
        summary = (
            "Drafted with insufficient-evidence fence."
            if board.insufficient_evidence
            else f"Drafted answer ({len(board.draft_answer)} chars)."
        )
        detail = (
            f"Draft cites {', '.join(f'[{c}]' for c in board.citations) or 'none'}; "
            f"marker {MARKER} {'present' if board.policy_marker == MARKER else 'missing'}"
        )
    except Exception as exc:  # noqa: BLE001
        ok = False
        err = str(exc)
        board.draft_answer = ""
        board.generation = {"ok": False, "error": err}
        summary = f"Drafting failed: {err}"
        detail = err

    board.append_agent(
        role="drafting",
        label=remit.label,
        remit=remit.remit,
        summary=summary,
        detail=detail,
        tools_used=[],
        ok=ok,
        error=err,
    )
    return {
        "goal": board.goal,
        "chunk_ids": board.chunk_ids,
        "chunks": board.chunks,
        "draft_answer": board.draft_answer,
        "citations": board.citations,
        "policy_marker": board.policy_marker,
        "insufficient_evidence": board.insufficient_evidence,
        "claims_verified": board.claims_verified,
        "generation": board.generation,
        "producing_agent": "drafting",
    }
