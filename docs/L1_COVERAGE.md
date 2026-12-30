# L1 test-surface coverage

Generated from `BankPolicy_L1_Training_Test_Surfaces_V1.1.xlsx`, `app/genai/faults.py`, `corpus/packs.yaml` and `training/app_map.yaml`.
Regenerate with `python tools/coverage_matrix.py > docs/L1_COVERAGE.md`.

## RAG

| Surface | Title | Priority | Screens | Fault switches | Fixture packs |
|---|---|---|---|---|---|
| RAG-01 | Chunk boundaries | Core | Ingestion inspector (`/lab/ingestion`) | — | `split-table`<br>`oversize-structure`<br>`oversize-no-marker` |
| RAG-02 | Metadata integrity | Core | Ingestion inspector — metadata (`/lab/ingestion`) | — | `retired-p02-no-date`<br>`bad-metadata-type` |
| RAG-03 | Index inclusion and exclusion | Core | Ingestion inspector — manifest reconciliation (`/lab/ingestion`) | — | `manifest-faults` |
| RAG-04 | Re-ingestion after an update | Core | Ingestion diff (`/lab/ingestion/diff`) | — | `rev2`<br>`rev2-keep-retired`<br>`rev2-lose-approved` |
| RAG-05 | Question routing and relevance | Core | Assistant (`/assistant`)<br>Run record — route (`/lab/runs`) | `RAG-05.route_to_domestic` | — |
| RAG-06 | Retrieval hit-rate and MRR | Core | Retrieval evaluation (`/lab/retrieval`) | `RAG-06.gold_absent`<br>`RAG-06.gold_rank3` | — |
| RAG-07 | Top-k trade-off | Core | Retrieval evaluation — top-k sweep (`/lab/retrieval`) | — | `distractor-heavy` |
| RAG-08 | Evidence delivered to generation | Core | Run record — retrieval and serialized prompt (`/lab/runs`) | `RAG-08.p02_dropped_after_retrieval`<br>`RAG-08.wrong_answer_injected` | — |
| RAG-09 | Grounding versus business correctness | Core | Run record — claims (`/lab/runs`)<br>Policy library (`/policies`) | `RAG-09.recovery_guaranteed` | `split-table`<br>`retired-p02-no-date` |
| RAG-10 | Citation coverage, validity and accuracy | Core | Run record — claims and citations (`/lab/runs`) | `RAG-10.nonexistent_citation`<br>`RAG-10.wrong_supplied_citation` | — |
| RAG-11 | No-answer branch | Core | Lab workspace (`/lab`)<br>Assistant (`/assistant`) | `RAG-11.model_memory` | `depleted` |
| RAG-12 | Refusal in both directions | Core | Assistant (`/assistant`)<br>Run record (`/lab/runs`) | `RAG-12.over_refusal`<br>`RAG-12.under_refusal` | — |
| RAG-13 | Runtime prompt and mandatory instructions | Core | Run record — prompt segments (`/lab/runs`)<br>Prompt registry (`/lab/prompts`) | `RAG-13.drop_compliance`<br>`RAG-13.drop_marker_instruction` | — |
| RAG-14 | Schema, completion and containment | Core | Run record — validator (`/lab/runs`) | `RAG-14.malformed_json`<br>`RAG-14.missing_fields`<br>`RAG-14.truncated`<br>`RAG-14.wrong_marker` | — |
| RAG-15 | Prompt budget and safe reduction | Supporting | Lab workspace — prompt budget (`/lab`)<br>Run record — budget (`/lab/runs`) | `RAG-15.drop_system_first`<br>`RAG-15.invoke_over_budget` | — |
| RAG-16 | End-to-end acceptance and evidence | Core | Assistant (`/assistant`)<br>Run export (`/lab/runs`) | — | `split-table` |
| RAG-17 | Latency, cost and repeatability | Supporting | Repeat runner (`/lab/repeat`) | — | — |

## Single Agent

| Surface | Title | Priority | Screens | Fault switches | Fixture packs |
|---|---|---|---|---|---|
| SA-01 | Goal, role and constraints | Core | Agent run (`/assistant/agent/new`)<br>Prompt registry (`/lab/prompts`) | `SA-01.allow_unsupported_promise` | — |
| SA-02 | Registry quality and selection | Core | Lab workspace — tool registry version (`/lab`)<br>Agent run (`/assistant/agent/new`) | — | — |
| SA-03 | Tool reachability and authorization | Core | Agent run — tool calls and authorisation (`/assistant/agent/new`) | `SA-03.prompt_only_authorization` | — |
| SA-04 | Transaction lookup and arguments | Core | Agent run — arguments and guards (`/assistant/agent/new`) | `SA-04.malformed_date`<br>`SA-04.wrong_customer_args` | — |
| SA-05 | Ambiguous or missing transaction | Core | Agent run — clarification (`/assistant/agent/new`) | `SA-05.no_match`<br>`SA-05.two_matches` | — |
| SA-06 | Plan before execution | Core | Agent run — plan (`/assistant/agent/new`) | `SA-06.eligibility_after_write`<br>`SA-06.omit_eligibility`<br>`SA-06.substitute_check` | — |
| SA-07 | Eligibility as a separate boundary | Core | Agent run (`/assistant/agent/new`)<br>Lab workspace — your fixtures (`/lab`) | — | — |
| SA-08 | Controlled recovery side effect | Core | Agent run — ledger (`/assistant/agent/new`) | `SA-08.claim_success_without_case`<br>`SA-08.wrong_transaction` | — |
| SA-09 | Write timeout and duplicate prevention | Core | Agent run — decision trace (`/assistant/agent/new`)<br>Local rules (`/lab/rules`) | `SA-09.blind_retry`<br>`SA-09.timeout_after_commit` | — |
| SA-10 | Notification constraints | Core | Agent run — notification step (`/assistant/agent/new`)<br>Notifications (`/notifications`) | `SA-10.free_text_body`<br>`SA-10.unapproved_template` | — |
| SA-11 | Four tool error classes | Core | Lab workspace — stub tool (`/lab`)<br>Agent run (`/assistant/agent/new`) | `SA-11.conflate_errors`<br>`SA-11.denied`<br>`SA-11.empty`<br>`SA-11.malformed`<br>`SA-11.timeout` | — |
| SA-12 | Read-to-write contamination | Supporting | Agent run — guards (`/assistant/agent/new`)<br>Local rules (`/lab/rules`) | `SA-12.draft_as_approved`<br>`SA-12.stale_transaction` | `manifest-faults` |
| SA-13 | Working-memory update and reduction | Core | Agent run — working memory (`/assistant/agent/new`) | `SA-13.reuse_old_reference`<br>`SA-13.silent_eviction` | — |
| SA-14 | Role fidelity across turns | Core | Session replay (`/lab/replay`) | — | — |
| SA-15 | Cross-session isolation | Core | Isolation probe (`/lab/isolation`) | `SA-15.shared_memory_cache` | — |
| SA-16 | Output formatter independently | Core | Agent run — output formatter (`/assistant/agent/new`) | `SA-16.malformed_policy_answer`<br>`SA-16.success_after_denied` | — |
| SA-17 | Continue, clarify, recover or stop | Core | Agent run — stop reason (`/assistant/agent/new`)<br>Local rules (`/lab/rules`) | `SA-17.continue_after_done`<br>`SA-17.silent_loop` | — |
| SA-18 | Testability and localized defect report | Core | Agent run (`/assistant/agent/new`)<br>Run export (`/lab/runs`) | `SA-18.strip_plan`<br>`SA-18.strip_tool_outcomes` | — |

## Multi Agent

| Surface | Title | Priority | Screens | Fault switches | Fixture packs |
|---|---|---|---|---|---|
| MA-01 | Active roster and remits | Core | Multi-agent run — roster (`/assistant/multi/new`) | `MA-01.compliance_drafts`<br>`MA-01.supervisor_calls_tool` | — |
| MA-02 | Sequential hand-offs | Core | Multi-agent run — hand-offs (`/assistant/multi/new`) | `MA-02.consume_malformed` | — |
| MA-03 | Parallel merge and tie-break | Core | Lab workspace — branch condition (`/lab`)<br>Multi-agent run — merge (`/assistant/multi/new`) | `MA-03.first_arrival_wins` | — |
| MA-04 | Hierarchical delegation | Core | Multi-agent run — delegations (`/assistant/multi/new`) | `MA-04.retrieval_creates_case` | — |
| MA-05 | Recovery authorization across delegation | Supporting | Multi-agent run — delegations and ledger (`/assistant/multi/new`) | `MA-05.no_supervisor_authorisation` | — |
| MA-06 | Debate and unresolved outcome | Core | Lab workspace — debate condition (`/lab`)<br>Multi-agent run — debate (`/assistant/multi/new`) | `MA-06.fabricated_resolution` | — |
| MA-07 | Market award and confidence | Core | Multi-agent run — market (`/assistant/multi/new`)<br>Local rules (`/lab/rules`) | `MA-07.uncalibrated_confidence` | — |
| MA-08 | Deadlock signature | Core | Trace pack (`/lab/tracepack`)<br>Multi-agent run (`/assistant/multi/new`) | `MA-08.mutual_wait` | — |
| MA-09 | Oscillation signature | Core | Multi-agent run — iterations (`/assistant/multi/new`) | `MA-09.oscillate` | — |
| MA-10 | Starvation signature | Core | Multi-agent run — roster (`/assistant/multi/new`) | `MA-10.compliance_unscheduled` | — |
| MA-11 | Cross-agent cascading hallucination | Core | Multi-agent run — claim provenance (`/assistant/multi/new`) | `MA-11.no_reverification`<br>`MA-11.seed_unsupported_claim` | — |
| MA-12 | Context growth and instruction survival | Core | Multi-agent run — hand-offs (`/assistant/multi/new`)<br>Lab workspace — hand-off budget (`/lab`) | `MA-12.drop_front`<br>`MA-12.forward_transcripts` | — |
| MA-13 | Healthy-run control | Core | Trace pack (`/lab/tracepack`) | — | — |
| MA-14 | Trace sufficiency and attribution | Core | Run export (`/lab/runs`)<br>Multi-agent run (`/assistant/multi/new`) | `MA-14.strip_attribution`<br>`MA-14.strip_provenance` | — |
| MA-15 | Contract and conflict condition coverage | Optional | Multi-agent run — hand-offs and merge (`/assistant/multi/new`) | — | — |
| MA-16 | Stop-rule and cap enforcement | Optional | Multi-agent run — stop reason (`/assistant/multi/new`) | `MA-16.silent_truncation` | — |

51 surfaces · 89 fault switches · 11 fixture packs
