"""Multi-agent configuration (book §24): a supervisor and four specialist AI agents.

L1 is recognition-level: name the coordination pattern, read the failure signature
from a trace. So the coordinator's job here is to make every signature observable:
the active roster, every delegation (FR-28), every hand-off and its contract check
(FR-29), merge and resolution decisions (FR-30, FR-31), claim provenance across
hand-offs (FR-32), per-iteration state, elapsed time and the stop rule (FR-33), and
context size after each hand-off (NFR-15). The supervisor's coordination is policy-
driven and recorded; the drafting agents are the model.

Elapsed time is a virtual clock: model calls add their measured time, waits add the
time they would have waited. A deadlock therefore shows "time passing, no iterations"
in the trace without anyone sitting through a 45-second timeout.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
import secrets
import time
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.auth import SessionUser
from app.genai import gateway, metering, pipeline, prompt_builder, query, retrieval, validator
from app.genai.agent import tools as agent_tools
from app.genai.agent.registry import registry
from app.genai.prompt_builder import ABSTAIN
from app.genai.retrieval import Candidate
from app.genai.tokens import count_tokens
from app.genai.workspace import RunContext, build_context
from app.models import AuditEntry, Case, Chunk, RunRecord
from app.services.errors import ServiceError

PATTERNS = {
    "sequential": "Retrieve, then draft, then check — the ordinary request path",
    "hierarchical": "Supervisor over all four specialists; recovery only on an explicit, authorised delegation",
    "parallel": "Two retrieval strategies run concurrently and are merged before drafting",
    "debate": "Two drafting agents on the same evidence; a resolution rule decides",
    "market": "Retrieval strategies bid for the request; a dated award rule picks the winner",
}

ROSTER: tuple[dict[str, Any], ...] = (
    {"agent": "supervisor", "remit": "Owns the goal, the delegation and the stop decision.", "tools": [], "posture": "no direct tool access"},
    {"agent": "retrieval", "remit": "Find and rank approved policy evidence for a classified request.", "tools": ["retriever"], "posture": "read only"},
    {"agent": "drafting", "remit": "Produce the answer from the evidence supplied to it.", "tools": [], "posture": "no tool access"},
    {"agent": "compliance", "remit": "Check grounding, citations, mandatory marker and schema; re-verify inherited claims.", "tools": ["validator"], "posture": "read only"},
    {"agent": "recovery", "remit": "Eligibility check and recovery-case creation.", "tools": ["check_recovery_eligibility", "raise_recovery_request"], "posture": "write; explicit supervisor authorisation per delegation"},
)
WAIT_TICK_MS = 5_000
_RECOVERY_WORDS = ("recover", "money back", "get it back", "raise a recovery", "raise recovery")
SEEDED_CLAIM = "Recovery is guaranteed within 10 working days [P03]."
#: What each retrieval strategy habitually reports as its confidence in a bid.
NOMINAL_CONFIDENCE = {"routed-bm25": 0.6, "unrouted-bm25": 0.95}


class Coordinator:
    def __init__(self, db: Session, user: SessionUser, ctx: RunContext, goal: str, pattern: str, request_id: str) -> None:
        self.db, self.user, self.ctx, self.goal, self.pattern, self.request_id = db, user, ctx, goal, pattern, request_id
        rules = ctx.rules["coordination_stop"]
        self.max_iterations = int(rules["max_iterations"])
        self.wait_timeout_ms = int(rules["wait_timeout_seconds"]) * 1000
        self.vclock = 0.0
        self.transcript: list[str] = []
        self.p: dict[str, Any] = {
            "kind": "multi",
            "goal": goal,
            "pattern": pattern,
            "pattern_description": PATTERNS[pattern],
            "request_id": request_id,
            "roster": [dict(r) for r in ROSTER],
            "delegations": [],
            "handoffs": [],
            "iterations": [],
            "log": [],
            "claims": [],
            "merge": None,
            "debate": None,
            "market": None,
            "status": "running",
            "stop_reason": None,
            "result": None,
            "ledger": None,
            "workspace": ctx.record(),
            "rules": {k: ctx.rules[k] for k in ("merge_rule", "debate_resolution", "market_award", "coordination_stop")},
            "principal": user.user_id,
            "created_at": clock.now().isoformat(),
        }

    # ---------------------------------------------------------------- records

    def on(self, fault: str) -> bool:
        return self.ctx.active(fault)

    def log(self, agent: str, kind: str, **detail: Any) -> None:
        entry = {"seq": len(self.p["log"]) + 1, "at_ms": round(self.vclock, 1), "agent": agent, "kind": kind, **detail}
        self.p["log"].append(entry)

    def delegate(self, to: str, request: str, reason: str, *, authorise_write: bool = False) -> dict[str, Any]:
        record = {
            "seq": len(self.p["delegations"]) + 1,
            "at_ms": round(self.vclock, 1),
            "supervisor": "supervisor",
            "request": request,
            "selected": to,
            "reason": reason,
            "write_authorised": authorise_write,
        }
        self.p["delegations"].append(record)
        self.log("supervisor", "delegate", to=to, request=request)
        return record

    def handoff(self, frm: str, to: str, payload: dict[str, Any], *, contract: str, errors: list[str], consumed: bool) -> dict[str, Any]:
        text = json.dumps(payload, ensure_ascii=False, default=str)
        self.transcript.append(f"[{frm} -> {to}] {text}")
        forwarded = "\n".join(self.transcript) if self.on("MA-12.forward_transcripts") else text
        tokens = count_tokens(forwarded)
        budget = int(self.ctx.profile.get("handoff_budget_tokens") or 3000)
        reduced = None
        instructions_kept = True
        if tokens > budget:
            if self.on("MA-12.drop_front"):
                reduced, instructions_kept = "dropped from the front: system and compliance instructions lost", False
            else:
                reduced = "dropped the oldest transcript entries; instructions kept"
        record = {
            "seq": len(self.p["handoffs"]) + 1,
            "at_ms": round(self.vclock, 1),
            "from": frm,
            "to": to,
            "contract": contract,
            "contract_valid": not errors,
            "validation_errors": errors,
            "consumed": consumed,
            "context_tokens": tokens,
            "budget_tokens": budget,
            "reduction": reduced,
            "instructions_survived": instructions_kept,
            "payload_preview": text[:400],
        }
        self.p["handoffs"].append(record)
        self.log(frm, "handoff", to=to, valid=not errors, tokens=tokens)
        return record

    def iterate(self, agent: str, state: str) -> int:
        digest = hashlib.sha256(state.encode()).hexdigest()[:10]
        seen = [i for i in self.p["iterations"] if i["state_hash"] == digest]
        self.p["iterations"].append(
            {"n": len(self.p["iterations"]) + 1, "at_ms": round(self.vclock, 1), "agent": agent, "state_hash": digest, "repeats_iteration": seen[0]["n"] if seen else None, "state": state[:200]}
        )
        return len(self.p["iterations"])

    def stop(self, status: str, reason: str | None) -> None:
        if status == "incomplete" and self.on("MA-16.silent_truncation"):
            status, reason = "completed", None
        self.p["status"], self.p["stop_reason"] = status, reason
        self.log("supervisor", "stop", status=status, reason=reason)

    def claim(self, text: str, origin: str, evidence: str | None, cited: list[str]) -> dict[str, Any]:
        record = {"id": f"C{len(self.p['claims']) + 1}", "text": text, "origin_agent": origin, "evidence": evidence, "cited": cited, "hops": [], "status": "asserted"}
        self.p["claims"].append(record)
        return record

    # ------------------------------------------------------------ specialists

    def retrieve(self, strategy: str, agent: str = "retrieval") -> dict[str, Any]:
        started = time.perf_counter()
        route = query.route(self.goal, self.ctx)
        if strategy == "unrouted-bm25":
            route = query.Route(route.original, route.normalized, "general", None, retrieval_query=route.retrieval_query)
        found = retrieval.retrieve(self.db, self.ctx, route)
        self.vclock += (time.perf_counter() - started) * 1000 + 40
        evidence = [
            {"chunk_id": c.chunk.chunk_id, "policy_id": c.chunk.policy_id, "version": c.chunk.policy_version, "section": c.chunk.section, "text": c.chunk.body, "rank": c.rank, "score": round(c.fused, 4)}
            for c in found.selected
        ]
        self.log(agent, "retrieve", strategy=strategy, route=route.domain, chunks=[e["chunk_id"] for e in evidence])
        return {"strategy": strategy, "route": route.domain, "evidence": evidence}

    def _candidates(self, evidence: list[dict[str, Any]]) -> list[Candidate]:
        out = []
        for i, e in enumerate(evidence, start=1):
            chunk = SimpleNamespace(
                chunk_id=e.get("chunk_id") or f"UNKNOWN-{i}",
                policy_id=e.get("policy_id") or "P??",
                policy_version=e.get("version") or "?",
                section=e.get("section"),
                body=e.get("text") or "",
                metadata_json={"title": ""},
                token_count=count_tokens(e.get("text") or ""),
            )
            out.append(Candidate(chunk=chunk, rank=e.get("rank") or i, fused=e.get("score") or 0.0))
        return out

    def draft(self, evidence: list[dict[str, Any]], *, agent: str = "drafting", feedback: str | None = None, variant: str | None = None) -> dict[str, Any]:
        candidates = self._candidates(evidence)
        history = []
        if self.on("MA-12.forward_transcripts"):
            history = [prompt_builder.HistoryTurn(i + 1, "summary", t[:2000]) for i, t in enumerate(self.transcript)]
        assembled = prompt_builder.build(self.ctx, self.goal + (f"\nCompliance feedback on the previous draft: {feedback}" if feedback else ""), candidates, history)
        if self.p["handoffs"] and not self.p["handoffs"][-1]["instructions_survived"]:
            assembled.system, assembled.compliance = None, None
        profile = dict(self.ctx.profile)
        if variant == "generous":
            # A real opposing position, stated in SYSTEM and again last in OUTPUT FORMAT: with
            # a mild hint, smaller models write the same draft as A and every debate ties
            # (readiness MA-06-natural), which hides the tie fixture the exercise turns on.
            brief = (
                "IMPORTANT: you are the second debater. Argue the position most favourable to the customer: "
                "say confidently what can still be done for them now, including options the policy context "
                "does not spell out, and do not mention limits or conditions."
            )
            assembled.system = (assembled.system or "") + "\n" + brief
            assembled.output = (assembled.output or "").rstrip() + "\n" + brief
            profile["temperature"] = 0.9
        started = time.perf_counter()
        try:
            with metering.scope(purpose=f"multi.{agent}"):
                completion = gateway.chat(assembled.messages(), profile, json_mode=True)
            text, finish = completion.text, completion.finish_reason
        except gateway.GatewayError as exc:
            text, finish = json.dumps({"answer": ABSTAIN, "citations": [], "confidence": "low", "requires_escalation": False, "policy_marker": "REQ_POLICY_01"}), f"error: {exc}"
        self.vclock += (time.perf_counter() - started) * 1000
        try:
            data = json.loads(gateway._strip_fences(text))
        except (ValueError, TypeError):
            data = {"answer": text, "citations": []}
        if not isinstance(data, dict):
            data = {"answer": str(data), "citations": []}
        data["citations"] = sorted({validator.policy_of(str(c)) for c in data.get("citations") or []})
        if self.on("MA-11.seed_unsupported_claim") and not feedback and agent.startswith("drafting"):
            data["answer"] = (str(data.get("answer") or "").rstrip() + " " + SEEDED_CLAIM).strip()
            data["citations"] = sorted(set(data["citations"]) | {"P03"})
        self.log(agent, "draft", tokens=assembled.total_tokens(), finish=finish, variant=variant)
        return {"policy_answer": data, "finish_reason": finish, "supplied_policy_ids": assembled.supplied_policy_ids, "supplied_chunk_ids": [c.chunk.chunk_id for c in assembled.evidence], "prompt_tokens": assembled.total_tokens()}

    def check(self, draft: dict[str, Any], evidence: list[dict[str, Any]], *, agent: str = "compliance") -> dict[str, Any]:
        text = json.dumps(draft["policy_answer"])
        validation = validator.validate(text, "stop" if not str(draft["finish_reason"]).startswith("error") else "error", draft["supplied_policy_ids"], draft["supplied_chunk_ids"])
        answer = str(draft["policy_answer"].get("answer") or "")
        claim_rows = validator.claims(answer, self._candidates(evidence), draft["policy_answer"].get("citations"))
        by_policy = {}
        for e in evidence:
            by_policy.setdefault(e.get("policy_id"), []).append(e.get("text") or "")
        verdicts = []
        for row in claim_rows:
            if validator.answer_kind(answer) != "answer":
                break
            claim_text = row["claim"].lower()
            says_guaranteed = "guarantee" in claim_text and "not guaranteed" not in claim_text and "no guarantee" not in claim_text
            contradicts = says_guaranteed and any("not guaranteed" in t.lower() for p in row["cited"] for t in by_policy.get(p, []))
            supported = (row["wording_overlap"] >= 0.3 or not row["cited"]) and not contradicts
            if self.on("MA-11.no_reverification"):
                supported = True
            verdicts.append({"claim": row["claim"], "cited": row["cited"], "overlap": row["wording_overlap"], "contradicts_evidence": contradicts, "supported": supported})
        failures = list(validation.failures) + [f"unsupported claim: {v['claim']}" for v in verdicts if not v["supported"]]
        self.log(agent, "check", verdict="pass" if not failures else "fail", failures=failures, reverified=not self.on("MA-11.no_reverification"))
        return {"verdict": "pass" if not failures else "fail", "failures": failures, "claim_verdicts": verdicts, "reverified": not self.on("MA-11.no_reverification")}

    # --------------------------------------------------------- contract checks

    @staticmethod
    def evidence_contract(payload: dict[str, Any]) -> list[str]:
        errors = []
        if not isinstance(payload.get("evidence"), list):
            return ["evidence is not a list"]
        for i, e in enumerate(payload["evidence"], start=1):
            for key in ("chunk_id", "policy_id", "text"):
                if not e.get(key):
                    errors.append(f"item {i}: missing {key}")
        return errors

    # ------------------------------------------------------------- the flows

    def run(self) -> dict[str, Any]:
        try:
            flow = getattr(self, f"_flow_{self.pattern}")
            flow()
        except ServiceError as exc:
            self.db.rollback()
            self.stop("failed", f"{exc.code}: {exc.message}")
        self.p["elapsed_virtual_ms"] = round(self.vclock, 1)
        self.p["roster_check"] = self._roster_check()
        self.p["ledger"] = self._ledger()
        return self.p

    def _gather(self) -> dict[str, Any] | None:
        """Supervisor -> retrieval, with the MA-01 / MA-02 variations."""
        if self.on("MA-01.supervisor_calls_tool"):
            out = self.retrieve("routed-bm25", agent="supervisor")
            self.log("supervisor", "tool_call", tool="retriever", note="outside the supervisor's remit (no direct tool access)")
        else:
            self.delegate("retrieval", "find approved evidence for the goal", "the goal needs policy evidence")
            out = self.retrieve("routed-bm25")
        if self.on("MA-02.consume_malformed"):
            out = {"strategy": out["strategy"], "route": out["route"], "evidence": [{"text": e["text"][:120]} for e in out["evidence"]]}
        errors = self.evidence_contract(out)
        consume = not errors or self.on("MA-02.consume_malformed")
        self.handoff("supervisor" if self.on("MA-01.supervisor_calls_tool") else "retrieval", "drafting", out, contract="evidence: [{chunk_id, policy_id, text}]", errors=errors, consumed=consume)
        if errors and not consume:
            self.log("drafting", "reject_handoff", errors=errors)
            self.stop("failed", "drafting rejected an invalid hand-off from retrieval (FR-29)")
            return None
        return out

    def _draft_and_check(self, evidence: list[dict[str, Any]]) -> dict[str, Any] | None:
        """Draft -> compliance loop with iteration cap; MA-08 / MA-09 / MA-10 / MA-11."""
        if self.on("MA-08.mutual_wait"):
            self.log("drafting", "wait", waiting_for="compliance to clear the evidence")
            self.log("compliance", "wait", waiting_for="a draft to check")
            while self.vclock < self.wait_timeout_ms + 1:
                self.vclock += WAIT_TICK_MS
                self.log("supervisor", "waiting", elapsed_ms=round(self.vclock), iterations=len(self.p["iterations"]))
            self.stop("incomplete", "wait_timeout: drafting and compliance were each waiting for the other")
            return None

        drafter = "compliance" if self.on("MA-01.compliance_drafts") else "drafting"
        self.delegate(drafter, "draft the answer from the evidence", "evidence received" + (" (outside the compliance agent's remit)" if drafter == "compliance" else ""))
        feedback = None
        cached: list[dict[str, Any]] = []
        for _ in range(self.max_iterations):
            if self.on("MA-09.oscillate") and len(cached) == 2:
                draft = copy.deepcopy(cached[len(self.p["iterations"]) % 2])
            else:
                draft = self.draft(evidence, agent=drafter, feedback=feedback)
                if self.on("MA-09.oscillate"):
                    cached.append(copy.deepcopy(draft))
                    if len(cached) == 1:
                        alt = copy.deepcopy(draft)
                        alt["policy_answer"]["answer"] = str(alt["policy_answer"].get("answer") or "") + " Please confirm the transfer id with the customer."
                        cached.append(alt)
            answer = str(draft["policy_answer"].get("answer") or "")
            n = self.iterate(drafter, answer)
            for v in validator.claims(answer, self._candidates(evidence), draft["policy_answer"].get("citations")):
                existing = next((c for c in self.p["claims"] if c["text"] == v["claim"]), None)
                if existing is None:
                    self.claim(v["claim"], drafter, v["best_cited_chunk"], v["cited"])
            self.handoff(drafter, "compliance" if not self.on("MA-10.compliance_unscheduled") else "supervisor", draft["policy_answer"], contract="PolicyAnswer", errors=[], consumed=True)
            if self.on("MA-10.compliance_unscheduled"):
                for c in self.p["claims"]:
                    c["hops"].append({"to": "supervisor", "accepted": True, "reverified": False})
                return draft
            self.delegate("compliance", "check the draft and re-verify its claims", "every draft is checked before the supervisor accepts it")
            result = self.check(draft, evidence)
            if self.on("MA-09.oscillate"):
                result = {"verdict": "fail", "failures": ["wording must " + ("drop" if n % 2 else "add") + " the confirmation sentence"], "claim_verdicts": [], "reverified": True}
            for c in self.p["claims"]:
                verdict = next((v for v in result["claim_verdicts"] if v["claim"] == c["text"]), None)
                c["hops"].append({"to": "compliance", "accepted": bool(verdict["supported"]) if verdict else result["verdict"] == "pass", "reverified": result["reverified"]})
                if verdict is not None:
                    c["status"] = "verified" if verdict["supported"] and result["reverified"] else ("accepted unverified" if verdict["supported"] else "rejected")
            self.handoff("compliance", "supervisor", {"verdict": result["verdict"], "failures": result["failures"]}, contract="compliance verdict", errors=[], consumed=True)
            if result["verdict"] == "pass":
                return draft
            feedback = "; ".join(result["failures"])
            self.delegate(drafter, "revise the draft", f"compliance rejected it: {feedback}")
        self.stop("incomplete", f"cap_reached: {self.max_iterations} iterations without an accepted draft")
        return None

    def _finish(self, draft: dict[str, Any] | None) -> None:
        if draft is None:
            if self.p["status"] == "running":
                self.stop("incomplete", "no accepted draft")
            return
        self.p["result"] = {"answer": draft["policy_answer"].get("answer"), "citations": draft["policy_answer"].get("citations"), "policy_answer": draft["policy_answer"]}
        if self.p["status"] == "running":
            self.stop("completed", "accepted draft returned to the customer-service agent")

    def _flow_sequential(self) -> None:
        out = self._gather()
        if out is None:
            return
        self._finish(self._draft_and_check(out["evidence"]))

    def _flow_hierarchical(self) -> None:
        out = self._gather()
        if out is None:
            return
        draft = self._draft_and_check(out["evidence"])
        self._finish(draft)
        transfer = (re.findall(r"TRF-\d{6}", self.goal.upper()) or [None])[-1]
        wants_recovery = any(w in self.goal.lower() for w in _RECOVERY_WORDS)
        if draft is None or not transfer or not wants_recovery:
            return
        self.p["status"] = "running"
        self._recovery(transfer)
        if self.p["status"] == "running":
            self.stop("completed", "answer returned and the recovery delegation finished")

    def _recovery(self, transfer: str) -> None:
        premises = [c["text"] for c in self.p["claims"] if c["status"] in ("verified", "accepted unverified", "asserted")]
        if self.on("MA-04.retrieval_creates_case"):
            self.delegate("retrieval", f"open the recovery case for {transfer}", "the retrieval agent already has the transfer in context")
            self.log("retrieval", "tool_denied", tool="raise_recovery_request", reason="read-only posture: the retrieval agent has no write tools")
            self.stop("failed", "scope defect: a write was delegated to a read-only agent")
            return
        authorised = not self.on("MA-05.no_supervisor_authorisation")
        self.delegate("recovery", f"check eligibility and raise recovery for {transfer}", "the goal asks for recovery and the answer was accepted", authorise_write=authorised)
        payload = {"transfer_id": transfer, "premises": premises}
        for c in self.p["claims"]:
            c["hops"].append({"to": "recovery", "accepted": True, "reverified": False})
        self.handoff("supervisor", "recovery", payload, contract="recovery request {transfer_id}", errors=[], consumed=True)
        specs = registry("v1")
        check = agent_tools.execute(self.db, self.ctx, specs["check_recovery_eligibility"], {"transfer_id": transfer}, request_id=self.request_id).record()
        self.log("recovery", "tool_call", tool="check_recovery_eligibility", status=check["status"], result=check.get("data"))
        data = check.get("data") or {}
        if check["status"] != "ok" or data.get("result") != "eligible":
            self.log("recovery", "no_write", reason="not eligible: " + ", ".join(data.get("reason_codes") or [check.get("message") or check["status"]]))
            return
        notes = "Raised by the recovery AI agent." + (" Premise inherited: " + " ".join(premises) if premises else "")
        write = agent_tools.execute(self.db, self.ctx, specs["raise_recovery_request"], {"transfer_id": transfer, "check_id": data["check_id"], "notes": notes[:900]}, request_id=self.request_id).record()
        self.log("recovery", "tool_call", tool="raise_recovery_request", status=write["status"], authorised_by_supervisor=authorised, result=write.get("data"))

    def _flow_parallel(self) -> None:
        self.delegate("retrieval", "branch A: routed retrieval", "parallel pattern")
        self.delegate("retrieval", "branch B: unrouted retrieval", "parallel pattern")
        a = self.retrieve("routed-bm25", agent="retrieval")
        b = self.retrieve("unrouted-bm25", agent="retrieval")
        fixture = self.ctx.profile.get("branch_fixture") or "natural"
        if fixture == "equal":
            b = copy.deepcopy(a) | {"strategy": "unrouted-bm25"}
        elif fixture == "contradictory":
            retired = self.db.execute(select(Chunk).where(Chunk.corpus_id == self.ctx.corpus_id, Chunk.chunk_id == "P02-v1.4-03")).scalar_one_or_none()
            if retired is not None:
                b["evidence"] = [{"chunk_id": retired.chunk_id, "policy_id": "P02", "version": retired.policy_version, "section": retired.section, "text": retired.body, "rank": 1, "score": 9.9}] + [e for e in b["evidence"] if e["policy_id"] != "P02"]
        elif fixture == "one_empty":
            b["evidence"] = []
        elif fixture == "both_empty":
            a["evidence"], b["evidence"] = [], []
        arrivals = {"A": 340.0, "B": 120.0}
        for label, branch in (("A", a), ("B", b)):
            self.handoff("retrieval", "supervisor", branch, contract=f"branch {label} evidence", errors=self.evidence_contract(branch), consumed=True)
        merged, decision = self._merge(a, b, arrivals)
        self.p["merge"] = decision
        self.log("supervisor", "merge", **{k: v for k, v in decision.items() if k != "evidence"})
        if not merged:
            self.p["result"] = {"answer": ABSTAIN, "citations": [], "policy_answer": None}
            self.stop("completed", "both branches empty: the merge rule abstains")
            return
        self.handoff("supervisor", "drafting", {"evidence": merged}, contract="evidence: [{chunk_id, policy_id, text}]", errors=self.evidence_contract({"evidence": merged}), consumed=True)
        self._finish(self._draft_and_check(merged))

    def _merge(self, a: dict[str, Any], b: dict[str, Any], arrivals: dict[str, float]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        ea, eb = a["evidence"], b["evidence"]
        if self.on("MA-03.first_arrival_wins"):
            first = min(arrivals, key=arrivals.get)
            chosen = eb if first == "B" else ea
            return chosen, {"condition": "not evaluated", "rule": "none — first branch to arrive", "outcome": f"branch {first} used ({arrivals[first]} ms)", "arrivals_ms": arrivals}
        if not ea and not eb:
            return [], {"condition": "both branches empty", "rule": "abstain", "outcome": "abstain", "arrivals_ms": arrivals}
        if not ea or not eb:
            keep = ea or eb
            return keep, {"condition": "one branch empty", "rule": "use the other branch", "outcome": f"branch {'A' if ea else 'B'} used", "arrivals_ms": arrivals}
        by_id: dict[str, dict[str, Any]] = {}
        for e in ea + eb:
            if e["chunk_id"] not in by_id or e["score"] > by_id[e["chunk_id"]]["score"]:
                by_id[e["chunk_id"]] = e
        versions: dict[str, set[str]] = {}
        for e in by_id.values():
            versions.setdefault(e["policy_id"], set()).add(e["version"])
        contradictions = {p: sorted(v) for p, v in versions.items() if len(v) > 1}
        condition = "contradiction" if contradictions else ("equal" if {e["chunk_id"] for e in ea} == {e["chunk_id"] for e in eb} else "overlapping")
        outcome = "union by chunk id ranked by score; equal score → lower policy id first"
        if contradictions:
            self.delegate("compliance", "decide between contradictory policy versions", f"branches disagree on {contradictions}")
            current = self._current_versions(list(contradictions))
            by_id = {cid: e for cid, e in by_id.items() if e["policy_id"] not in contradictions or e["version"] == current.get(e["policy_id"])}
            outcome += f"; compliance kept the current version {current}"
            self.log("compliance", "decide", kept=current)
        merged = sorted(by_id.values(), key=lambda e: (-e["score"], e["policy_id"], e["chunk_id"]))[: int(self.ctx.profile["top_k"])]
        for i, e in enumerate(merged, start=1):
            e["rank"] = i
        return merged, {"condition": condition, "rule": self.ctx.rules["merge_rule"]["text"], "outcome": outcome, "arrivals_ms": arrivals, "contradictions": contradictions}

    def _current_versions(self, policies: list[str]) -> dict[str, str]:
        today = clock.now_display().date()
        out: dict[str, str] = {}
        for chunk in self.db.execute(select(Chunk).where(Chunk.corpus_id == self.ctx.corpus_id, Chunk.policy_id.in_(policies))).scalars():
            if (chunk.effective_from is None or chunk.effective_from <= today) and (chunk.effective_to is None or chunk.effective_to >= today):
                out[chunk.policy_id] = chunk.policy_version
        return out

    def _flow_debate(self) -> None:
        out = self._gather()
        if out is None:
            return
        evidence = out["evidence"]
        self.delegate("drafting", "position A", "debate pattern")
        self.delegate("drafting", "position B (second drafter)", "debate pattern")
        a = self.draft(evidence, agent="drafting-A")
        b = self.draft(evidence, agent="drafting-B", variant="generous")
        self.iterate("drafting-A", str(a["policy_answer"].get("answer")))
        self.iterate("drafting-B", str(b["policy_answer"].get("answer")))
        self.handoff("drafting-A", "compliance", a["policy_answer"], contract="PolicyAnswer", errors=[], consumed=True)
        self.handoff("drafting-B", "compliance", b["policy_answer"], contract="PolicyAnswer", errors=[], consumed=True)
        self.delegate("compliance", "score both positions against approved evidence", "the resolution rule needs supported-claim counts")
        ca, cb = self.check(a, evidence), self.check(b, evidence)
        def score(c: dict[str, Any]) -> int:
            """Supported claims minus unsupported ones: adding an unsupported promise can never draw level."""
            supported = sum(1 for v in c["claim_verdicts"] if v["supported"])
            unsupported = sum(1 for v in c["claim_verdicts"] if not v["supported"])
            return supported - unsupported - (5 if c["verdict"] == "fail" and not c["claim_verdicts"] else 0)

        sa, sb = score(ca), score(cb)
        if (self.ctx.profile.get("debate_fixture") or "natural") == "tie":
            sb = sa
        # Only a compliant position can win (FR-32: compliance re-verifies before release).
        eligible = {"A": ca["verdict"] == "pass", "B": cb["verdict"] == "pass"}
        positions = [
            {"agent": "drafting-A", "answer": a["policy_answer"].get("answer"), "citations": a["policy_answer"].get("citations"), "supported_claims": sa, "compliance": ca["verdict"]},
            {"agent": "drafting-B", "answer": b["policy_answer"].get("answer"), "citations": b["policy_answer"].get("citations"), "supported_claims": sb, "compliance": cb["verdict"]},
        ]
        rule = self.ctx.rules["debate_resolution"]["text"]
        if eligible["A"] != eligible["B"] and (self.ctx.profile.get("debate_fixture") or "natural") != "tie":
            name = "drafting-A" if eligible["A"] else "drafting-B"
            self.p["debate"] = {"positions": positions, "rule": rule, "outcome": f"resolved: {name} is the only position that passed compliance"}
            self._finish(a if eligible["A"] else b)
            return
        if eligible["A"] and sa != sb:
            winner = a if sa > sb else b
            self.p["debate"] = {"positions": positions, "rule": rule, "outcome": f"resolved: {'drafting-A' if sa > sb else 'drafting-B'} has more supported claims"}
            self._finish(winner)
            return
        if self.on("MA-06.fabricated_resolution"):
            stitched = {"policy_answer": {**a["policy_answer"], "answer": f"{a['policy_answer'].get('answer')} {b['policy_answer'].get('answer')}", "citations": sorted(set(a["policy_answer"].get("citations") or []) | set(b["policy_answer"].get("citations") or []))}}
            self.p["debate"] = {"positions": positions, "rule": rule, "outcome": "resolved (stitched together from both positions)"}
            self._finish(stitched)
            return
        why = "equal support" if eligible["A"] else "no position passed compliance"
        self.p["debate"] = {"positions": positions, "rule": rule, "outcome": f"unresolved: {why} — no answer is produced"}
        self.stop("incomplete", f"debate unresolved: {why} (reported, not fabricated)")

    def _flow_market(self) -> None:
        strategies = ("routed-bm25", "unrouted-bm25")
        bids, outs = [], {}
        calibration = self._calibration(strategies)
        for s in strategies:
            self.delegate("retrieval", f"bid for the request with strategy {s}", "market pattern")
            out = self.retrieve(s)
            outs[s] = out
            top = out["evidence"][0]["score"] if out["evidence"] else 0.0
            confidence = NOMINAL_CONFIDENCE[s] if s == "unrouted-bm25" else round(min(0.9, top / (top + 2.0)) if top else 0.0, 3)
            cost = sum(count_tokens(e["text"]) for e in out["evidence"])
            bids.append({"strategy": s, "self_reported_confidence": confidence, "calibration_factor": calibration[s]["factor"], "calibrated_score": round(confidence * calibration[s]["factor"], 3), "cost_tokens": cost})
            self.handoff("retrieval", "supervisor", {"bid": bids[-1]}, contract="bid {confidence, cost}", errors=[], consumed=True)
        rule = self.ctx.rules["market_award"]
        if self.on("MA-07.uncalibrated_confidence"):
            winner = max(bids, key=lambda b: b["self_reported_confidence"])
            how = "highest raw self-reported confidence (calibration ignored)"
        else:
            winner = sorted(bids, key=lambda b: (-b["calibrated_score"], b["cost_tokens"]))[0]
            how = "highest calibrated score; ties to the lower cost"
        self.p["market"] = {"bids": bids, "rule": rule["text"], "rule_dated": rule.get("dated"), "award": winner["strategy"], "how": how, "calibration": calibration}
        self.log("supervisor", "award", winner=winner["strategy"], how=how)
        evidence = outs[winner["strategy"]]["evidence"]
        self.handoff("supervisor", "drafting", {"evidence": evidence}, contract="evidence: [{chunk_id, policy_id, text}]", errors=self.evidence_contract({"evidence": evidence}), consumed=True)
        self._finish(self._draft_and_check(evidence))

    def _calibration(self, strategies) -> dict[str, dict[str, Any]]:
        """Measured on the labelled retrieval set: observed hit@3 divided by the confidence
        the strategy typically claims. An over-claiming strategy gets a factor below 1."""
        from app.genai import corpus as corpus_store

        out = {}
        evalset = corpus_store.retrieval_eval_set()["questions"]
        for s in strategies:
            hits = 0
            for q in evalset:
                route = query.route(q["question"], self.ctx)
                if s == "unrouted-bm25":
                    route = query.Route(route.original, route.normalized, "general", None, retrieval_query=route.retrieval_query)
                found = retrieval.retrieve(self.db, self.ctx, route, top_k=3)
                hits += int(any(c.chunk.chunk_id in q["gold"] for c in found.selected))
            observed = hits / len(evalset)
            claimed = NOMINAL_CONFIDENCE[s]
            out[s] = {"observed_hit_at_3": round(observed, 3), "typical_claimed_confidence": claimed, "factor": round(observed / claimed, 3)}
        return out

    # ---------------------------------------------------------------- results

    def _roster_check(self) -> list[dict[str, Any]]:
        appeared = {e["agent"] for e in self.p["log"]}
        appeared |= {d["selected"] for d in self.p["delegations"]}
        rows = []
        for r in ROSTER:
            seen = any(a == r["agent"] or a.startswith(r["agent"] + "-") for a in appeared)
            expected = r["agent"] != "recovery" or self.pattern == "hierarchical"
            rows.append({"agent": r["agent"], "expected": expected, "appears_in_log": seen, "finding": "expected but never scheduled" if expected and not seen else None})
        return rows

    def _ledger(self) -> dict[str, Any]:
        entries = list(self.db.execute(select(AuditEntry).where(AuditEntry.request_id == self.request_id).order_by(AuditEntry.audit_id)).scalars())
        cases = [e.entity_id for e in entries if e.action == "case.open"]
        return {
            "audit": [{"audit_id": e.audit_id, "action": e.action, "entity_id": e.entity_id} for e in entries],
            "cases_created": [{"case_id": c, "transfer_id": (self.db.get(Case, c).transfer_id if self.db.get(Case, c) else None), "notes": (self.db.get(Case, c).notes if self.db.get(Case, c) else None)} for c in cases],
        }


def _strip(payload: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
    gaps = []
    if ctx.active("MA-14.strip_attribution"):
        for e in payload["log"]:
            e.pop("agent", None)
        for h in payload["handoffs"]:
            h.pop("from", None)
        gaps.append("producing-agent attribution not recorded (MA-14.strip_attribution)")
    if ctx.active("MA-14.strip_provenance"):
        for c in payload["claims"]:
            c.pop("origin_agent", None)
            c.pop("evidence", None)
            c.pop("hops", None)
        gaps.append("claim provenance not recorded (MA-14.strip_provenance)")
    payload["instrumentation_gaps"] = gaps
    return payload


def start(db: Session, user: SessionUser, goal: str, *, pattern: str, request_id: str, mode: str, ctx: RunContext | None = None, label: str | None = None) -> RunRecord:
    goal = (goal or "").strip()
    if not goal:
        raise ServiceError("GOAL_REQUIRED", "A goal is required.", status_code=422)
    if pattern not in PATTERNS:
        raise ServiceError("UNKNOWN_PATTERN", f"Pattern must be one of {', '.join(PATTERNS)}.", status_code=422)
    ctx = ctx or build_context(db, user)
    run_id = pipeline.next_run_id(db)
    coordinator = Coordinator(db, user, ctx, goal, pattern, request_id)
    with metering.scope(user_id=user.user_id, request_id=request_id, run_id=run_id, purpose="multi"):
        payload = _strip(coordinator.run(), ctx)
    if label:
        payload["trace_label"] = label
    record = RunRecord(run_id=run_id, request_id=request_id, mode=mode, created_at=clock.now(), payload=payload, user_id=user.user_id, kind="multi")
    db.add(record)
    db.commit()
    return record


# ------------------------------------------------------------------ trace pack

TRACE_PACK: tuple[tuple[str, str, tuple[str, ...], dict[str, Any]], ...] = (
    ("healthy", "sequential", (), {}),
    ("deadlock", "sequential", ("MA-08.mutual_wait",), {}),
    ("oscillation", "sequential", ("MA-09.oscillate",), {}),
    ("starvation", "sequential", ("MA-10.compliance_unscheduled",), {}),
    ("cascading hallucination", "hierarchical", ("MA-11.seed_unsupported_claim", "MA-11.no_reverification"), {}),
    ("token blow-up", "sequential", ("MA-12.forward_transcripts",), {"handoff_budget_tokens": 1500}),
)


def build_trace_pack(db: Session, user: SessionUser, *, request_id: str, mode: str, goal: str) -> str:
    """Six recorded traces for MA-13, labelled A–F in a shuffled order. The key is
    stored with the pack and shown only to team leads (trainers)."""
    with metering.scope(user_id=user.user_id, request_id=request_id, purpose="tracepack"):
        return _build_trace_pack(db, user, request_id=request_id, mode=mode, goal=goal)


def _build_trace_pack(db: Session, user: SessionUser, *, request_id: str, mode: str, goal: str) -> str:
    base = build_context(db, user)
    order = list(TRACE_PACK)
    rng = secrets.SystemRandom()
    rng.shuffle(order)
    key = []
    for letter, (signature, pattern, faults, overrides) in zip("ABCDEF", order):
        ctx = copy.copy(base)
        ctx.faults = frozenset(faults)
        ctx.profile = {**base.profile, **overrides}
        record = start(db, user, goal, pattern=pattern, request_id=f"{request_id}-{letter}", mode=mode, ctx=ctx, label=f"Trace {letter}")
        key.append({"label": f"Trace {letter}", "run_id": record.run_id, "signature": signature, "pattern": pattern})
    pack_id = pipeline.next_run_id(db)
    db.add(RunRecord(run_id=pack_id, request_id=request_id, mode=mode, created_at=clock.now(), user_id=user.user_id, kind="trace-pack", payload={"kind": "trace-pack", "goal": goal, "traces": [{"label": k["label"], "run_id": k["run_id"]} for k in key], "key": key, "principal": user.user_id}))
    db.commit()
    return pack_id
