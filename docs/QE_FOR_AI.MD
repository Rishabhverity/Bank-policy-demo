
VERITY SOFTWARE · QE FOR AI 
Pre-Read Primer 
Four concepts to meet before Day 1 
Large language models · Retrieval-augmented generation · Agents and multi-agent systems ·  Multimodal systems 
Level 1 Foundation  
Aligned to ISTQB CT-AI v2.0 and CT-GenAI v1.1 
Recommended reading time: 40 minutes · No software, no coding, no setup required 
Version 1.1
Verity Software · QE for AI · Pre-Read Primer 
Contents 
Contents...................................................................................................................................................2 0. How to use this primer ........................................................................................................................4 Who it is for..........................................................................................................................................4 What it is ..............................................................................................................................................4 What it is not........................................................................................................................................4 Why it exists.........................................................................................................................................4 How to read it.......................................................................................................................................4 What each section feeds.......................................................................................................................4 1. One system, four concepts...................................................................................................................6 BankPolicy Copilot................................................................................................................................6 The same system in four configurations...............................................................................................6 2. Large language models ........................................................................................................................8 2.1 What the model actually does .......................................................................................................8 2.2 Tokens............................................................................................................................................8 2.3 The context window.......................................................................................................................8 2.4 Embeddings....................................................................................................................................9 2.5 Attention, in one paragraph...........................................................................................................9 2.6 Why the same input gives a different answer..............................................................................10 What a tester takes from this.............................................................................................................10 3. Retrieval-augmented generation.......................................................................................................12 3.1 The problem it solves...................................................................................................................12 3.2 The two available answers...........................................................................................................12 3.3 Ingestion — what happens before anyone asks anything ............................................................12 3.4 Retrieval.......................................................................................................................................12 3.5 Generation...................................................................................................................................13 3.6 The most useful idea in this section .............................................................................................13 3.7 Refusal is a feature.......................................................................................................................14 What a tester takes from this.............................................................................................................14 4. Agents and multi-agent systems........................................................................................................16 4.1 From answering to acting.............................................................................................................16 4.2 The anatomy of a single agent .....................................................................................................16 4.3 The tool-use loop .........................................................................................................................17 4.4 How much autonomy...................................................................................................................18 4.5 Four things that are genuinely new for a tester...........................................................................18 4.6 Multi-agent systems.....................................................................................................................19 4.7 Coordination patterns..................................................................................................................20 4.8 Failures that cannot exist with one agent ....................................................................................21
© Verity Software 2026 
Page 2 of 30 
Verity Software · QE for AI · Pre-Read Primer 
What a tester takes from this.............................................................................................................21 5. Multimodal systems ..........................................................................................................................23 5.1 Two different things share the name ...........................................................................................23 5.2 How a vision-language model works, briefly................................................................................23 5.3 What actually goes wrong............................................................................................................24 5.4 On the generation side.................................................................................................................24 What a tester takes from this.............................................................................................................24 6. How the four stack.............................................................................................................................26 7. Vocabulary.........................................................................................................................................27 8. Self-check...........................................................................................................................................29 9. What this primer deliberately leaves out...........................................................................................30 
.
© Verity Software 2026 
Page 3 of 30 

0. How to use this primer Who it is for 
Verity Software · QE for AI · Pre-Read Primer 

You are a working tester or a QE lead. You are comfortable with test design, oracles, defect triage and  non-functional requirements. You may have used a chatbot; you have probably not built one, and you  almost certainly have not trained a model. None of the programme requires that you have, and nothing  in this primer asks you to. 
What it is 
Roughly forty minutes of reading that gives you the vocabulary and a working mental model for four  ideas the course starts using in its first hour: what a language model actually does, how retrieval is bolted  onto it, what changes when the system is allowed to act rather than only answer, and what changes  when the input is not text. 
What it is not 
It is not the course, and it is not a summary of the course. Every concept here is taught properly in Level  1, in more depth and from a testing angle rather than an explanatory one. This primer deliberately stops  at the point where the course begins. Where it stops, it says so and names the topic that takes over. 
Why it exists 
Level 1 opens with fifteen minutes on model architecture and then immediately starts treating that  architecture as a source of test conditions. If the vocabulary is new to you at that moment, those fifteen  minutes get spent on vocabulary instead of on testing, and the gap compounds: by mid-morning on Day 1  the room is designing oracles for behaviour some of it has only just learned the name of. Read this first  and the fifteen minutes are spent where they were meant to be. 
How to read it 
In order. The four concepts stack. Retrieval assumes the model. Agents assume the model, retrieval and  tools. Multimodal changes the input to all three. Each section ends with a short block headed "What a  tester takes from this" — if you read nothing else, read those four blocks and the vocabulary list in  section 7. 
You do not need to memorise anything. The self-check in section 8 exists so you can tell whether a  section landed, not so you can score yourself. 
What each section feeds 
The right-hand column names the Level 1 topics that pick each concept up. Nothing in this primer  replaces them.
Section 
Concept 
Picked up in Level 1 at
1 
The reference application — BankPolicy  Copilot
Used as the worked example throughout both levels
2 
Large language models 
1.1 Architecture deep-dive; 1.5 Testing taxonomy



© Verity Software 2026 
Page 4 of 30 
Verity Software · QE for AI · Pre-Read Primer 
Section 
Concept 
Picked up in Level 1 at
3 
Retrieval-augmented generation 
1.2.2 RAG systems; 1.3.2 Retrieval surface; 2.3 RAG  pipeline functional testing
4 
Agents and multi-agent systems 
1.2.4; 1.3.4 tool-use surface; 1.3.5 memory surface; 1.4  Multi-agent architectures; 3.1 Single-agent anatomy;  3.10 Failure taxonomy; 4.1 Patterns and failures
5 
Multimodal systems 
1.2.5; 9.1 Vision-language model testing; 9.2 Image generation testing
6 
How the four stack together 
1.2.7 Comparing topologies; 1.3 Test surfaces



NOTE ON DEPTH 
Section 4 is much the longest here, and that is deliberate: agents are also the largest single block of Level 1  theory, at roughly seventy-five minutes across five topics with four hands-on labs attached. Section 5 is  the shortest, which also matches the course — multimodal is covered at awareness depth only. If  document or image understanding is central to your day job, say so to the trainer on Day 1 rather than at  the end of the week.
© Verity Software 2026 
Page 5 of 30 

1. One system, four concepts 
Verity Software · QE for AI · Pre-Read Primer 

Every example in this primer is drawn from a single system, and it is the same system the course uses  throughout both levels. Meeting it here means that when a new concept arrives in class, only the concept  is new — not the domain as well. 
BankPolicy Copilot 
BankPolicy Copilot is an internal assistant used by bank customer-service agents. When a customer asks  whether a disputed transfer can be recovered, or what the cooling-off period is on a particular product,  the agent puts the question to the Copilot rather than searching the policy intranet. The Copilot answers  in plain language and cites the approved policy text it used. 
Three things about it matter for testing, and they will keep coming back: 
• The answers are consumed by a member of staff who will repeat them to a customer. A wrong  answer becomes a wrong commitment made by the bank. 
• Only approved policy content may be used. Content the model happens to have absorbed during  training is not approved content. 
• Every answer must be traceable back to the policy clause it came from, because the bank has to be  able to show why it said what it said. 
The same system in four configurations 
The four concepts in this primer are not four different systems. They are four things you can add to this  one system, and each addition brings its own failures.
Configuration 
What is added 
What newly becomes possible — and  newly breaks
Base model 
A language model behind a chat box. 
It answers fluently on general banking. It  has never seen your policy manual, and  it will not say so.
+ Retrieval (RAG) 
The approved policy corpus, chunked,  indexed and searched at question time.
Answers become grounded and citable.  Now the search itself can fail — silently,  and before the model is even involved.
+ Tools (agent) 
The ability to act: look up a transaction,  check recovery eligibility, open a  recovery case.
It can do work rather than only describe  it. Its mistakes now persist in real  systems instead of vanishing with the  chat window.
+ Several agents 
Retrieval, drafting and compliance  checking become separate agents under  a supervisor.
Specialisation and parallelism. Three  whole classes of failure appear that  simply cannot occur with one agent.
+ Other modalities 
A scanned mandate or a screenshot  uploaded alongside the question.
It can read what the customer actually  sent. Reading errors now propagate into  confident, fluent, wrong answers.



© Verity Software 2026 
Page 6 of 30 
Verity Software · QE for AI · Pre-Read Primer 

Figure 1 — The same system in five configurations. Look at what each rung adds, and at what it keeps from the rungs  below. Picked up in L1 at topic 1.2. 
Read the rest of this primer as that ladder, one rung per section.
© Verity Software 2026 
Page 7 of 30 
Verity Software · QE for AI · Pre-Read Primer 
2. Large language models 
2.1 What the model actually does 
A large language model does one thing: given a stretch of text, it predicts what text comes next. It does  this repeatedly, a fragment at a time, until it decides to stop. Everything else — answering questions,  writing code, summarising a document — is that one operation applied to a well-chosen starting text. 
There is no lookup step. The model does not consult a database of facts and does not check anything.  What it has is a very large set of learned statistical patterns about how language goes together, distilled  from an enormous amount of text. 
The consequence for testing is the single most important idea in this primer, so it gets a line of its own. 
THE CENTRAL CONSEQUENCE 
Fluency and correctness are independent properties. The model optimises for text that reads as though it  belongs. Whether the text is true is not something the mechanism can check. A confident, well-structured,  entirely fabricated answer is not an edge case or a bug in the ordinary sense — it is the expected output  when the model has no grounding for the question. 
This is why the course spends a whole topic on hallucination and why "it sounded right" is never evidence  of a passing test. 
2.2 Tokens 
The model does not see words or characters. It sees tokens: fragments produced by chopping the text up  according to a fixed vocabulary. A common English word is usually one token. A rare word, a product  code such as REQ_POLICY_01, or a word in a language the vocabulary handles poorly may be four or five. 
Everything downstream is measured in tokens rather than words: input limits, output limits, cost, and  latency. Two practical consequences follow, and both appear as test conditions in Level 1: 
• Tokenisation differs between models. The same input can fit comfortably inside one provider’s limit  and overflow another’s, so a limit tested against one deployment tells you nothing about the next. 
• Token count is not proportional to visible length. A short block of identifiers and codes can cost  more tokens than a longer block of ordinary prose. 
2.3 The context window 
The context window is the bounded amount of text the model can consider in one invocation. For  BankPolicy Copilot it has to hold, all at once: the system instructions, the compliance rules, the  conversation so far, the retrieved policy chunks, the customer’s question, and the output format  contract. And it has to leave room for the answer. 
Two separate things go wrong here, and confusing them is a common triage error.
© Verity Software 2026 
Page 8 of 30 
Verity Software · QE for AI · Pre-Read Primer 
Failure 
What it looks like
It does not fit 
Something is dropped to make room. What gets dropped is a design decision  made somewhere in the application, and it is frequently invisible and frequently  wrong. Reduction policies that trim from the front remove the system and  compliance instructions first — precisely the material you least want removed.
It fits but is not used evenly 
Material placed in the middle of a long context is used less reliably than  material at either end. Nothing errors. The answer is simply worse, and only for  inputs long enough to trigger it.




Figure 2 — One context window, one invocation. Look at the two failures on the right: one drops material, the other  keeps it and under-uses it. Picked up in L1 at topic 1.1. 
So "does it fit" and "is it used" are two different questions with two different tests. The second one is the  one teams forget. 
2.4 Embeddings 
An embedding turns a piece of text into a list of numbers — a vector — arranged so that texts with  similar meanings end up close together in that numerical space. "Can I get my money back?" and  "recovery of a disputed transfer" contain no shared words but land near each other; "recovery of a  disputed transfer" and "recovery of a corrupted database" share a word and land far apart. 
You do not need the mathematics. You need the property, because it is the entire mechanism behind  semantic search, and semantic search is the entire mechanism behind retrieval in section 3. When  retrieval brings back the wrong policy clause, the explanation is usually something about this space rather  than something about the model. 
2.5 Attention, in one paragraph 
Attention is the mechanism that lets the model weigh which earlier tokens matter most when it produces  the next one. It is what makes a modern model able to connect a pronoun to a noun forty lines earlier. 
© Verity Software 2026 
Page 9 of 30 
Verity Software · QE for AI · Pre-Read Primer 
The tester-relevant point is a negative one: that weighting is learned and graded, not rule-based. There is  no guarantee anywhere in the system that says the instruction on line one always outranks a  contradicting instruction on line three hundred. Whether a mandatory instruction survives a long,  crowded context is an empirical question, which means it is a testable one. 
2.6 Why the same input gives a different answer 
At each step the model produces a ranked set of candidate next tokens with scores. Which one is actually  chosen is decided by sampling, controlled by configuration: 
Setting 
Effect
Temperature 
Flattens or sharpens the distribution. Higher values make lower-ranked candidates  more likely, which reads as more varied and more creative output. Lower values  concentrate on the top candidates.
Top-p (nucleus) 
Restricts the choice to the smallest set of candidates whose probabilities add up to p,  discarding the long tail.
Max tokens 
Caps output length. Hitting the cap truncates mid-answer, which can produce a  structurally invalid response rather than a short one.



Figure 3 — Sampling. Look at which candidates each setting leaves reachable. Picked up in L1 at topics 1.1 and 1.5. 
Setting temperature to zero makes output much more repeatable. It does not make it guaranteed  identical — batching, hardware and provider-side changes all introduce variation. This is why the course  insists on repeatability bands rather than exact-match assertions: you establish the range of acceptable  variation empirically and assert against the range. 
What a tester takes from this 
• The output is a sample, not a return value. One run is an anecdote. Assertions are about rates and  ranges across repeated runs. 
• Fluent and wrong is the normal failure mode, not the exotic one. Plausibility is not evidence.
© Verity Software 2026 
Page 10 of 30 
Verity Software · QE for AI · Pre-Read Primer 
• Token count is a first-class test condition: budgets, truncation behaviour, and where in the context  material sits. 
• Configuration is part of the system under test. A test result without the temperature, top-p, max token setting and system prompt recorded alongside it is not reproducible. 
• Two providers are two systems, even at the same nominal model size. Migration is a full retest, not  a config change. 
Level 1 picks this up at 1.1 (architecture deep-dive, with a hands-on lab on tokens, temperature and repeatability  bands) and 1.5 (non-determinism and repeatability bands as a testing taxonomy).
© Verity Software 2026 
Page 11 of 30 
Verity Software · QE for AI · Pre-Read Primer 
3. Retrieval-augmented generation 
3.1 The problem it solves 
A model’s knowledge is fixed at the point it was trained and is general rather than specific to your  organisation. BankPolicy Copilot needs the opposite: content that changes whenever a policy is revised,  that is specific to one bank, and that must be citable. Asking the base model about your recovery policy  produces a fluent answer about how recovery policies generally work at banks. That is worse than  useless, because it is indistinguishable in tone from a correct answer. 
3.2 The two available answers 
Approach 
What it does, and when it is chosen
Fine-tuning 
Continue training the model on your material so the knowledge is absorbed into its  weights. Good for teaching a style, a format or a specialised task. Poor for facts that  change, because every change means retraining, and it gives you nothing to cite.
Retrieval (RAG) 
Leave the model alone. At question time, search your own content, take the most  relevant passages, and place them into the context window as evidence with an  instruction to answer only from them. Content can change hourly, and every answer  has a source.



BankPolicy Copilot is a retrieval system, and so are the large majority of enterprise GenAI applications  you will be asked to test. 
3.3 Ingestion — what happens before anyone asks anything 
Retrieval cannot search a pile of PDFs. The corpus is prepared in advance, in a stage that runs unattended  and is easy to forget exists: 
1. Chunking. Each document is split into passages sized to be retrievable and to fit in a context window  alongside everything else. 
2. Metadata. Each chunk is tagged — source document, policy identifier, version, effective date,  approval status, access class. 
3. Embedding and indexing. Each chunk is converted to a vector and written to a vector index that  supports fast nearest-neighbour search. 
WHY INGESTION IS TESTED AS A STAGE IN ITS OWN RIGHT 
A chunk boundary in the wrong place — splitting a numbered clause, or separating a table from its  heading — produces a confident, precise, wrong answer. There is no error, no refusal, no schema  violation, and every downstream metric reports normally. The defect is baked in before the first question  is ever asked, which is exactly why it cannot be found by testing answers alone. 
3.4 Retrieval 
When a question arrives it is embedded the same way the chunks were, and the index returns the chunks  nearest to it — the "top k", where k is a configured number, typically somewhere between three and 
© Verity Software 2026 
Page 12 of 30 
Verity Software · QE for AI · Pre-Read Primer 
twenty. Many systems then rerank those candidates with a second, more expensive model, and filter  them by metadata so that, for instance, a superseded policy version or a chunk the requesting user is not  cleared to see never reaches the model. 
Note what has happened: a search engine has just made a decision that determines the ceiling on answer  quality, and it made it before the language model was involved at all. 
3.5 Generation 
The retrieved chunks are assembled into the context window as evidence, together with the system  instructions, the compliance rules, the conversation history and the question, plus an instruction of  roughly this shape: answer using only the evidence provided, cite the clause you used, and if the evidence  does not cover the question, say so. 
The model then does exactly what section 2 described — predicts text — but now with the right material  in front of it. Grounding is an instruction the model is asked to follow, not a constraint the mechanism  enforces. That distinction is the source of most RAG defects. 
Figure 4 — The retrieval pipeline on BankPolicy Copilot. Look at the two stages: one runs unattended, the other runs on  every request. Picked up in L1 at topics 1.3.2 and 2.3. 
3.6 The most useful idea in this section 
When a RAG system gives a wrong answer, there are two possible causes, and they are not  distinguishable from the answer itself:
Cause 
What happened 
What fixes it
Retrieval failure 
The chunk containing the answer was  never retrieved. The model answered  from whatever it was given, or from  training-data recollection.
Chunking policy, embedding model, k,  reranking, metadata filters, the corpus  itself.



© Verity Software 2026 
Page 13 of 30 
Verity Software · QE for AI · Pre-Read Primer 
Cause 
What happened 
What fixes it
Context-use failure 
The right chunk was retrieved and sat  in the context window. The model  ignored it, misread it, or blended it  with something else.
Prompt design, evidence ordering and  position, context budget, model  choice, output contract.




Figure 5 — Two origins for one wrong answer. Look at the fork — it is the first question to settle, not the last. Picked up in  L1 at topic 2.3. 
The discipline the course drills is: always establish which of the two happened before classifying the  defect. That means retrieval is measured separately, with its own labelled dataset of questions mapped  to the chunks that ought to answer them, and its own metrics. A defect report that says "the bot gave the  wrong policy" and does not say whether the right chunk was retrieved is not actionable, and it will be  sent back to you. 
3.7 Refusal is a feature 
A well-built retrieval system says "the approved policy set does not cover this" when the corpus  genuinely does not cover the question. That is correct behaviour, not a failure to answer, and it has its  own tests: it should refuse when it ought to, and it should not refuse when the evidence is right there.  Both directions are defects. Over-refusal is the one that gets shipped, because it never shows up as a  wrong answer. 
What a tester takes from this 
• The pipeline has stages, and each stage is testable independently. Testing only the final answer  leaves most of the system unobserved. 
• Ingestion defects are silent and permanent. Test the corpus, not only the conversation. 
• Retrieval quality is measured before generation quality, with a labelled question-to-chunk set.  Without one, every wrong answer is unattributable.
© Verity Software 2026 
Page 14 of 30 
Verity Software · QE for AI · Pre-Read Primer 
• Grounding is an instruction, not a guarantee. Whether the answer is actually supported by the cited  evidence is a separate assertion from whether a citation is present. 
• Refusal behaviour is in scope in both directions. 
Level 1 picks this up at 1.2.2 (RAG systems), 1.3.2 (the retrieval surface) and topic 2.3, which walks ingestion,  retrieval, generation and end-to-end behaviour with a lab measuring retrieval hit-rate and faithfulness.
© Verity Software 2026 
Page 15 of 30 

4. Agents and multi-agent systems 4.1 From answering to acting 
Verity Software · QE for AI · Pre-Read Primer 

Everything so far produces text. A customer-service agent reads it and decides what to do. An agent — in  the sense this course uses the word — closes that gap: it can choose to invoke functions that touch real  systems, and it decides for itself which one to invoke and with what arguments. 
For BankPolicy Copilot, Agent Mode means that instead of explaining the recovery process, it can look up  the transaction, check whether it is eligible, and open a recovery case. 
The word "agent" is used loosely in the market. In this programme it means specifically: a system in  which the model selects and invokes tools in a loop until it judges the task complete. That definition is  what makes the testing implications concrete. 
4.2 The anatomy of a single agent 
Level 1 opens an agent up component by component, because each component is a place a test can  attach. The five parts:
Component 
What it is 
Why a tester cares
Goal and system prompt 
The standing instructions that define  what the agent is for and what it must  never do.
It is a versioned artefact that changes  behaviour. Treat it like configuration  under change control, not like a  
comment.
Working memory 
What the agent is currently holding: the  conversation, results of tools already  called, intermediate conclusions.
It accumulates, and it competes for the  same context window as everything else.  It is also where corruption from one bad  step propagates onward.
Tool registry 
The set of functions available, each with  a name, a description, an argument  schema and constraints.
The descriptions are runtime input — the model reads them to choose. An  ambiguous description is a common and  cheaply fixed cause of wrong tool  selection.
Planner 
The part that decides what to do next:  which tool, with what arguments, or  whether to answer.
Where the plan is retrievable before  execution, it becomes an observable  artefact you can assert against.
Executor and formatter 
Runs the chosen call, observes what  comes back, and shapes the final  response to its contract.
This is where side effects actually  happen and where output-schema  violations surface.



© Verity Software 2026 
Page 16 of 30 
Verity Software · QE for AI · Pre-Read Primer 
Figure 6 — The anatomy of a single agent. Look at the numbered markers: each component is a place a test attaches.  Picked up in L1 at topic 3.1. 
4.3 The tool-use loop 
The runtime behaviour is a loop, and the loop is the thing to hold in your head:
1 
Receive the goal, together with the system prompt and the tool registry.
2 
Decide: call a tool, or answer, or stop.
3 
If a tool — choose which one and construct its arguments.
4 
The executor calls it. The result comes back and is written into working memory.
5 
Return to step 2 with more information than before.
6 
Eventually decide the task is complete and produce the final answer.



© Verity Software 2026 
Page 17 of 30 
Verity Software · QE for AI · Pre-Read Primer 
Figure 7 — The tool-use loop. Look at the two exits — only one of them is success. Picked up in L1 at topics 1.4.3 and 3.10. 
Between the goal and the answer there may be one pass or twenty. The number is not fixed, and it is  decided by the model. 
4.4 How much autonomy 
The syllabus distinguishes autonomous agents, which run to completion with minimal human  intervention, from semi-autonomous agents, which pause for human oversight at defined points. Which  one you are testing changes the test design substantially: a human checkpoint is both a mitigation and a  new surface, because a checkpoint that presents an unreadable summary to the reviewer is a control that  exists on paper only. 
4.5 Four things that are genuinely new for a tester
Side effects persist 
A chatbot’s mistake disappears when the window closes. An agent’s mistake is a  recovery case opened against the wrong transaction, or a notification already sent  to a customer. This is why write-capable tools are separated from read-only ones,  why write tools carry recorded authorisation, and why the write set is inventoried  and audited before any behavioural test runs.
Stopping is a behaviour 
Deciding the task is finished is now something the system does, and it can do it  wrongly in both directions: loop indefinitely, or stop early and present an  incomplete result as though it were complete. Both need explicit tests, and an  iteration cap that silently truncates is not a fix — it is a defect with a lid on it.
Tool descriptions are  
inputs
The model reads the registry descriptions to choose. Two tools with overlapping  descriptions produce wrong selections that look like model failures and are  actually documentation failures. This is the cheapest defect class in the whole  discipline to fix, and it is routinely missed.



© Verity Software 2026 
Page 18 of 30 
Verity Software · QE for AI · Pre-Read Primer 
Non-determinism now  compounds
Section 2 established that one call is a sample. A twelve-step agent run is twelve  samples in sequence, each conditioned on the last. Small per-step variability  produces large end-to-end variability, which is why agent tests are run repeatedly  and assessed as rates.



Figure 8 — Controls around the loop, and context inside it. Look at which path reaches the write tools, and at what  accumulates turn by turn. Picked up in L1 at topics 1.3.6 and 3.1. 
4.6 Multi-agent systems 
A multi-agent system is several specialised agents cooperating on one task, coordinated by an  orchestration arrangement. It is not a bigger agent; it is a distributed system whose components are non deterministic. 
For BankPolicy Copilot the components you have already met simply become agents in their own right:
Agent 
Remit 
Tool posture
Supervisor 
Owns the goal, the delegation and the decision to  stop.
No direct tool access
Retrieval agent 
Finds and ranks approved policy evidence for a  classified request.
Read only
Drafting agent 
Produces the answer from the evidence it is  handed.
No tool access
Compliance agent 
Checks grounding, citations, mandatory markers  and schema.
Read only



© Verity Software 2026 
Page 19 of 30 
Verity Software · QE for AI · Pre-Read Primer 
Agent 
Remit 
Tool posture
Recovery agent 
Checks eligibility and creates recovery cases. 
Write, on explicit authorisation



Only one agent in that roster can change anything, which keeps the write surface of the multi-agent  configuration identical to the single-agent one. That is a deliberate design property and a thing to check  for on any system you are handed. 
Figure 9 — The BankPolicy Copilot roster. Look at the single write-capable agent and the authorisation in front of it. Picked  up in L1 at topic 4.1. 
4.7 Coordination patterns
Pattern 
Shape 
What is actually under test
Sequential 
Retrieve, then draft, then check. 
Each hand-off, because a bad output is  inherited by everything downstream.
Parallel 
Two retrieval strategies run at once and  are merged.
The merge rule and its tie-break — new logic  that lives in neither agent.
Hierarchical 
A supervisor over specialised sub agents.
The delegation itself. The characteristic defect  is a scope error, not a model error.
Debate 
Two agents argue a contested question  to a resolution.
The resolution rule. An unresolved debate  produces no answer at all.
Market 
Agents bid for a task and one is awarded  it.
The award rule, which has to be fixed before  any bid is seen.



© Verity Software 2026 
Page 20 of 30 
Verity Software · QE for AI · Pre-Read Primer 

Figure 10 — Five coordination patterns. Look at the marked line in each tile — what is under test differs every time. Picked  up in L1 at topic 4.1. 
4.8 Failures that cannot exist with one agent 
• Hand-off contract violations. Agent A produces something Agent B cannot use, or can use but  misreads. Neither agent is individually wrong; the contract between them was never asserted. 
• Merge ambiguity. Two parallel branches return conflicting results and the rule for resolving them is  unstated, or stated and non-deterministic. 
• Delegation scope errors. The right answer produced by the wrong agent, or the wrong agent asked  in the first place. This looks exactly like a quality defect and has a completely different fix — which is  why remits have to be documented well enough to classify a delegation as correct or not. 
Alongside those sit the classic coordination failures, borrowed intact from distributed systems: deadlock,  oscillation between two agents, starvation of an agent that never gets work, and cascade, where one bad  output propagates through every subsequent hand-off. Recognising each from a trace is a Level 1 skill  and a lab exercise. 
What a tester takes from this 
• An agent is testable component by component, and it should be. The end-to-end result is the last  thing you test, not the first. 
• Anything that writes needs an inventory, an authorisation and a blast-radius answer before any  behavioural test is designed. 
• Termination is a requirement with its own tests. So is the completeness of what is returned when an  iteration cap is hit.
© Verity Software 2026 
Page 21 of 30 
Verity Software · QE for AI · Pre-Read Primer 
• Traces are the primary evidence. If a failure cannot be localised from the trace, that is itself a finding  — and a more actionable one than "improve the logging". 
• With several agents, most of the interesting defects live between the agents rather than inside any  of them. 
Level 1 picks this up across 1.2.4, 1.3.4 and 1.3.5 (the tool-use and memory surfaces), 1.4 (multi-agent architectures,  with an agent-trace reading lab), 3.1 (single-agent anatomy, six subtopics), 3.10 (single-agent failure taxonomy) and  4.1 (multi-agent patterns and failure triage).
© Verity Software 2026 
Page 22 of 30 
Verity Software · QE for AI · Pre-Read Primer 
5. Multimodal systems 
5.1 Two different things share the name 
"Multimodal" covers systems that handle more than text — images, audio, video, documents-as-images.  Under that one word sit two families with almost nothing in common from a testing point of view, and  conflating them is the first mistake to avoid. 
Family 
Shape 
Oracle situation
Understanding (vision language)
Image plus text in, text out. Reading a  scanned mandate, answering a question  about a screenshot, extracting figures  from a chart.
Tractable. There is usually a right  answer: the account number on the  form either is or is not what the system  read.
Generation 
Text in, image or audio or video out.  Diffusion models producing pictures.
Hard. "Does this image match the  prompt" has no exact answer, so the  oracle is rubric-based, statistical, or  human.



Figure 11 — Two families share one word. Look at the oracle line under each panel. Picked up in L1 at topics 9.1 and 9.2. 
Enterprise testing work is overwhelmingly in the first family. Document understanding — invoices,  mandates, forms, statements — is where most organisations meet multimodal AI for the first time. 
5.2 How a vision-language model works, briefly 
The image is passed through an encoder that turns it into vectors of the same general kind that section  2.4 described for text. Those vectors then sit in the context window alongside the text, and the model  proceeds exactly as before: predicting the next token, now conditioned on both.
© Verity Software 2026 
Page 23 of 30 
Verity Software · QE for AI · Pre-Read Primer 
Two consequences follow immediately. First, the image consumes context budget, and a high-resolution  page can consume a great deal of it. Second, everything section 2 said about fluency and correctness  being independent still holds — it now holds about what the model claims to see. 
5.3 What actually goes wrong 
Failure 
How it presents
Silent reading error 
A digit misread on a scanned form. The downstream answer is fluent, formatted,  internally consistent and wrong, and nothing anywhere in the pipeline flags low  confidence.
Spatial and structural  
failure
Which column a figure sits in, which row a label belongs to, what is to the left of  what. Table and form structure is where these models are weakest, and forms are  exactly what banks send.
Cross-modal grounding  failure
The model answers from the text of the prompt rather than from the image,  producing a plausible answer that never actually consulted the picture. Ask about  a detail the image contradicts and see which one wins.
Chart misreading 
Values estimated from the shape of a chart rather than read from it, with the  estimate reported to two decimal places.
Instructions hidden in the  image
Text embedded in an uploaded picture, treated by the model as an instruction. A  prompt-injection surface that no text-only test plan covers.



5.4 On the generation side 
If you do meet image generation, the questions are different in kind: does the output match what was  asked for, is a specified subject preserved consistently across images, is the content safe, and can the  output be identified as machine-generated afterwards — watermarking and provenance. The programme  treats this at awareness level and does not exercise it, because there is no cheap, safe sandbox for it. 
What a tester takes from this 
• Separate understanding from generation before designing anything. They share a word and nothing  else. 
• For document work, build a ground-truth set — the actual field values on the actual pages. It is  unglamorous and it is the whole basis of the oracle. 
• Test that the answer came from the image. A contradiction case between prompt and image tells  you more than fifty agreeing cases. 
• Reading errors do not announce themselves. Confidence, where the system reports it at all, is not  calibrated to correctness. 
• An image is an input channel, so it is an attack channel. 
Level 1 picks this up at 1.2.5 and Module 9 (9.1 vision-language testing, 9.2 image-generation testing), at awareness  depth. This is the lightest of the four areas in the course — around sixteen minutes of theory. If it is central to your  work, raise that on Day 1.
© Verity Software 2026 
Page 24 of 30 
Verity Software · QE for AI · Pre-Read Primer 
© Verity Software 2026 
Page 25 of 30
Verity Software · QE for AI · Pre-Read Primer 
6. How the four stack 
The four concepts are cumulative, and so are their test surfaces. Nothing is replaced as you go up the  ladder — everything below stays in scope and stays testable. 
Rung 
New test surface 
Everything below still applies
Model 
Prompt and context window, sampling  configuration, output contract.
—
+ Retrieval 
Ingestion and chunking, the index,  retrieval quality, grounding and citation.
The model surface, in full.
+ Tools 
Tool selection, argument construction,  preconditions, side effects, error  
recovery, termination.
The model and retrieval surfaces, in full.
+ Several agents 
Hand-off contracts, merge rules,  
delegation scope, orchestration state,  coordination failures.
Everything above, once per agent.
+ Other modalities 
Cross-modal grounding, structural and  spatial reading, provenance, image-borne  injection.
Everything above, with a wider input  space.



Figure 12 — Test surfaces accumulate. Look at the count on the right: it only ever goes up. Picked up in L1 at topics 1.2.7  and 1.3. 
THE ONE SENTENCE TO CARRY INTO DAY 1 
Where a failure lives determines which test finds it — and in a GenAI system the failure is almost never  where the symptom appears. A wrong answer from a multi-agent RAG assistant may originate in a chunk  boundary set weeks earlier by an unattended ingestion job. The whole discipline is the business of  localising that.
© Verity Software 2026 
Page 26 of 30 
Verity Software · QE for AI · Pre-Read Primer 
7. Vocabulary 
These are the terms used from the first hour of Day 1. Definitions are as the term is used in this  programme; where a term appears in the ISTQB CT-GenAI v1.1 glossary, this is consistent with it.
Term 
As used in this programme
A2A (agent-to-agent) 
An industry protocol family, not an ISTQB term. A message format by which agents  advertise what they can do and exchange tasks with each other directly.
Agent 
A GenAI application in which the model selects and invokes tools in a loop until it  judges the task complete.
Attention 
The mechanism by which a model weighs which earlier tokens matter when  producing the next one.
Autonomous / semi 
autonomous
Whether an agent runs to completion unaided, or pauses at defined points for  human oversight.
Chunk 
A passage a source document is split into during ingestion, sized to be retrievable  and to fit in a context window.
Context window 
The bounded amount of text a model can consider in one invocation. Everything  must fit inside it, including the answer.
Embedding 
A numerical vector representing a piece of text, arranged so that similar meanings sit  close together.
Fine-tuning 
Further training of a model on specific material so the knowledge is absorbed into its  weights.
Grounding 
Answering only from supplied evidence. An instruction the model is asked to follow,  not a guarantee the mechanism enforces.
Guardrail 
A control placed around the model — on input, output, or both — to block or modify  disallowed content.
Hallucination 
Fluent output not supported by the supplied evidence or by fact. The expected  output when the model has no grounding, not an exotic edge case.
Hand-off 
The transfer of a task and its intermediate results from one agent to another.
LLM 
Large language model. A model that predicts the next token given preceding text, at  very large scale.
LLM-as-judge 
Using a model to score another model’s output against a rubric. Cheap, scalable, and  biased in known ways that must be calibrated for.
MCP (Model Context  
Protocol)
An industry protocol, not an ISTQB term. A standard interface through which an  agent connects to external tools and data sources.
Multimodal model 
A model that processes or generates more than one data type — text, images, audio,  video.



© Verity Software 2026 
Page 27 of 30 
Verity Software · QE for AI · Pre-Read Primer 
Term 
As used in this programme
Multi-agent system 
Several specialised agents cooperating on one task under an orchestration  arrangement.
Non-determinism 
The property that identical inputs may produce different outputs across runs.
Orchestration 
The coordination of multiple agents: who is asked what, in what order, and how  results are combined.
Prompt 
The natural-language input supplied to elicit a response. In an application, assembled  at runtime from several parts.
Prompt injection 
Input crafted so the model treats it as instruction rather than as data. Direct if  supplied by the user, indirect if arriving through retrieved or uploaded content.
RAG 
Retrieval-augmented generation. Retrieving relevant evidence at question time and  supplying it to the model as context.
Reranking 
A second, more expensive scoring pass over retrieved candidates to improve their  ordering before generation.
Repeatability band 
An empirically established range of acceptable variation across repeated runs,  asserted against instead of exact equality.
Sampling 
The process of choosing the next token from the model’s ranked candidates;  governed by temperature and top-p.
System prompt 
Standing instructions establishing context, tone and boundaries, typically hidden  from the end user.
Temperature 
A parameter controlling how much the model favours lower-ranked candidates;  higher values give more varied output.
Token 
The fragment of text a model actually operates on. Limits, costs and latency are all  measured in tokens.
Tool 
A function an agent can invoke to retrieve information or change state in an external  system.
Tool registry 
The set of tools available to an agent, each with a description, an argument schema  and constraints. Its descriptions are runtime input.
Top-p 
Nucleus sampling. Restricts choice to the smallest candidate set whose probabilities  sum to p.
Trace 
The recorded sequence of an agent run — plan, calls, arguments, results, decisions.  The primary evidence for localising a failure.
Vector database 
An index storing embeddings and supporting fast nearest-neighbour search over  them.
VQA 
Visual question answering. Answering a text question about an image.



© Verity Software 2026 
Page 28 of 30
Verity Software · QE for AI · Pre-Read Primer 
8. Self-check 
Answer these from memory. They are not a test and no one sees the result. Their only purpose is to tell  you which section to reread before Day 1. 
1. Why can a language model produce a confident answer that is entirely fabricated? What in the  mechanism makes that the expected behaviour rather than a malfunction? 
2. Why is token count, rather than word count or character count, the unit that matters? 
3. Name the two distinct things that can go wrong with a context window. Which of them produces  no error at all? 
4. What property of embeddings makes semantic search possible? 
5. If you set temperature to zero, is the output guaranteed identical across runs? Why does the  answer matter for oracle design? 
6. When would you choose retrieval over fine-tuning for BankPolicy Copilot, and what does retrieval  give you that fine-tuning does not? 
7. A RAG system returns a wrong policy answer. What is the first thing you establish, before  classifying the defect at all? 
8. Why is ingestion tested as a stage in its own right rather than inferred from answer quality? 
9. What distinguishes an agent from a chatbot, and why does that distinction change the  consequences of a mistake? 
10. Name two ways an agent can fail at stopping. Why is an iteration cap not by itself a fix? 11. Give one failure that can occur in a multi-agent system and cannot occur in a single-agent one. 12. Why do the two families of multimodal system need entirely different oracles? 
SCORING YOURSELF 
Comfortable with ten or more: you are ready for Day 1 and section 7 is your reference for the rest. Six to nine: reread the "What a tester takes from this" block at the end of each section. That is about ten  minutes. 
Fewer than six: reread the whole primer. It will be forty minutes well spent, and the alternative is  spending Day 1 morning on vocabulary. 
One or two blanks in a single section: reread that section only. Section 4 is the one most people need  twice.
© Verity Software 2026 
Page 29 of 30 
Verity Software · QE for AI · Pre-Read Primer 
9. What this primer deliberately leaves out 
The following are all central to the programme and all absent here, on purpose. Each is taught from first  principles in class, and each is better met there than in a pre-read. 
Not covered here 
Where it is taught
Transformer internals beyond  the one paragraph on attention
Level 1 topic 1.1, at the depth a tester needs and no more
How to evaluate output — 
correctness, faithfulness,  
relevance, safe refusal
Level 1 Module 2, with a lab on rubrics and LLM-as-judge
Hallucination detection and  mitigation
Level 1 topic 2.4
Evaluation frameworks and  tooling
Level 1 topic 2.7
Non-determinism as a formal  testing problem; repeatability  bands and oracle design
Level 1 topics 1.5 and 1.6, with two labs
Prompts as versioned test  
artefacts
Level 1 topic 2.2
Security — the attack surface,  OWASP LLM Top 10, injection  and jailbreak taxonomy
Level 1 Module 6
Governance — EU AI Act, NIST AI  RMF, ISO/IEC 42001, and turning  regulation into testable controls
Level 1 Module 7
Performance and cost — time to  first token, tokens per second,  percentiles
Level 1 topic 5.2
Anything statistical — 
confidence intervals, sampling  design, meta-evaluation
Level 2, which assumes Level 1 landed



Bring one question with you. If a single thing in this primer did not work for you, write it down and ask  it in the first session. Chances are several other people in the room will have written down the same  one.
© Verity Software 2026 
Page 30 of 30 
