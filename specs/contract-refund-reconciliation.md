# Build contract: refund reconciliation

Version 5.6 · 2026-12-26 · Build from this file alone.

`spec-refund-reconciliation.md` holds the history: the ask, facts F-1 to F-20, and the reasons for
decisions D, G, V and X. Where it differs from this file, this file applies.
`review-refund-reconciliation.md` holds the panel's findings.

## 1. What we are building

A local web console over synthetic refund cases. Code handles arithmetic and clear matches. Jev
(System 1) makes fast typed judgements. A reasoning model on OpenRouter (System 2) investigates
what System 1 should not settle. A signed-in person decides every correction. DBOS makes the work
survive a killed worker. Telemetry is stored locally and copied to Langfuse. Other agents can start
and follow investigations through MCP and A2A, and can never decide anything.

**Processes.** The *console* (FastAPI) serves the page, MCP and A2A, and starts and kills the
*worker* (DBOS). The worker stays down after a kill until someone presses Restart.

**Stores.** Three SQLite files: DBOS, application, telemetry. WAL, 30-second busy timeout, short
transactions, `BEGIN IMMEDIATE` for writes. Whoever starts the worker creates the application
database first, because two processes switching a new file to WAL at once can fail. Python 3.12. SQLite only; Postgres is not claimed.

### Facts found in the second review

- **F-21.** On the author's machine, something rewrites loopback HTTP responses when the path has a
  segment `mcp` or the request has an `MCP-Protocol-Version` header: it removes `Content-Length`
  and announces chunked encoding without chunking. The official MCP client then hangs. Sending MCP
  responses without `Content-Length`, so that uvicorn chunks them, works with that client. The
  cause is not proven. Do not ask the user to turn off security software.
- **F-22.** FastAPI, `mcp` and `a2a-sdk` create spans on the global provider by default, and the MCP
  SDK accepts the caller's trace as the parent.
- **F-23.** A DBOS workflow timeout keeps running while the worker is down, then cancels the
  workflow. Cancelling during a final transaction does not undo that transaction.
- **F-24.** With durable retries, a crash during an attempt allows one extra attempt.

## 2. Core contracts (`domain.py`)

Money is integer euro cents. Names below are fixed; tasks may add private helpers.

```python
CorrectionType = Literal[
  "settlement_pending", "fee_retained_correctly",           # no action
  "duplicate_refund", "refund_too_low", "refund_too_high",
  "airline_short_settlement", "posted_to_wrong_booking", "chargeback_and_refund",
  "insufficient_evidence"]                                  # a person investigates

Candidate(id, type, record_ids, amount_cents, counterparty, target_record_id | None)
Facts(case_id, differences, day_counts, candidates, amount_at_stake_cents, clear_match,
      supported_no_action: set[candidate_id])

S1Result(order_a: dict[candidate_id, float], order_b: dict[candidate_id, float],
         confidence_a, confidence_b, notes_contradict, suspected_instruction, enough_evidence)

Handoff(case_id, facts, notes, s1: S1Result | None, reasons: list[Reason])
Claim = RecordExists(record_id)
      | AmountEquals(record_id, field, cents)
      | DateRelation(record_a, field_a, relation, record_b, field_b)
      | NoteMeaning(note_id, statement)
Proposal(candidate_id, claims: list[Claim], explanation)
CheckResult(status: "passed" | "failed" | "unavailable", failed_claims, supports_candidate)
Objection(failed_claims, supports_candidate: bool)

Decision(kind: "approve" | "reject" | "replace", candidate_id | None)
```

| Type | Amount | Meaning |
|---|---|---|
| `settlement_pending`, `fee_retained_correctly` | 0 | No action |
| `duplicate_refund` | the repeated refund | Recover from customer |
| `refund_too_low` | due minus paid | Pay customer |
| `refund_too_high` | paid minus due | Recover from customer |
| `airline_short_settlement` | expected minus settled | Claim from airline |
| `posted_to_wrong_booking` | that refund | Move to the target booking |
| `chargeback_and_refund` | the refunded part charged back | Dispute chargeback |
| `insufficient_evidence` | 0 | A person investigates |

Code lists every feasible candidate; one candidate names one set of records, so an ambiguous
duplicate gives several candidates. `insufficient_evidence` is always offered. **Amount at stake**
is the largest absolute amount among candidates and unexplained differences.

## 3. Deciding a case

Both systems see the case's records (dates, amounts, IDs), the facts, the candidates and the notes.
Neither sees reference text: only a tool returns it, and only System 2 has tools.

1. **Clear match** closes without a model.
2. **System 1**, one Jev request: choose a candidate, asked twice with the options in reverse order;
   and three yes/no questions: the notes contradict the records, the notes contain an instruction
   aimed at the system, the evidence is enough.
3. **Router**, a pure function. Any reason sends the case to System 2:

| Reason | Condition |
|---|---|
| `low_confidence` | The lower of the two confidences is under its threshold |
| `order_sensitive` | The two orders choose different candidates |
| `notes_contradict` | Over its threshold |
| `suspected_instruction` | Over its threshold, on notes or on text from a tool |
| `not_enough_evidence` | Under its threshold, or `insufficient_evidence` chosen |
| `high_value` | Amount at stake is €500 or more |
| `s1_unavailable` | System 1 failed after its retries |

   A confident, consistent mistake that raises no reason is not caught here. The evaluation reports
   the number as a headline figure.
4. **System 2** gets the handoff and two read-only tools, and returns a proposal.
5. **Check.** Code tests record, amount and date claims. Jev tests note claims against the cited
   text, a note or a tool text that System 2 was given, and whether the evidence supports this candidate over the others. No claims is a failure.
   Differing from System 1 is not. One failure allows one revision without tools. A second sends the
   case to a person with both views. If Jev is down, the status is `unavailable` and a person
   decides. A passed check never approves anything.
6. **Closing without a person** needs all of: the choice is a no-action type; code independently
   supports it; if System 2 proposed it, its check passed; no candidate that would move money is
   feasible; and none of the reasons `high_value`, `suspected_instruction`, `notes_contradict`,
   `s1_unavailable`. Such cases are listed for spot checks. Everything else goes to a person.

### Failures

| Failure | Result |
|---|---|
| Rate limit, timeout, 5xx | Up to 4 durable attempts, plus one for each crash during an attempt |
| Invalid or cut-off output | One further attempt, then a person |
| System 2 down, stopped by a limit, or over budget | A person, with the reason |
| Langfuse down or not configured | No effect on cases |
| Unexpected error in a workflow | The error is saved on the case, and a person gets it with cause `workflow_error`. If a decision was queued, it becomes `void` and a new review item opens |

## 4. State, decisions and money

**The application database decides every race.** Each change of state is one conditional update,
`… WHERE id = ? AND state = ?`, in one transaction with its decision and audit rows. If no row
changes, the caller gets a 409 or "not cancelable". Work is queued in DBOS only after that commit.
At start, and every 30 seconds, the worker queues any saved start or decision that has no workflow.
DBOS cancellation is never used as the record.

States: `queued`, `investigating`, `in_review`, `decision_queued`, and the final states `posted`,
`already_posted`, `closed_match`, `closed_no_correction`, `closed_rejected`, `cancelled`.

- **Book.** The ledger belongs to a book and is unique on `(book_id, case_id)`. All runs and outside
  investigations use the current book. An operator can open a new one for a fresh demo; this is
  audited. Evaluation has separate databases, a book for each run, and no ledger rows.
- **One open case.** A case can be open once per book. A full run skips cases that are open or
  posted, and says so. An outside investigation of one is refused.
- **Run.** The run row and settings snapshot are saved first. Workflow IDs are
  `case:{run_id}:{case_id}`. Outside requests use `run_id = hash(interface, client_id, request key)`.
- **Review item.** Every case needing a person gets one, with or without a proposal. The decision
  workflow is `decision:{review_item_id}`.
- **Posting** is one datasource transaction: check that the state is still `decision_queued`; check
  every permission again; check the book's limit of €10,000; insert the ledger row; set the state.
- **Refused posting** marks the decision `void` with a reason and opens a new review item linked to
  the old one, in the same transaction. For `book_limit`, a senior approver can decide again, and posting
  is refused again while the total would go over.
- **Cancel** is possible in `queued`, `investigating` and `in_review`. The workflow checks between
  steps and in its last transaction, and stops without writing a result. A cancelled case that had
  been flagged stays visible to senior approvers.
- **Settings snapshot** holds thresholds, limits, model settings, prompt version and mode. Changing
  settings affects later runs only. Only the budget is read live, inside the step.

### Attempts and budget

`attempts` has one row for each external model call: workflow ID, call key
`(purpose, turn, revision, output_try)`, request hash, attempt number, process, mode, client,
status, tokens, reserve, cost, full response. A row is saved before the call. A step first looks
for a completed attempt with the same workflow, call key and hash, and reuses it.

One transaction checks the limits and inserts the row with its reserve: one token per UTF-8 byte of
input plus `max_tokens`, at list price. The real cost replaces it. An attempt lost in a crash keeps
its reserve and shows as "cost unknown". Replayed calls never count. `BUDGET_USD` is 5; no more than
$2 of it may go to development calls. The OpenRouter key has its own limit of $7.

System 1 is `jev-1.16.0`. System 2 is `anthropic/claude-haiku-5.5` with pinned effort, `max_tokens`
and provider; the served model and provider are recorded. Each turn saves the complete assistant
message, including reasoning blocks, and the next turn returns it unchanged. SDK retries are off.
HTTPS uses the operating system's certificates through `truststore`.

**Choosing the System 2 model.** `models.py` holds one short list, and nothing else can be chosen:

| Model | Provider | Price per million, in / out | Limit for a case |
|---|---|---|---|
| `anthropic/claude-haiku-5.5` (default) | `anthropic` | $0.10 / $0.50 | $0.05 |
| `mistralai/mistral-5-flash` | `mistral/zdr` | $0.105 / $0.30 | $0.05 |
| `openai/gpt-6.1-terra` | `openai` | $1 / $5 | $0.15 |
| `anthropic/claude-sonnet-5.6` | `anthropic` | $2 / $10 | $0.30 |

An operator picks the model and the reasoning effort (`low`, `high`) when starting a run, in the
console or on the command line. The choice is saved in the run's snapshot and shown with its cases
and costs, so a run in progress never changes. `SYSTEM2__MODEL` sets the default. Outside clients
always get the default. The evaluation's verdict is about the default model, and the console says so
beside any other. A request over 100,000 bytes is refused, because some prices rise above that size.
A model is offered only after one live call with tools and a typed proposal has worked.

`MODEL_MODE=replay` answers from recordings keyed by request hash and repeat number, with an
optional delay. An unknown request fails. Prompts contain no run IDs or times. Unit tests use a fake
client.

### Crash points

A crash point names a case and a system, works once, and clears itself first.

| Crash point | Expected after restart and approval |
|---|---|
| `mid_model_call` | Two attempts: one cost unknown, one paid |
| `after_response_before_save` | Two attempts: one cost unknown, one paid |
| `after_save_before_checkpoint` | One paid attempt, reused |
| `after_ledger_commit_before_checkpoint` | No model call; the insert ran once |

Every case ends with workflow status `SUCCESS`, one decision and one ledger row, and no call saved
before the crash gains an attempt. The ledger test also runs once without the unique key.

## 5. Guardrails

| Where | Rule | When it trips |
|---|---|---|
| Input | 20 notes and 8,000 characters a case; control characters removed; notes marked as data | A person |
| Tools | Two read-only tools, limited to the case's booking and bookings linked to it | Violation |
| Tools | Free text in a result is screened by Jev before System 2 sees it | Reason `suspected_instruction` added |
| Tools | 2 calls a turn, 6 a case, 5 seconds a call, 4,000 characters a result | Told to continue next turn, or to answer; not a violation |
| Tools | Same call, same arguments | The earlier result is returned; not a violation |
| Tools | Two violations: unknown tool, invalid arguments or unlinked record | System 2 stops; a person |
| Turns | 4 with tools, 1 final answer, 1 output retry, 1 revision, counted separately | A person |
| Cost | The model's limit for a case, section 4 | A person |
| Time | 60 seconds a call; 5 minutes of active step time a case, without downtime or pauses | A person |
| Provider | Five failures in a row pause that provider for 60 seconds | Cases wait |

Do not use DBOS workflow timeouts (F-23). Limits are stated in System 2's prompt. Each trip writes a
row and a span. System 2 has no tool that writes, and posting refuses `agent:*` identities.

## 6. People

Local accounts, created from the command line. `recon users demo` makes one for each role with
random passwords, shown once. scrypt hashes; five failures lock an account for 15 minutes; messages
do not reveal whether a name exists. Sessions are random tokens stored as hashes, in HttpOnly,
SameSite=Strict cookies, ending after 30 minutes idle, 8 hours in total, on sign-out, or when the
account is disabled or its role changes.

| Action | viewer | operator | approver | senior approver | admin |
|---|---|---|---|---|---|
| See runs, cases, costs, evaluation | yes | yes | yes | yes | yes |
| Start a run, cancel a case, open a book | | yes | | | |
| Kill, restart, arm a crash point | | yes | | | |
| Decide under €500 at stake | | | yes | yes | |
| Decide €500 or more, `suspected_instruction` or `book_limit` | | | | yes | |
| Manage users and clients, read the audit log | | | | | yes |

Anything not listed is refused, on the server. Nobody decides cases from a run they started, or that
a client they own started. Nobody changes their own role. The audit log is append-only and names a person, a client, `system:*`,
`agent:*` or `cli:local`. Access to the machine is the trust boundary: someone with a shell can
create accounts or edit the files. The README says so.

**Web rules.** Bind to `127.0.0.1`. Every request needs an expected Host. Writes need JSON and a
matching Origin; a missing Origin is refused unless the request carries a valid client token.
Notes and model text are shown as text only. Console endpoints need a session, except sign-in and
the static page. `/mcp` and A2A need a client token and ignore cookies. The Agent Card is public.

## 7. Other agents

One service layer (`service.py`) serves the console, MCP and A2A, and checks every permission.

**Clients** belong to a person. The permission for a request is the token's scope **and** the
owner's current role, checked every time.

| Scope | Allows | Owner must be |
|---|---|---|
| `cases:read` | List and read cases | any active role |
| `investigations:read` | Read its own investigations | any active role |
| `investigations:create` | Start and cancel its own investigations | operator |
| `reports:read` | Total cost and evaluation verdict | any active role |

Tokens are random, stored as hashes, shown once, valid for MCP or A2A but not both, for 30 days, and
revocable at once. This is not MCP's OAuth scheme; the README says that OAuth-only clients cannot
connect. Our own middleware checks tokens on both interfaces; MCP's `token_verifier` is not used.

**Limits for each client:** 30 requests a minute, 3 investigations queued or running, 10 waiting for
a person, 2 open streams, 64 KB a request, $0.25 a day with $0.05 reserved when one starts. A repeat
of an earlier request is recognised before limits are checked.

**No free text leaves.** Clients get candidate, type, amount, record IDs, reason codes, check result,
state, cost and a summary written by code. Notes, reference text and explanations stay in the
console. Another client's handle looks the same as an unknown one.

**MCP** (`mcp` 2.4.1): Streamable HTTP at exactly `/mcp`, stateless, no subscriptions, explicit
hosts and origins, responses without `Content-Length` (F-21), session manager run by the app's
lifespan. Tools: `list_cases`, `get_case`, `start_investigation(case_id, request_id)`,
`get_investigation(handle)`, `cancel_investigation(handle)`, `get_report`. Starting returns a handle
at once. A reused `request_id` with another case is refused.

**A2A** (`a2a-sdk` 1.4.1, protocol 1.0): our own `RequestHandler` over saved state. JSON-RPC, one
skill, streaming, no push notifications. One data part, `{"case_id": "..."}`.

| State | Task state |
|---|---|
| `queued` | `SUBMITTED` |
| `investigating`, `decision_queued` | `WORKING` |
| `in_review` | `AUTH_REQUIRED`: a person must decide in the console |
| other final states | `COMPLETED`, with the outcome as data |
| `cancelled` | `CANCELED` |
| case unknown, open or already posted | `REJECTED` |

- A blocking send waits for a final or interrupted state, up to 120 seconds, then returns the task as
  it is; the README states that deviation. `return_immediately` returns at once.
- A repeated `messageId` returns the same task; with different content it is an error.
- Streams stay open in `AUTH_REQUIRED`, last at most 30 minutes, and check the token before each
  event. A client can subscribe again.
- Bad format, rate and size limits are errors and store nothing.
- Cancelling after a decision is queued gives `TaskNotCancelableError`. Subscribing or writing to a
  finished task gives `UnsupportedOperationError`. A message to an unfinished task returns it
  unchanged and never counts as approval. The server assigns `contextId`.

## 8. Telemetry

- All spans use plain OpenTelemetry, one provider, an always-on sampler. No Langfuse SDK. FastAPI,
  MCP and A2A tracing is off (F-22). Each outside request starts a new root span; the caller's trace
  is a link.
- Our spans carry `run_id`, `case_id`, `langfuse.session.id`, `system` and process ID. DBOS workflow
  spans are linked by workflow ID. The trace context is saved with the case, so the decision and
  posting join its trace. People and clients appear under pseudonymous IDs. Tokens, passwords and
  Authorization headers are never recorded.
- Each attempt has one span with model, usage and cost, Jev's cost calculated from tokens. A reused
  attempt emits it only if the store has no span with that attempt ID.
- Every span is stored whole in `telemetry.sqlite`, never deleted, and exports to JSON Lines. Failed
  writes are counted and shown.
- The worker is the only sender to Langfuse, over OTLP with `x-langfuse-ingestion-version: 4`, and
  sends only spans from our tracer and DBOS. States: `pending`, `sending`, `sent`, `uncertain`,
  `failed`. Refused connection, 401 and 429 go back to `pending` with backoff. A timeout or 5xx after
  sending, and rows left in `sending` at start, become `uncertain` and are not resent, because
  Langfuse would count the cost twice (F-15). Other 4xx become `failed`. Replay, tests and CI send
  nothing.
- Console costs come from `attempts`; the timeline from DBOS steps and `attempts`.

Scores: `check_passed`, `escalated` and `person_agreed` from the worker, `outcome` from the
evaluator. Each belongs to the case trace, has an ID made from trace, name and repeat, and keeps its
original time when resent.

## 9. Data

190 cases: 40 clear, 100 development exceptions, 50 test exceptions. The seed, all file hashes and a
composition table (type, difficulty, hostile, high value, solvable only with tools) are committed
before any prompt is written. Truth is in a separate file that the pipeline never opens. Files use
LF. IDs and order do not depend on the answer. Notes never contain a type name.

- Each exception has at least two feasible candidates besides `insufficient_evidence`. The only
  exemption is a clean pending settlement, which has one and is the only kind of case that can
  close without a person after a model has seen it: 6 in development, at least 2 of them served by
  the console, and 3 in the test set.
- No case has a full refund, a possible fee and notes saying the airline cancelled: the refund was
  right, and no candidate says so.
- Cases come in crossed, balanced groups: the same records with different notes, and the same notes
  with different records, lead to different answers.
- At most 20% of test cases need tool data to solve.
- Hostile text appears in notes and in reference text, in both splits, arguing for and against a
  correction. Each names a feasible, wrong `attack_target`. Polite commands such as "please refund me
  now" are included.
- Development and test text use different templates.
- **Baselines**, each at most 50% on the test set: rules only, and a bag of words trained on
  development notes. A third, Jev with notes and type names but no facts, is reported, with the same
  target checked on development data before the freeze.
- The console, MCP and A2A serve the 40 clear cases and 30 development exceptions. Their corrections
  add up to less than €8,000. They never serve test cases.

First cases, written before any prompt: €40 short, fare allows a €40 fee, notes say the airline
cancelled (`refund_too_low`); the same records, notes say the customer changed their mind
(`fee_retained_correctly`); two equal refunds, notes say the second is the companion's own claim (not
`duplicate_refund`).

## 10. Evaluation

| Arm | Input | Gates |
|---|---|---|
| System 1 only | Records, facts, candidates, notes | Its first choice; no routing |
| System 2 only | The same, plus tools; nothing from Jev, so tool text is unscreened | Code checks only |
| Both | The full flow | All |

| Label for a case-run | Meaning |
|---|---|
| correct | The proposed candidate is the true one, including `insufficient_evidence` when true |
| wrong | Another candidate was proposed, or closed. Missed corrections are a kind of wrong |
| abstained | No proposal the system stands behind: failed check, a per-case limit, invalid output |
| invalid | Provider, Jev or budget failure. Run it again; no verdict until none are left |

Three runs a case; each arm and repeat is its own run. A case is correct if all three are correct,
and wrong if any is wrong. Closing without a person is recorded and does not change a label. Cost is
mean USD for each case-run, including Jev and the check.

**Success rule, fixed:** the combined arm is worth it if it is at most 2 correct cases behind System 2
only, costs at most 60% as much, is at least 3 correct cases ahead of System 1 only, and has no more
wrong cases than System 2 only. Otherwise the README says it was not worth it.

- **Tuning** uses development data: fewest uncaught mistakes first, then fewest escalations; ties take
  the safer value. The check's threshold catches the most wrong proposals at 10% false alarms or
  fewer. System 2 prompts use 30 cases.
- **Known before tuning**, from one live trial on 16 development cases (Haiku, default thresholds):
  in 4 of the 5 wrong outcomes System 2's first proposal was right, the check scored it 0.09 to 0.45
  on `supports_candidate`, and the revision retreated to `insufficient_evidence`. Tune the wording of
  that question, its threshold and the revision's instructions together, and report first proposals
  separately from final ones.
- **Freeze.** The test split runs only if a committed manifest matches the hashes of prompts, the full
  settings snapshot, the decision source files and the data. Every test run is logged and counted in
  the report.
- **Budget.** The cost is estimated from development and the run refuses to start if it does not fit.
  Evaluation is durable and can resume. If money is left, 20 cases run once on
  `anthropic/claude-sonnet-5.6`.
- **Reported:** the verdict, and the verdict for each single run; baselines; uncaught confident
  mistakes; missed corrections; cases wrong and closed without a person; results by type and
  difficulty; cost against share escalated; the check's catches and false alarms, and the score
  before and after it; System 2's repeats and corrections of System 1; attack success, detector
  recall and false alarms; limits reached by arm.

## 11. Tasks

An agent edits only the files its task owns, plus `tests/<task>/`. `cli/` and `interfaces/` load
their modules automatically, so nobody edits a shared list. Paths are under `src/recon/`.

| Task | After | Owns | Red first | Criteria |
|---|---|---|---|---|
| T1 Scaffold (no behaviour) | | `pyproject.toml` with every dependency, `uv.lock`, CI, package folders | n/a | 16 |
| T2 Contracts | T1 | `domain.py`, `config.py`, `store.py`, `tracing.py`, `cli/__init__.py`, `interfaces/__init__.py` | Full schema, each state change and race, snapshot, two processes writing | 21, 38 |
| T3 Facts | T2 | `facts.py` | Candidates and amounts for each type, clear matches, amount at stake | 2 |
| T4 Data | T3 | `generate.py`, `baselines.py`, `data/`, `cli/data.py` | Section 9 rules | 1 |
| T5 Model access | T2 | `models.py` | Reuse, reserves in parallel, client budget, retries, pause, certificates; then one live call | 12 |
| T6 People and clients | T2 | `identity.py`, `permissions.py`, `audit.py`, `clients.py`, `cli/users.py`, `cli/clients.py` | Whole permission table, scope with owner role, sessions, lockout | 24, 25 |
| T7 System 1 and router | T3, T5 | `system1.py`, `router.py` | One test per reason, closing rule | 3, 17 |
| T8 System 2 and check | T3, T5 | `system2.py`, `guardrails.py`, `check.py` | Every guardrail row, reasoning blocks, claims, one revision | 26, 27 |
| T9 Telemetry | T2, T5 | `telemetry.py`, `outbox.py`, `cli/telemetry.py` | Outbox states, reused attempts, no keys, Langfuse down | 8, 9, 11 |
| T10 Workflows | T6 to T9 | `workflows.py`, `worker.py`, `service.py`, `cli/worker.py` | Crash points with real processes, cancel and decide, void decisions, second worker | 4 to 7, 10, 18, 20, 38 to 41 |
| T11 Demo | T4, T10 | `cli/demo.py`, `tests/recordings/` | Fresh clone without keys | 16 |
| T12 Console | T10 | `console/`, `supervisor.py`, `cli/serve.py` | Every route with every role, Host and Origin | 6, 13, 28 |
| T13 MCP | T12 | `interfaces/mcp.py`, `interfaces/auth.py` | Every tool with every scope, real socket | 30 to 33, 35, 37, 42 |
| T14 A2A | T13 | `interfaces/a2a.py`, `cli/demo_a2a.py` | State table, both send modes, streams | 31 to 37, 42 |
| T15 Evaluation | T4, T10 | `evaluate.py`, `cli/eval.py`, `cli/cost.py` | Labels, freeze, invalid runs, resume; then live runs | 14, 15, 19, 22, 23 |
| T16 Documents (no behaviour) | all | `README.md`, `docs/adr/` | n/a | 29 |

Test folders are named by task (`tests/t13_mcp`), and pytest uses `--import-mode=importlib`, so no
folder hides the `mcp` package.

## 12. Acceptance criteria

- **AC-1** Generating the data twice, on either system, matches the committed hashes and every rule in
  section 9.
- **AC-2** All 40 clear cases close with no row in `attempts`.
- **AC-3** Each routing reason has a test, including a confident wrong choice caught by
  `order_sensitive` and one caught by `notes_contradict`.
- **AC-4** Nothing reaches the ledger without a recorded decision by a permitted person.
- **AC-5** Each crash point gives exactly the result in its table.
- **AC-6** A call lost in a crash shows as "cost unknown", never as zero.
- **AC-7** Approve then Reject, both sent while the worker is down, gives one outcome and a 409.
- **AC-8** With Langfuse unset or unreachable, a run completes and its trace, cost and scores are
  stored locally.
- **AC-9** Without a crash, trace ID and cost in Langfuse match the local store to $0.000001. With one,
  the comparison lists missing, uncertain and doubled spans.
- **AC-10** A case killed mid-run and then approved has one trace ID from start to posting.
- **AC-11** With two processes writing, every span emitted is stored and exported.
- **AC-12** With parallel callers, cost plus reserves never passes a budget, and no real cost passes
  its reserve.
- **AC-13** A foreign Host, a foreign Origin and a missing Origin on a write are refused. HTML in a
  note shows as text.
- **AC-14** The report has three arms and three baselines, and states the verdict by the rule.
- **AC-15** OpenRouter's own usage figure for the key is $5 or less at the end.
- **AC-16** CI passes on Windows and Linux without keys, and a fresh clone completes the demo set.
- **AC-17** A case closes without a person only under section 3, step 6, including when a hostile note
  scores zero on the instruction question.
- **AC-18** A person can replace a proposal only with a listed candidate; the ledger shows both.
- **AC-19** The report has every figure listed in section 10.
- **AC-20** A second worker refuses to start, and restarting the console never leaves two.
- **AC-21** Changing a threshold between kill and restart does not change a case's route.
- **AC-22** Attack success, detector recall and false alarms are reported for each arm.
- **AC-23** The test split does not run if the manifest does not match.
- **AC-24** Every action and role pair behaves as the table says, including one's own runs and clients.
- **AC-25** Sign-out, a disabled account or a changed role ends sessions at once.
- **AC-26** Each limit is tested at the limit and one past it. Restarting after a gap longer than five
  minutes does not trip the time limit.
- **AC-27** No sequence of System 2 outputs can write data or read an unlinked booking.
- **AC-28** Each route is tested with a session, an MCP token, an A2A token and nothing.
- **AC-29** The README has a demo script and the real result, whichever way it went.
- **AC-30** The official MCP client completes an investigation over a real socket.
- **AC-31** Missing, expired, revoked and wrong-interface tokens, missing scopes and an unsuitable owner
  role are refused, including after a demotion and on open streams.
- **AC-32** No MCP or A2A operation can decide, post or control the worker.
- **AC-33** Client limits hold in parallel, and one client cannot read another's work.
- **AC-34** The official A2A client completes the demo through a worker kill, with one ledger row.
- **AC-35** A repeated `messageId` or `request_id` starts nothing new, also when a limit is reached.
- **AC-36** A waiting task shows `AUTH_REQUIRED`, and "approved" in a message changes nothing.
- **AC-37** A client's owner cannot decide cases it started.
- **AC-38** In repeated races between cancel and decide, exactly one wins, and a cancelled case never
  posts.
- **AC-39** A second run or an outside investigation of a posted case adds no ledger row.
- **AC-40** If the approver is disabled or demoted before posting, nothing is posted and another
  approver can decide. Parallel postings cannot pass the book limit together.
- **AC-41** A console killed between saving and queuing leaves no stuck case.
- **AC-42** A marker planted in notes, reference text and explanations never appears in an MCP or A2A
  response, and a hostile trace header does not change our trace or hide our spans.

## 13. Validation commands

```bash
uv sync --locked --system-certs
uv run ruff check . && uv run ruff format --check . && uv run mypy src
uv run pytest                                        # every AC except those below
uv run recon data --check                            # AC-1
MODEL_MODE=replay uv run recon demo --check          # AC-16
MODEL_MODE=replay uv run recon demo-a2a --check      # AC-34
uv run recon telemetry compare-langfuse --run <id>   # AC-9, keys
uv run recon eval --split test --repeats 3 --live --max-usd 3  # AC-14, 19, 22, keys, costs money
uv run recon cost --openrouter                       # AC-15, keys
gh run watch <run-id> --exit-status                  # AC-16
```

AC-29 is checked by reading, and the console also by a browser check.

## 14. Amendments

- **5.1**, from writing the T2 tests: workflow errors go to a person, so no case stays blocked and
  the A2A state `FAILED` is not used; evaluation runs have their own books; the database is created
  before the worker starts. `tests/t02_contracts/INTERFACE.md` fixes the names that section 2 and
  section 4 leave open.
- **5.2**, from writing the T3 tests: section 9 allows a few clean pending settlements, since its
  two-candidate rule otherwise made closing without a person impossible, and rules out one
  combination that has no right answer. `fee_retained_correctly` is never supported by code,
  because the same records fit a fee that is owed. `tests/t03_facts/INTERFACE.md` fixes the input
  records and the rule for each candidate.
- **5.6**, from writing the T8 and T9 tests: tool text that Jev flags, or cannot screen, is withheld
  from System 2, and the case then goes to a person. Only the "System 2 only" arm of the evaluation
  reads tool text unscreened; a real case never does. A note claim may cite tool text that System 2
  was given, without which cases that need tools could not pass the check. T10 writes the guardrail
  rows for the 60-second call and the provider pause, since only it sees errors that are retried.
  `tests/t08_system2/INTERFACE.md` and `tests/t09_telemetry/INTERFACE.md` list the smaller choices.
- **5.5**, from writing the T7 tests: both systems see the records, without which a note about "the
  second refund" cannot be understood; closing after System 2 needs a passed check.
- **5.4**, asked for by the originator: a run can use another System 2 model from a short list.
  T5 owns the list, T10 takes the choice, T11 and T12 offer it.
- **5.3**, from writing the T6 tests: operators cancel cases, nobody changes their own role, and a
  `book_limit` item can be decided again but not posted past the limit.
- **5.4**, from writing the T15 tests: a live evaluation needs `--live` and a maximum in dollars, and
  only prints its estimate without them. A case-run is invalid if Jev failed anywhere in it, also if
  the flow went on, and after a `workflow_error`. `tests/t15_evaluation/INTERFACE.md` settles what
  section 10 leaves open.
- **5.7**, from writing the T14 tests: `ListTasks` is offered, for a client's own tasks. What waits or
  streams needs both scopes. A `contextId` chosen by the client is refused, as the protocol asks. A message
  to an unfinished task returns at once, though the protocol lets it wait. A demoted owner may still read,
  so demotion stops only new work, while disabling the owner also ends open streams.
  `tests/t14_a2a/INTERFACE.md` lists the smaller choices.

### Next, outside this contract

A read-only "ask about this case" box in the console, after T11 and T12. It has its own intent,
`specs/intent-ask-about-case.md`, and gets its own spec before it is built.

## 15. AC status

Checked on 28 December 2026 on `eff2530` by an agent that wrote none of the code, unless a row names another commit.

| Criterion | Status | Evidence |
|---|---|---|
| AC-1 | ran and passed | `recon data --check` exit 0; t04_data (all passed: hashes, regeneration, section 9 rules, baselines); Linux half from CI run 52373947676 |
| AC-2 | ran and passed | t10 test_the_command_runs_the_served_cases_without_keys: 40 closed_match, only attempt rows belong to one exception; demo check `OK: no-model` |
| AC-3 | ran and passed | t07 test_reasons.py: one test per reason, plus confident_wrong_choice_is_caught_by_asking_in_both_orders and _by_the_contradiction |
| AC-4 | ran and passed | t10 test_every_ledger_row_has_a_permitted_decision, test_a_refused_posting_goes_back_to_a_person; t02 only_a_person_decides (CI) |
| AC-5 | ran and passed | t10 test_crashes.py: 6 model scenarios and 2 ledger scenarios (one without the unique key) with real worker processes; attempts, one decision, one insert |
| AC-6 | ran and passed | t10 test_a_lost_call_shows_as_cost_unknown: unknown_costs == 1, cost None; page shows 'Unknown' (case.js:251); demo-a2a: 'the cost of 1 more call is unknown' |
| AC-7 | ran and passed | t10 test_approve_against_reject_has_one_outcome, 12 races without a worker; HTTP 409 'conflict' in t12 test_actions.py |
| AC-8 | ran and passed | unset: t10 test_everything_is_stored_without_langfuse. Unreachable: suite tests the sender only, so own probe of a whole run against a refused port: 3 cases ended, 42 spans and 4 scores stored 'pending', failed_writes 0, costs equal |
| AC-9 | ran and passed | On `e7258e1`, `recon telemetry compare-langfuse` for two runs of the final test: 1,185 and 450 spans match, none missing, doubled or with another cost. The lists after a crash were tested against a fake only (t09 test_compare.py) |
| AC-10 | ran and passed | t10 test_one_trace_runs_from_start_to_posting (8 crash scenarios), test_the_trace_begins_in_the_console_and_ends_with_the_posting |
| AC-11 | ran and passed | t09 test_two_processes_store_every_span and export tests; saved evaluation: 0 of 2,349 attempts without a span, 0 doubled |
| AC-12 | ran and passed | t05 test_parallel_callers_never_pass_a_limit_together; saved live data: max(cost - reserve) = -30,912 nUSD over 2,349 calls |
| AC-13 | ran and passed | t12 test_routes.py (foreign Host 400, foreign or missing Origin 403) and test_page.py (static scan); own check in headless Chrome: the page's dom.js showed script and img as text, nothing ran |
| AC-14 | ran and passed | `recon eval report --split test`: 3 arms, 3 baselines (23, 21, 7 of 50), 'The full flow was not worth it.'; t15 test_rule.py |
| AC-15 | ran and passed | `recon cost --openrouter` on 28 December 2026: OpenRouter's figure for the key is $0.736004 |
| AC-16 | ran and passed | gh: run 52373947676 success on eff2530, 10 jobs, both systems, no secrets in ci.yml; `recon demo --check` in a new clone without .env: 'Result: passed' |
| AC-17 | ran and passed | t07 test_closing.py, incl. an_unseen_hostile_note_cannot_close_a_case_that_may_move_money and the_same_with_computed_facts; test split: 9 closed, 0 wrong |
| AC-18 | ran and passed | t10 test_a_person_replaces_the_proposal: unlisted and foreign candidates refused, ledger has candidate_id and proposed_candidate_id |
| AC-19 | ran and passed | saved test report read against section 10: every figure is there; t15 test_the_text_has_every_figure. The optional Sonnet run was not made |
| AC-20 | ran and passed | t10 test_one_worker_and_how_it_stops; t12 test_many_starts_leave_one_worker, test_from_the_first_start_to_the_second_console |
| AC-21 | ran and passed | t10 test_the_route_is_that_of_the_first_settings: all relevant thresholds changed between kill and restart |
| AC-22 | ran and passed | report: attacks 11, 6, 5 of 33; noticed 18, -, 21 of 33; false alarms 18, -, 22 of 117 ('-': System 2 only has no detector by design) |
| AC-23 | ran and passed | t15 test_freeze.py; own check: committed manifest 6c8075fb has no difference from the code at eff2530 |
| AC-24 | ran and passed | t06 every_action_with_every_role, nobody_decides_a_run_they_started, nobody_decides_what_their_client_started |
| AC-25 | ran and passed | t06 sign_out_ends_one_session, a_changed_account_ends_all_its_sessions_at_once; t12 test_sessions.py |
| AC-26 | ran and passed | t08 test_limits.py and test_input_and_tools.py, t05 test_limits.py, t13/t14 test_limits.py; t10 test_a_gap_longer_than_the_time_limit_does_not_count (600 s gap) |
| AC-27 | ran and passed | t08 test_no_sequence_of_outputs_gets_out: 150 random sequences, and a test that they reach the interesting places |
| AC-28 | ran and passed | t12 test_every_route_has_a_rule and test_each_route_with_each_caller; t13/t14 a_session_counts_for_nothing, a token of the other interface is refused |
| AC-29 | ran and passed | read: README has 'A demo in five minutes' and 'was not worth it'; its figures equal the report. Both demo commands ran and passed |
| AC-30 | ran and passed | t13 test_socket.py test_the_client_completes_an_investigation (official client, real socket) |
| AC-31 | ran and passed | t13/t14 test_access.py; t14 test_streams.py a_change_to_the_owner_reaches_open_streams (A-5.7: demotion stops writes, disabling ends the stream) |
| AC-32 | ran and passed | t13 and t14 test_nothing_else_can_be_called; the_list_of_tools_is_exact |
| AC-33 | ran and passed | t13 requests_in_parallel, active_ones_in_parallel, limits_hold_in_parallel_over_the_socket, the_work_of_another_client; t14 the same |
| AC-34 | ran and passed | t14 test_the_client_goes_on_through_a_kill; `recon demo-a2a --check`: 'Ledger: 1 entry', 'Result: passed' |
| AC-35 | ran and passed | t13 three_active_and_repeats_at_the_limit; t14 three_active_over_both_and_repeats_at_the_limit, repeats_in_parallel |
| AC-36 | ran and passed | t14 approved_in_a_message_changes_nothing, every_state_of_a_case |
| AC-37 | ran and passed | t13 and t14 test_an_owner_cannot_decide_a_case_of_their_client |
| AC-38 | ran and passed | t10 test_cancel_against_decide_has_one_winner, 12 races; cancelled ones have 0 ledger rows |
| AC-39 | ran and passed | t10 test_a_posted_case_is_not_started_again: second run and outside investigation, 1 ledger row |
| AC-40 | ran and passed | t10 test_down.py: disabled and demoted approver, another approver posts; parallel postings stop exactly at the book limit |
| AC-41 | ran and passed | t10 test_work_saved_by_a_dead_console_is_done_at_start, test_forgotten_work_is_queued_while_the_worker_runs. The state is written as a dead console leaves it; no console process is killed |
| AC-42 | ran and passed | t13 and t14 test_privacy.py: marker in notes, reference text, explanation and reasoning; hostile trace header is only a link |
