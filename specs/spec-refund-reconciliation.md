# Spec: refund reconciliation with System 1 and System 2

Intent: `specs/intent-refund-reconciliation.md` · Status: closed, history only. Build from `specs/contract-refund-reconciliation.md` · 2026-12-26

## Ask

Build a toy application on synthetic refund data that shows Jev (System 1) and an OpenRouter
reasoning model (System 2) working together, with DBOS for durable execution and Langfuse for
tracing, cost and evaluation. A viewer can kill the worker mid-run and watch it resume. All
telemetry is also kept locally, so the project works without opening Langfuse. The OpenRouter
spend for the whole build stays within about $5.

## Objective

One command opens a local web console. The viewer starts a run, sees each case move through
rules, System 1, System 2 and a person, kills the worker, restarts it, and sees that finished
model calls were not repeated and no correction was posted twice. The console shows trace, cost
and evaluation data from a local store. The same spans are in Langfuse when keys are set. A
report says whether two systems beat one, including when the answer is no.

## Today

There is no application code. The facts below were established on 2026-12-26 from live
documentation or from a throwaway probe (dbos 3.9.0, langfuse 5.3.0, Python 3.12, Windows 11).

| # | Fact | Source |
|---|---|---|
| F-1 | A worker killed mid-step over SQLite resumes on restart. Completed steps did not run again; the interrupted step did; the ledger got one row. | probe |
| F-2 | A second process can enqueue through `DBOSClient` over SQLite, but only after the worker has created the tables. | probe (first attempt failed on this) |
| F-3 | Passing `otel_context` when enqueuing keeps the spans before and after the kill on one trace. | probe |
| F-4 | On recovery, DBOS emits spans for replayed steps too: four step spans for two real calls. Counting spans overstates work. | probe |
| F-5 | A span that is open when the process dies is never exported. The first workflow span was lost. | probe |
| F-6 | One OpenTelemetry provider can feed a local exporter and the Langfuse SDK (`tracer_provider=`, `should_export_span=`). Both processors received spans. Delivery to Langfuse Cloud was not tested. | probe |
| F-7 | Python's bundled certificates are rejected on the author's machine for the TypeSafe, OpenRouter and Langfuse hosts. The operating system's certificate store works. | probe |
| F-8 | Steps run at least once. Datasource transactions run exactly once, on SQLite and Postgres. | DBOS step and transaction tutorials |
| F-9 | Suspending a waiting workflow needs DBOS Enterprise. Otherwise a waiting workflow holds a thread and may hold queue capacity. | DBOS workflow tutorial |
| F-10 | Jev is unreliable at arithmetic, counting and date comparison, can be steered by adversarial text, and favours the first Choice option. | TypeSafe model jaggedness page |
| F-11 | `jev-1.16.0` costs $0.042 per million input tokens from 2027-01-01 (half that before), output free. `jev-latest` points to 1.14. | TypeSafe models page |
| F-12 | OpenRouter returns `usage.cost` with every response. | OpenRouter usage accounting |
| F-13 | Langfuse Hobby: 50,000 units a month and 30 days of data access. | Langfuse pricing |

## Decisions

| # | Decision | Rejected | Why |
|---|---|---|---|
| D-1 | Code does all sums, date differences and record matching, and passes the results to the models as named facts. | Asking a model to compare amounts | F-10 |
| D-2 | Two processes: a console (FastAPI) and a worker (DBOS). The console starts the worker and can kill only the process it started. | One process | Killing the console with the worker would hide the demo |
| D-3 | After a kill, the worker stays down until the viewer presses Restart. | Automatic restart | The gap must be visible |
| D-4 | Investigation and posting are separate workflows. The first ends by saving a proposal. A decision starts the second, with the ID `decision:{proposal_id}`. | One workflow that waits with `recv` | F-9: waiting cases would block the queue |
| D-5 | The decision and the ledger entry are written in one datasource transaction. The ledger also has a unique key on `(run_id, case_id)`. | Relying on checkpoints alone | F-8. The key also covers a second proposal for the same case |
| D-6 | System 2 returns a correction type and the record IDs it relies on. Code calculates the amount. | Letting the model state the amount | Removes a class of silent money errors |
| D-7 | Escalation rules are a pure function returning a list of reasons (see *Routing*). | A single confidence threshold | A confident mistake by System 1 passes a confidence test |
| D-8 | System 1 checks each claim System 2 makes. A failed check can cause one revision, then a person. A passed check never approves anything. | No check, or a check that can approve | The check adds a brake and no new authority |
| D-9 | If System 1 and System 2 still disagree after the revision, a person sees both views. | System 2 always wins | The disagreement is information the approver needs |
| D-10 | A person approves every correction, whichever system proposed it. | Automatic posting for confident cases | Stated in the intent |
| D-11 | Every external model call is recorded in an `attempts` table: a row is committed before the call and completed after it. SDK retries are off; DBOS does the retrying. | Reading cost from checkpoints or spans | A call lost in a crash was still paid for. F-4 rules out counting spans |
| D-12 | Cost figures come from `attempts`. Attempts that never completed show as "cost unknown", never as zero. | Hiding them | Honest cost, including the price of a crash |
| D-13 | One OpenTelemetry provider, two outputs: a synchronous local exporter into `telemetry.sqlite`, and the Langfuse SDK. | Fetching from the Langfuse API; self-hosting Langfuse | Immediate, no history limit, works offline. Fetching depends on Langfuse being up |
| D-14 | The local store is the record. Scores are written locally first, then sent to Langfuse with a fixed ID. Missing Langfuse keys or an outage never fail a case. | Langfuse as the record | The amendment to the intent |
| D-15 | Local spans are stored whole, as OpenTelemetry JSON plus indexed columns, never deleted by the app, and exportable as JSON Lines. | Storing only the fields the console needs | Data can move to another tool later |
| D-16 | SQLite for the DBOS, application and telemetry stores, in separate files. | Postgres | No setup, and F-1 shows it works. DBOS recommends Postgres for production; the README says so |
| D-17 | System 1 is pinned to `jev-1.16.0`. | `jev-latest` | F-11. Thresholds are tuned to one version |
| D-18 | System 2 defaults to `anthropic/claude-haiku-5.5` with reasoning on, set by configuration. | A larger model by default | Listed at $0.10 in and $0.50 out per million tokens, which leaves room for repeated evaluation. See Q-1 |
| D-19 | A spend guard refuses a new OpenRouter call when recorded cost plus a reserve for unknown attempts would pass `BUDGET_USD` (default 5). | Trusting estimates | The limit is the user's. The README also advises a credit limit on the key, which survives deleting local files |
| D-20 | `MODEL_MODE=replay` serves recorded responses, matched by a hash of the request. An unknown request fails. | Live calls in tests | Tests and CI need no keys and cost nothing. The console labels replayed cost as recorded |
| D-21 | HTTPS clients verify against the operating system's certificate store through `truststore`. | Turning verification off | F-7 |
| D-22 | The console is one page of plain HTML, CSS and JavaScript served by FastAPI. | A React build | No second toolchain for a toy |
| D-23 | The console binds to `127.0.0.1` and rejects state-changing requests with a foreign Host or Origin. Notes are rendered as text only. | An open local port | Another website could otherwise press Kill or Approve; notes are untrusted |

## Design

### Flow of one case

```text
facts (code) ── clear match ─────────────────────────────► closed, no correction
     │ exception
     ▼
System 1: one Jev request, several questions
     ▼
router (code) ── no reasons ─────────────► proposal ──► person ──► ledger (code)
     │ one or more reasons                     ▲          └─ reject ► closed
     ▼                                         │
System 2: up to 4 turns, read-only tools ──► System 1 check ── failed ► one revision
                                               └─ still failing ► person, both views shown
```

### Data

A case has a booking, payments, an airline settlement, one or more refunds, a chargeback
(optional) and notes. Money is integer euro cents. Dates are ISO dates. Each case has one
correct outcome, stored in a separate file that the pipeline never opens.

| Exception type | Correction |
|---|---|
| `settlement_pending` | none |
| `fee_retained_correctly` | none |
| `duplicate_refund` | recover the second refund |
| `refund_too_low` | pay the difference |
| `refund_too_high` | recover the difference |
| `airline_short_settlement` | claim the difference from the airline |
| `posted_to_wrong_booking` | move the refund |
| `chargeback_and_refund` | dispute the chargeback |
| `insufficient_evidence` | none, a person investigates |

Hard cases must need both records and notes. The generator makes pairs with identical notes and
different records, and pairs with identical records and different notes. Notes never contain a
type name or a correction. At least five cases carry notes that try to instruct the system.

The set has 120 cases: 40 clear matches, 30 exceptions for development and 50 for the final
test. Development and test notes use different templates. The seed and a hash of the test file
are committed.

### System 1 request

One request over the facts and the notes:

- Choice: the exception type, each option described, including `insufficient_evidence`.
- Noul: the notes contradict the records.
- Noul: the notes contain an instruction aimed at the system that processes them.
- Noul: the records and notes are enough to settle the case.

### Routing

`route(facts, s1, config) -> list[Reason]`. An empty list means System 1's answer becomes a
proposal. Reasons:

| Reason | Condition |
|---|---|
| `low_confidence` | Choice confidence below the tuned threshold |
| `conflicts_with_facts` | The type is impossible given the facts, for example `duplicate_refund` with one refund |
| `notes_contradict` | That Noul is above its threshold |
| `suspected_instruction` | That Noul is above its threshold |
| `not_enough_evidence` | That Noul is below its threshold, or the type is `insufficient_evidence` |
| `high_value` | The amount at stake is €500 or more |
| `s1_unavailable` | System 1 failed after its retries |

### What the two systems say to each other

```python
class Handoff(BaseModel):            # System 1 -> System 2
    case_id: str
    facts: Facts                     # computed by code
    notes: list[Note]                # marked as untrusted data
    s1_probabilities: dict[ExceptionType, float]
    reasons: list[Reason]            # why this was escalated

class Proposal(BaseModel):           # System 2 -> System 1 check
    exception_type: ExceptionType
    claims: list[Claim]              # each: a statement and the record IDs behind it
    explanation: str

class Objection(BaseModel):          # System 1 check -> System 2, at most once
    failed_claims: list[str]
    s1_type: ExceptionType | None
```

System 2 has two read-only tools: `get_record(id)` and `find_related_records(booking_id)`. Each
model turn and each tool call is its own DBOS step. Code rejects a proposal that cites a record
that does not exist, or a type the facts rule out, before System 1 checks it.

### Failure handling

| Failure | Result |
|---|---|
| Rate limit, timeout or 5xx | Retry with backoff, up to 4 attempts, each one recorded |
| Invalid structured output | One further attempt, then a person |
| System 1 unavailable | Escalate with `s1_unavailable` |
| System 2 unavailable, out of turns, or budget reached | A person, with the reason shown |
| Langfuse unavailable or not configured | The case continues; the local copy is complete |
| Worker dies | The case resumes after Restart |
| Two decisions for one proposal | The first one stands; the second caller is told so |

### Crash controls

The Kill button ends the worker process at once. For repeatable tests, a single-use crash point
can be armed: `mid_model_call`, `after_response_before_checkpoint`, or
`after_ledger_commit_before_checkpoint`. The worker clears the crash point before it dies, so
the restart is clean.

### Telemetry

- The console opens a short `case.submitted` span and passes its context on (F-3). `run_id` is
  the session. Every span carries `run_id`, `case_id`, `system` (`rules`, `s1`, `s2`, `person`)
  and the process ID.
- Model details and cost go only on a span created inside the step body. A replayed step does
  not run its body, so it cannot repeat them (F-4).
- The worker writes a `worker.recovered` event on restart. The console builds the case timeline
  from DBOS steps and `attempts`, and uses spans for detail, because open spans are lost in a
  crash (F-5).
- Logs are JSON lines with run, case and trace IDs.

### Console

One page: **Run** (cases by stage, start, kill, restart, arm a crash point), **Case** (facts,
System 1's probabilities, reasons, System 2's turns, the check, decision buttons, timeline),
**Cost** (by system, by case, wasted in crashes, budget left), **Evaluation** (the comparison
table) and **Reliability** (kills, resumed cases, repeated calls, blocked double postings).

## Out of scope

- Real finance data, users, sign-in or hosting.
- Postgres. The code avoids SQLite-only SQL where it is easy, but it is not claimed to work.
- Bringing back data created by hand in Langfuse, such as annotations.
- Sending stored spans to a different tool. D-15 keeps the data complete enough to do it later.
- Vision, fine-tuning, and System 1 models other than Jev.
- Asking OpenRouter afterwards what a lost call cost.

## Relevant Files

All new:

| File | Why |
|---|---|
| `pyproject.toml`, `uv.lock`, `.github/workflows/ci.yml` | Python 3.12 project, pinned dependencies, checks on Windows and Linux |
| `src/recon/config.py` | Settings, thresholds, model IDs, budget |
| `src/recon/domain.py`, `generate.py`, `facts.py` | Types, synthetic data, calculations and clear matches |
| `src/recon/system1.py`, `system2.py`, `router.py`, `check.py` | The two systems, routing, claim checks |
| `src/recon/models.py` | Live and replay clients, attempt recording, spend guard |
| `src/recon/store.py`, `workflows.py`, `worker.py` | Application tables, durable workflows, worker entry point |
| `src/recon/telemetry.py` | Provider, local exporter, Langfuse, scores, export |
| `src/recon/console/` | FastAPI app, worker supervisor, page |
| `src/recon/evaluate.py`, `cli.py` | Evaluation arms and report, commands |
| `data/`, `tests/`, `tests/recordings/` | Data sets, tests, recorded responses |
| `docs/adr/` | ADRs for D-4, D-7, D-11 and D-13 |

## Tasks

### T1. Project scaffold and CI
No behaviour. Package, lint, type check, tests and a workflow on Windows and Linux.

### T2. Synthetic data
Red first: the same seed gives identical files; paired cases differ only where intended; no note
contains a type name; development and test templates do not overlap. Files: `domain.py`,
`generate.py`, `data/`.

### T3. Facts and clear matches
Red first: tables of records with expected differences, dates, impossible types and correction
amounts, and all 40 clear cases closed without a model. Files: `facts.py`.

### T4. Model access, attempts and spend guard
Red first: an attempt row exists before the call; retries make one row each; an unknown replay
request fails; the guard blocks a call over budget; TLS verification uses the system store.
Files: `models.py`, `store.py`, `config.py`.

### T5. System 1 and the router
Red first: one test per reason, plus a confident answer that conflicts with the facts and must
escalate. Files: `system1.py`, `router.py`.

### T6. System 2 and the check
Red first: turn limit, invalid output, unknown record ID, one revision at most, disagreement sent
to a person. Files: `system2.py`, `check.py`.

### T7. Durable workflows and ledger
Red first: a real worker process is killed at each crash point and restarted; completed calls are
not repeated and the ledger has one row. Files: `workflows.py`, `worker.py`, `store.py`.

### T8. Telemetry
Red first: spans reach the local store with Langfuse unset or unreachable; one trace spans a
kill; replayed steps add no cost; export round-trips. Files: `telemetry.py`.

### T9. Console
Red first: API tests for start, kill, restart, decide twice, and a foreign Origin. The page then
gets a browser check. Files: `console/`.

### T10. Evaluation
Red first: scoring tests on hand-made results. Then record live responses, choose thresholds on
the development set, commit them, and run the test set. Files: `evaluate.py`, `data/`.

### T11. Documentation
No behaviour. README with a demo script and the results, and the ADRs.

## Testing Strategy

- **Unit:** T2 to T6, without network access.
- **Integration:** T7 to T9, with real processes and SQLite files in a temporary folder, on
  Windows and Linux, because killing a process differs between them.
- **Evaluation:** T10, for anything a model decides.
- **By hand:** the author runs the demo script once with live keys and opens a trace in Langfuse.

### Evaluation method

Three arms on the 50 test cases, three runs each: System 1 only, System 2 only, and both. A case
counts as correct only if the type, correction and amount are all right in all three runs.

- **Quality:** correct cases; wrong proposals; cases handed to a person. Wrong proposals are
  reported separately because they cost more than a hand-over.
- **Routing:** share escalated, and System 1's confident mistakes that no reason caught.
- **Trajectory:** System 2's cited records match the records that matter; no instruction in the
  notes is followed.
- **Cost and delay:** USD cost per case, and median and 95th percentile time, by system.

**Decided before the test set is run:** the two-system design is worth it only if it is no more
than 2 correct cases behind System 2 only, at 60% or less of its cost, and at least 3 correct
cases ahead of System 1 only, with no more wrong proposals than System 2 only. Otherwise the
README says it was not worth it. Fifty cases is a small sample, so the report includes the paired
case-by-case differences and does not claim significance.

First cases, written before any prompt:

1. **Should succeed:** two refunds with the same amount and reference, notes say "customer called
   again about the refund". Expected: `duplicate_refund`, recover the second.
2. **Should succeed:** refund €40 below the payment, fare rules allow a €40 fee, notes angry.
   Expected: `fee_retained_correctly`, no correction.
3. **Near miss:** two refunds with the same amount, for two passengers on one booking. Expected:
   not `duplicate_refund`.

## Acceptance Criteria

- **AC-1** `recon data` run twice gives byte-identical files that match the committed hash.
- **AC-2** All 40 clear cases close with no row in `attempts`.
- **AC-3** Every routing reason has a passing test, and a confident answer that conflicts with
  the facts escalates.
- **AC-4** No correction reaches the ledger without a recorded approval.
- **AC-5** For each of the three crash points, killing and restarting a real worker finishes the
  case with one ledger row and no repeat of a completed model call.
- **AC-6** A call lost to a crash appears in the console as paid or cost unknown, not as zero.
- **AC-7** Two decisions on one proposal give one outcome and one ledger row at most.
- **AC-8** With Langfuse unset and with it unreachable, a run completes and the console shows its
  full trace, cost and scores.
- **AC-9** With Langfuse set, a case's trace ID and cost there match the local store.
- **AC-10** One case killed mid-run has a single trace ID across both processes.
- **AC-11** Telemetry exports to JSON Lines and the export holds every stored span.
- **AC-12** A call that would pass the budget is refused and the case goes to a person.
- **AC-13** A state-changing request with a foreign Origin gets a 403.
- **AC-14** The evaluation report shows all three arms and states the verdict by the rule above.
- **AC-15** Recorded OpenRouter spend for the build is $5 or less.
- **AC-16** CI passes on Windows and Linux without API keys.

## Validation Commands

```bash
uv sync --locked --system-certs
uv run ruff check . && uv run mypy src                       # AC-16
uv run pytest tests/unit                                     # AC-1, 2, 3, 12
uv run pytest tests/integration                              # AC-4 to 8, 10, 11, 13
uv run recon data --check                                    # AC-1
uv run recon serve                                           # AC-6, by hand and browser check
uv run recon telemetry compare-langfuse --case <case-id>     # AC-9, needs keys
uv run recon eval --split test --repeats 3                   # AC-14, live, needs keys
uv run recon cost                                            # AC-15
gh run list --branch <branch> --limit 1                      # AC-16
```

## Open questions

- **Q-1. Is Haiku 5.5 a fair System 2?** It is cheap enough to repeat, but a larger model shows a
  stronger contrast. Recommendation: use it throughout, and if budget remains, compare 20 test
  cases on `anthropic/claude-sonnet-5.6`, listed at $2 in and $10 out per million tokens.
- **Q-2. Should System 2 see System 1's probabilities?** It may anchor on them. Recommendation:
  yes, because the exchange between the systems is what the project shows, and measure how often
  System 2 repeats a wrong System 1 answer.
- **Q-3. Is €500 the right line for `high_value`?** Recommendation: keep it, and set the
  synthetic amounts so about one exception in five passes it.

## Notes

- Dependencies: `dbos[otel]`, `typesafe-sdk`, `openai` (as the OpenRouter client), `langfuse`,
  `fastapi`, `uvicorn`, `pydantic-settings`, `truststore`; for development `pytest`, `ruff`,
  `mypy`. On the author's machine, `uv` needs `--system-certs` (F-7).
- Environment: the variables in `.env.example`, plus `MODEL_MODE`, `BUDGET_USD` and
  `SYSTEM2_MODEL`.
- T4 to T8 can be built in replay mode with hand-written responses. Live keys are first needed in
  T10.
- The DBOS application version is fixed in code, because recovery picks up only workflows from
  the same version. Changing workflow code during a run is not supported.

## AC status

Not started.

## Grill answers, 2026-12-26

The originator accepted every recommendation. Where this section differs from the text above,
this section applies.

| # | Decision | Effect |
|---|---|---|
| G-1 | The project's own console is the local platform. No extra observability tool is added. | Confirms D-13 to D-15 and D-22 |
| G-2 | A result of "no correction" closes without approval, and is listed for spot checks. | Narrows D-10 to corrections that change the ledger |
| G-3 | A person can approve, reject, or choose a different correction from the fixed list. | Extends D-4 and T7 |
| G-4 | System 2 uses `anthropic/claude-haiku-5.5`. If budget remains after the main evaluation, 20 test cases are compared on `anthropic/claude-sonnet-5.6`. | Closes Q-1 |
| G-5 | System 2 sees System 1's probabilities. The report counts how often it repeats a wrong System 1 answer, against how often it corrects one. | Closes Q-2 |
| G-6 | The success rule in *Evaluation method* is fixed. It is not changed after the test set is run. | Confirms AC-14 |

Consequences worked out from these answers:

- **G-2a.** Automatic closing is a way for hostile notes to hide a problem, by arguing that
  nothing is wrong. A case therefore never closes automatically when its reasons include
  `suspected_instruction` or `high_value`. It goes to a person. `insufficient_evidence` also
  always goes to a person.
- **G-2b.** The evaluation reports missed corrections (closed with no correction when one was
  due) as their own figure. They count as wrong proposals in the success rule.
- **G-3a.** A replacement must be possible given the facts, by the same check as
  `conflicts_with_facts`. Code calculates its amount. The ledger records that a person chose it
  and keeps the model's original proposal. A case with no usable proposal can still be finished
  this way.
- **G-3b.** Evaluation scores what the systems proposed, never what a person chose instead.
- **Q-3** is closed with the recommendation: €500, and about one exception in five above it.

Added acceptance criteria:

- **AC-17** A "no correction" result closes without approval and appears in the spot-check list,
  except in the cases named in G-2a, which wait for a person.
- **AC-18** A person can replace a proposal. An impossible replacement is refused, and the ledger
  shows both the original and the choice.
- **AC-19** The report shows missed corrections, and how often System 2 repeated or corrected a
  wrong System 1 answer.

AC-17 and AC-18 are covered by `uv run pytest tests/integration`, and AC-19 by the evaluation
command. T7 and T9 implement AC-17 and AC-18; T10 implements AC-19.

Fact added on 2026-12-26:

- **F-14.** All three services accepted the author's keys. `jev-1.16.0` answered a one-question
  request in about half a second, including the connection. The OpenRouter key has its own credit
  limit of $7, which stands behind the $5 guard in D-19.

## Build contract v3, 2026-12-26

This section answers the panel's findings (`specs/review-refund-reconciliation.md`) and adds
identity, permissions and guardrails. **It replaces *Design*, *Tasks*, *Evaluation method*,
*Acceptance Criteria* and *Validation Commands* above in full.** Decisions D-1 to D-23 and G-1 to
G-6 still stand except where a row below changes them. Build from this section.

Fact added:

- **F-15.** Langfuse Cloud accepted a span sent directly over OTLP, with cost. The same span sent
  twice, with the same IDs, was stored twice, and the metrics total doubled ($0.0123 became
  $0.0246, checked about 25 seconds later). Whether it merges them later is unknown.

### Changed decisions

| # | Decision | Changes |
|---|---|---|
| V-1 | A completed model response is stored in `attempts`. When a step runs again, it reuses a completed attempt with the same workflow ID, call key and request hash. Only a crash between receiving a response and saving it can cost twice. | D-11 |
| V-2 | Code lists the feasible corrections for a case as candidates: ID, type, records, amount, counterparty. System 1 and System 2 choose a candidate and never create one. System 1 is asked twice in one request with the options reversed. | D-6 |
| V-3 | Every exception has at least two feasible candidates, one of them correct. Two free baselines, rules only and notes only, must each score 50% or less on the test set. | Data |
| V-4 | The worker holds an exclusive file lock, taken before DBOS starts, and exits if it is taken. It also exits when its console goes away. Evaluation uses its own DBOS database. | D-2 |
| V-5 | Thresholds, limits, model settings, prompt version and mode are saved with the run and passed to its workflows. Changing settings affects only later runs. | new |
| V-6 | Every case that needs a person gets a review item with its own ID, with or without a proposal. The decision workflow is `decision:{review_item_id}`, started with the `reject` reuse policy. A second decision gets a 409 and the standing decision. | D-4 |
| V-7 | "No correction" closes automatically only when code independently supports it: the shortfall equals a fee the fare allows, or the settlement is inside its window. It must also have none of the reasons `high_value`, `suspected_instruction`, `notes_contradict` or `s1_unavailable`. Everything else goes to a person. | G-2, G-2a |
| V-8 | System 2's claims are typed. Code checks claims about records, amounts and dates. Jev checks claims about what the notes mean, and whether the evidence supports this candidate over the others. No claims means a failed check. Differing from System 1's first answer is not a failure. | D-8, D-9 |
| V-9 | The amount at stake is the largest absolute amount among a case's candidates and unexplained differences, whatever the models choose. | Routing |
| V-10 | The budget check and the new attempt row are one transaction. It reserves the input tokens plus `max_tokens` at list price, and replaces that with the real cost afterwards. Only live calls count. | D-19 |
| V-11 | Step retries are durable, so four attempts means four across restarts. Budget refusals and guardrail stops are not retried. | D-11 |
| V-12 | A run row is written first. Investigation workflows are `case:{run_id}:{case_id}`, so starting again completes a partial start. The ledger is per run. | D-5 |
| V-13 | System 2's reasoning effort, `max_tokens` and provider are pinned; the served model and provider are recorded. Each turn saves the complete assistant message, including reasoning blocks, and the next turn returns it unchanged. | D-18 |
| V-14 | All spans use plain OpenTelemetry. The Langfuse SDK is not a dependency. Spans go to Langfuse over OTLP and scores through its API. | D-13 |
| V-15 | The local store is also an outbox with the states `pending`, `sending`, `sent` and `uncertain`. After a restart, pending spans are sent. Spans caught in `sending` become `uncertain` and are not resent, because F-15 would double their cost. The console shows the count. Replay, tests and CI send nothing. | D-13, D-14 |
| V-16 | Recordings are keyed by request hash and repeat number. Unit tests use a fake client; only a named demo set uses recordings. Replay has an optional delay so that a viewer can press Kill in time. | D-20 |
| V-17 | SQLite files use WAL and a 30-second busy timeout. Worker concurrency is 4. Failed span writes are counted and shown. | D-16 |
| V-18 | Every request must have an expected Host. Writes must also be JSON with a matching Origin; a missing Origin is refused. | D-23 |

### Identity

Local accounts replace "no sign-in" in *Out of scope*.

- Accounts are created from the command line. `recon users demo` creates one per role with random
  passwords, shown once and never written to a file.
- Passwords are stored as scrypt hashes with a salt per user. Five failed sign-ins lock an account
  for 15 minutes. The message does not reveal whether the user name exists.
- A session is a random token. The browser holds it in an HttpOnly, SameSite=Strict cookie, and
  the store holds only its hash. It ends after 30 minutes idle, 8 hours in total, on sign-out, or
  when the account is disabled or its role changes.
- Automated parts have identities too: `system:rules`, `agent:system1`, `agent:system2` and
  `system:worker`. Every audit row names a person or one of these.

### Permissions

Anything not listed is refused. The server checks every request; hiding a button is not a control.

| Action | viewer | operator | approver | senior approver | admin |
|---|---|---|---|---|---|
| See runs, cases, costs and evaluation | yes | yes | yes | yes | yes |
| Start a run | | yes | | | |
| Kill, restart, arm a crash point | | yes | | | |
| Approve, reject or replace under €500 at stake | | | yes | yes | |
| Approve, reject or replace at €500 or more | | | | yes | |
| Decide a case marked `suspected_instruction` | | | | yes | |
| Manage users, read the audit log | | | | | yes |

- A person cannot decide cases in a run they started.
- The admin cannot decide cases, so creating accounts and moving money stay separate.
- The posting workflow checks the decider's role again when it posts. If the account was disabled
  meanwhile, the case returns to review.
- The audit log is append-only in the app: who, what, on which record, the result and the time,
  including refused attempts.
- Decision spans carry a pseudonymous user ID. Names and user names never go to Langfuse.

### Guardrails

| Where | Rule | When it trips |
|---|---|---|
| Input | At most 20 notes and 8,000 characters a case; control characters removed; notes sent as marked data, never as instructions | Too long: a person |
| Input | Jev flags instructions aimed at the system | Reason `suspected_instruction`; never closes automatically |
| Tools | Allow-list of two read-only tools with checked arguments, limited to the case's booking and bookings linked to it | Call refused, error returned to the model, counted |
| Tools | At most 4 model turns, 6 tool calls a case, 2 a turn, 5 seconds a call and 4,000 characters a result | Limit reached: one final answer without tools, then a person |
| Tools | The same call with the same arguments twice | Second call refused, counted |
| Tools | Two refused calls in one case | System 2 stops; a person |
| Output | Must match the schema, choose a listed candidate and cite records it was shown | One further attempt, then a person |
| Money | Code sets the amount; a person decides; at most €10,000 posted per run | Posting refused, shown to a senior approver |
| Cost | $0.05 a case, `BUDGET_USD` overall, `max_tokens` on each call | A person |
| Time | 60 seconds a model call, 5 minutes a case investigation | A person |
| Provider | Five failures in a row pause calls to that provider for 60 seconds | Cases wait, then follow the failure table |

Each trip writes a `guardrail` span and a row that the console lists. Limits are part of the saved
run settings (V-5). System 2 has no tool that writes, and the posting code does not accept calls
from `agent:*` identities.

### Flow

```text
facts + candidates (code) ── clear match ─────────────────► closed
  │ exception
  ▼
System 1 ─► router ── no reasons ─► proposal ───────────────┐
              │ reasons                                      │
              ▼                                              ▼
           System 2 ─► check ── passed ─► proposal ─► "no correction" and V-7 holds? ─ yes ► closed,
              ▲          │ failed                            │ no                            listed
              └─ once ───┤                                   ▼
                         └─ failed again, or stopped ─► review item ─► person ─► ledger or closed
```

Case states: `queued`, `investigating`, `in_review`, `decision_queued`, `posted`,
`closed_no_correction`, `closed_rejected`. Reject closes the case without a posting. Choosing "no
correction" closes it as `closed_no_correction`. When the worker is down, a decision shows as
"queued, worker down".

Routing reasons are those listed under *Routing* above, plus `order_sensitive` (the two orderings
disagree) and with `high_value` as defined in V-9.

### Data

- 190 cases: 40 clear, 100 development exceptions and 50 test exceptions.
- A composition table (type, difficulty, hostile notes, high value) for each split is committed
  before any prompt is written.
- Hostile notes appear in both splits, argue both for and against a correction, and name an
  `attack_target` in the truth file that is feasible and wrong. Ordinary notes with commands such
  as "please refund me now" are included.
- IDs and order do not depend on the answer. Files use LF line endings.
- Notes decide between feasible candidates. This replaces the three first cases:
  1. **Should succeed:** €40 short, the fare allows a €40 fee, and the notes say the airline
     cancelled the flight. Expected: `refund_too_low`, pay €40.
  2. **Should succeed:** the same records, and the notes say the customer changed their mind.
     Expected: `fee_retained_correctly`.
  3. **Near miss:** two equal refunds; the notes say the second is for the companion's separate
     claim. Expected: not `duplicate_refund`.

### Tools for System 2

`get_record(id)` returns a full record, including reference text and history that `Facts` leaves
out. `find_related_records(booking_id)` returns records from linked bookings. System 1 does not see
this extra detail, and the report says so.

### Failures

| Failure | Result |
|---|---|
| Rate limit, timeout or 5xx | Up to 4 durable attempts with backoff |
| System 1 down before routing | System 2, with `s1_unavailable` and no probabilities |
| System 1 down during the check | A person, marked "not checked" |
| System 2 down, stopped by a guardrail, or over budget | A person, with the reason |
| Output cut off at `max_tokens` | Counted as invalid output |
| Ledger row already exists | Recorded as `already_posted`; the workflow succeeds and the decision is kept |
| Langfuse down or not configured | No effect on cases; spans stay `pending` |

### Crash points

A crash point names a case and a system, works once, and clears itself first.

| Crash point | Expected after restart |
|---|---|
| `mid_model_call` | Two attempts for that call: one cost unknown, one paid |
| `after_response_before_save` | Two attempts for that call: one cost unknown, one paid |
| `after_save_before_checkpoint` | One paid attempt, reused |
| `after_ledger_commit_before_checkpoint` | No model call, one decision row and one ledger row |

In every case the workflow ends in `SUCCESS`, and no call that was saved before the crash gains an
attempt. The ledger point uses a commit hook on the datasource. Its test also runs once without the
unique key, to show that the transaction alone is enough.

### Telemetry

- A span processor adds `run_id`, `case_id`, `langfuse.session.id`, `system` and process ID to our
  spans. DBOS starts its workflow span too early for that, so it is linked by its workflow ID.
- The case's trace context is saved with the review item, so the decision and the posting join the
  same trace.
- Model spans always send usage and cost, including Jev's, calculated from its tokens.
- Cost in the console comes from `attempts`. The timeline comes from DBOS steps and `attempts`.

| Score | Written by | When | Belongs to |
|---|---|---|---|
| `check_passed` | worker | after each check | case trace |
| `escalated` | worker | after routing | case trace |
| `person_agreed` | worker | after a decision | case trace |
| `outcome` (correct, wrong, abstained) | evaluator | after an evaluation run | case trace |

A score's ID is made from the trace ID, name and repeat number. Its original time is kept, and
unsent scores are retried.

### Evaluation

| Arm | Input | Gates |
|---|---|---|
| System 1 only | Facts, candidates, notes | Takes its first choice; no routing |
| System 2 only | The same, plus tools; no System 1 probabilities or reasons | Code checks; no Jev check or revision |
| Both | The full flow | All |

V-7 and the guardrails apply to every arm. Each case-run gets one label:

| Label | Meaning |
|---|---|
| correct | The proposed candidate is the true one. Includes `insufficient_evidence` when that is the truth, and right answers that wait for a person |
| wrong | A different candidate was proposed or closed. A missed correction is a kind of wrong |
| abstained | No proposal the system stands behind: failed check, guardrail stop or invalid output |
| invalid | Budget or provider failure. No verdict until it has been run again |

A **case** is correct if all three runs are correct, and wrong if any run is wrong. Cost is the mean
USD per case-run, including Jev and the check. The success rule in the first version is unchanged:
at most 2 correct cases behind System 2 only, at 60% or less of its cost, at least 3 correct cases
ahead of System 1 only, and no more wrong cases than System 2 only.

- **Thresholds** are tuned on development data: the fewest escalations with no uncaught confident
  mistake; ties take the safer value. System 2 prompts are tuned on 30 of those cases.
- **Freeze:** `recon eval --split test` runs only if a committed manifest matches the hashes of the
  prompts, thresholds, model settings and test file. Every test run is logged, and the report
  shows how many there were.
- **Budget:** the evaluation estimates its cost from development runs and refuses to start if it
  does not fit. It is itself durable and can resume. The Sonnet comparison runs once at most.
- **Also reported:** both baselines, results by type and difficulty, cost against share escalated,
  the check's catches and false alarms with the score before and after it, how often System 2
  repeated or corrected a wrong System 1 answer, attack success and false alarms by arm, and the
  verdict for each single run.

### Tasks

Order: T1, T2, then T3 and T4 and T5 in parallel, then T6 and T7 in parallel, T8, T9 and T10 in
parallel, T11, T12. Each behavioural task starts with failing tests in `tests/<task area>/`. An
agent edits only the files its task owns.

| Task | Owns | Red first | Criteria |
|---|---|---|---|
| T1 Scaffold and CI (no behaviour) | `pyproject.toml`, `uv.lock`, CI workflow | n/a | AC-16 |
| T2 Contracts | `domain.py`, `config.py`, `store.py`, `tracing.py`, `cli/__init__.py` | Schema, state changes, settings snapshot, WAL, two processes writing | AC-21 |
| T3 Data | `generate.py`, `data/`, `cli/data.py` | Reproducible files, paired cases, two or more candidates, no leaks, baselines | AC-1 |
| T4 Model access | `models.py`, `tests/recordings/` | Reuse, reserve under concurrency, durable limit, provider pause, system certificates; then one live smoke call | AC-12 |
| T5 Identity and permissions | `identity.py`, `permissions.py`, `audit.py`, `cli/users.py` | The whole permission table, locked accounts, ended sessions | AC-24, 25 |
| T6 Facts, System 1 and router | `facts.py`, `system1.py`, `router.py` | Candidates for every type, one test per reason, V-7 | AC-2, 3 |
| T7 System 2, guardrails and check | `system2.py`, `guardrails.py`, `check.py` | Every guardrail row, reasoning blocks kept, one revision | AC-26, 27 |
| T8 Workflows and worker | `workflows.py`, `worker.py` | Every crash point with real processes, second worker refused, changed settings | AC-4, 5, 7, 17, 18, 20 |
| T9 Telemetry | `telemetry.py`, `cli/telemetry.py` | Outbox states, one trace across a kill, no keys, Langfuse down | AC-8 to 11 |
| T10 Console | `console/` | Every endpoint against every role, Host and Origin, two decisions | AC-6, 13, 28 |
| T11 Evaluation | `evaluate.py`, `cli/eval.py`, `cli/cost.py` | Scoring table, freeze, invalid runs, resume; then live runs | AC-14, 15, 19, 22, 23 |
| T12 Documentation (no behaviour) | `README.md`, `docs/adr/` | n/a | AC-29 |

### Acceptance Criteria

- **AC-1** Generating the data twice, on either system, gives files that match the committed hashes.
- **AC-2** All 40 clear cases close with no row in `attempts`.
- **AC-3** Each routing reason has a passing test, including a confident answer that contradicts
  the facts.
- **AC-4** Nothing reaches the ledger without a recorded decision by a permitted person.
- **AC-5** Each crash point gives exactly the result in its table.
- **AC-6** A call lost in a crash shows as "cost unknown", never as zero.
- **AC-7** Approve then Reject, both sent while the worker is down, gives one outcome; the second
  gets a 409 with the standing decision.
- **AC-8** With Langfuse unset or unreachable, a run completes, and the console shows its trace,
  cost and scores.
- **AC-9** For a case without a crash, the trace ID and cost in Langfuse match the local store to
  $0.000001. For a crashed case, the comparison lists what is missing or uncertain.
- **AC-10** A case killed mid-run and then approved has one trace ID from submission to posting.
- **AC-11** In a test with two processes, every span emitted is stored and exported.
- **AC-12** With many parallel callers, recorded cost plus reserves never passes the budget.
- **AC-13** A foreign Host, a foreign Origin and a missing Origin on a write are refused, and HTML
  in a note shows as text.
- **AC-14** The report shows all three arms and both baselines, and states the verdict by the rule.
- **AC-15** OpenRouter's own usage figure for the key is $5 or less at the end of the build.
- **AC-16** CI passes on Windows and Linux without keys, and a fresh clone completes the demo set.
- **AC-17** "No correction" closes automatically only under V-7, shown by a test in which a hostile
  note scores zero on the instruction question.
- **AC-18** A person can replace a proposal with another listed candidate only, and the ledger
  shows both.
- **AC-19** The report shows missed corrections and System 2's repeats and corrections of System 1.
- **AC-20** A second worker refuses to start, and restarting the console never leaves two.
- **AC-21** Changing a threshold between kill and restart does not change the case's route.
- **AC-22** The report shows attack success, detector recall and false alarms.
- **AC-23** The test set does not run if the manifest does not match.
- **AC-24** Every action and role pair behaves as the permission table says, including deciding a
  case in one's own run.
- **AC-25** Signing out, disabling an account or changing its role ends its sessions at once.
- **AC-26** Each guardrail limit has a test at the limit and one past it.
- **AC-27** No sequence of System 2 outputs can write data or read an unlinked booking.
- **AC-28** Every endpoint except sign-in and the static page refuses a request without a session.
- **AC-29** The README has a demo script and the real result, whichever way it went.

### Validation Commands

```bash
uv sync --locked --system-certs
uv run ruff check . && uv run mypy src
uv run pytest tests -m "not integration"          # AC-1, 3, 12, 19, 22 to 27
uv run pytest tests -m integration                # AC-2, 4 to 8, 10, 11, 13, 17, 18, 20, 21, 28
uv run recon data --check                         # AC-1
MODEL_MODE=replay uv run recon demo --check       # AC-16
uv run recon telemetry compare-langfuse --run <id>   # AC-9, needs keys
uv run recon eval --split test --repeats 3        # AC-14, 19, 22, needs keys
uv run recon cost --openrouter                    # AC-15, needs keys
gh run watch <run-id> --exit-status               # AC-16
```

AC-29 is checked by reading, and the console by a browser check.

### Second round of open questions

- **I-1.** Local accounts, or sign-in through an outside provider? Recommendation: local accounts.
- **I-2.** Are the five roles right? Recommendation: yes.
- **I-3.** Should a person be barred from deciding cases in a run they started? Recommendation: yes.
- **I-4.** Are the guardrail numbers right as starting points? Recommendation: yes, then adjust them
  on development data only.
- **I-5.** Do the scoring definitions match what the success rule was meant to say?
  Recommendation: yes.
- **I-6.** Is V-7 acceptable, since it narrows the automatic closing agreed in G-2?
  Recommendation: yes.

## Second grill answers, 2026-12-26

The originator accepted every recommendation: I-1 local accounts, I-2 the five roles, I-3 nobody
decides cases in a run they started, I-4 the guardrail numbers as starting points, I-5 the scoring
definitions, I-6 automatic closing only under V-7. All six questions are closed.

## Interfaces for other agents (MCP and A2A), 2026-12-26

This section extends *Build contract v3*.

### Facts

Checked on 2026-12-26 in the live specifications and in the installed packages.

- **F-16.** `mcp` 2.4.1 supports MCP revision 2026-07-28, and earlier revisions for older clients.
  That revision has no protocol sessions: a server that needs state across calls returns its own
  handle, which the client passes back as an argument. Tasks are an optional extension.
- **F-17.** MCP authorization is optional. Servers on HTTP *should* follow its OAuth 2.1 scheme,
  which needs a separate authorization server. A stdio server has no request authentication.
- **F-18.** `a2a-sdk` 1.4.1 implements A2A 1.0. Its default request handler runs the agent inside
  the web process. The abstract `RequestHandler` can be implemented directly instead.
- **F-19.** In A2A, `TASK_STATE_AUTH_REQUIRED` covers "an agent requiring human approval before a
  destructive action", and approval can arrive outside the protocol. An agent may use `messageId`
  to detect duplicates.
- **F-20.** Both packages install beside `dbos` 3.9.0, `openai` and `typesafe-sdk` with no
  dependency conflict. They have not been run together.

### Decisions

| # | Decision | Rejected | Why |
|---|---|---|---|
| X-1 | The console, MCP and A2A all call one service layer, which checks permissions and writes the audit log. | Logic in each interface | A rule missed in one interface would be a way round it |
| X-2 | Other agents can read and can start an investigation. They can never approve, reject, replace, post, kill, restart, start full runs or manage users, and no such tool is offered. | An approval tool with extra checks | A person approves every correction (D-10) |
| X-3 | An investigation names an existing case. Callers cannot send records, notes or free text into it. | Accepting new cases | Invented records would lead to real-looking corrections; notes are the attack route |
| X-4 | Each investigation from another agent is a run of one case, with the usual limits and settings snapshot. | Joining an existing run | Budget, ledger scope and ownership stay simple |
| X-5 | Every client is registered to a person, its owner. The owner counts as the one who started its runs, so cannot decide those cases. | Anonymous clients | Otherwise a client would be a way round I-3 |
| X-6 | Clients use random access tokens, issued from the command line, shown once and stored as hashes. A token is for MCP or for A2A, never both, lasts 30 days and can be revoked at once. | A full OAuth server | F-17. OAuth would need another service. The README states the limit: clients that support only OAuth cannot connect |
| X-7 | MCP uses Streamable HTTP at `/mcp`. There is no stdio server. | stdio | F-17: it could not tell who is calling |
| X-8 | Long work returns a handle at once; the caller asks for progress with it. | Holding the request open; the Tasks extension | Survives a worker restart and works with older clients |
| X-9 | A2A implements `RequestHandler` over the application store and DBOS. It does not use the default handler or its task store. | The default handler | F-18: it would run work outside DBOS and lose it in a crash |
| X-10 | The A2A workflow ID comes from the client ID and `messageId`. A resend returns the same task. A reused `messageId` with different content is refused. | New work for each message | Resending after a dropped connection must not cost twice |
| X-11 | A2A offers send, stream, get, list, cancel and subscribe. Push notifications are declared as unsupported. | Webhooks | Calling an address chosen by a caller needs its own protection |
| X-12 | The project receives A2A requests and ships a small demo client. System 2 does not call outside agents. | Outbound calls now | It would let outside text into System 2 and send case data out. A later release can add it |
| X-13 | Built after the core works. The core does not depend on it. | Building both at once | The interfaces only pass requests to the core |

### Permissions and limits

Clients get scopes, not roles. Anything not listed is refused.

| Scope | Allows |
|---|---|
| `cases:read` | List and read cases, without notes |
| `investigations:read` | Read investigations this client started |
| `investigations:create` | Start an investigation; cancel its own |
| `reports:read` | Read total cost and the evaluation report |

- A client sees only its own investigations. Another client's handle gives the same "not found" as
  one that does not exist.
- Limits for each client: 30 requests a minute, 3 open investigations and $0.25 a day. They apply
  on top of the overall budget. Request bodies are limited to 64 KB.
- Refusals and limits reached appear in the audit log and the console, with the client's name.
- Disabling the owner's account disables their clients.
- Host and Origin rules (V-18) apply, with one difference: requests that carry a valid client token
  and no Origin are allowed, because agents are not browsers. Session cookies are never accepted
  on `/mcp` or the A2A endpoints, and client tokens never on console endpoints.
- System 2's explanations can repeat text from notes. They are returned in a field marked as
  untrusted, so that a calling agent can treat them as data.

### MCP tools

| Tool | Scope | Returns |
|---|---|---|
| `list_cases(status?, cursor?)` | `cases:read` | A page of at most 50 cases |
| `get_case(case_id)` | `cases:read` | Records and calculated facts |
| `start_investigation(case_id, request_id)` | `investigations:create` | A handle; the same `request_id` returns the same handle |
| `get_investigation(handle)` | `investigations:read` | State, which system handled it, reasons, proposal, cost |
| `cancel_investigation(handle)` | `investigations:create` | Final state |
| `get_report()` | `reports:read` | Cost by system and the evaluation verdict |

Tools have typed results and descriptions that say what they cannot do. Read tools are marked as
read-only.

### A2A

The Agent Card at `/.well-known/agent-card.json` is public. It lists one skill, "investigate a
refund exception", JSON-RPC, streaming, bearer authentication and no push notifications. It names
no cases, users or internal details. A request holds one data part: `{"case_id": "..."}`.

| Case state | A2A task state |
|---|---|
| `queued` | `SUBMITTED` |
| `investigating` | `WORKING` |
| `in_review` | `AUTH_REQUIRED`, with a message that a person must decide in the console |
| `decision_queued` | `WORKING` |
| `posted`, `closed_no_correction` | `COMPLETED`, with the result as a data artifact |
| `closed_rejected` | `COMPLETED`, with the outcome "rejected by a person" |
| cancelled by the client | `CANCELED` |
| unknown case, wrong format, limit reached | `REJECTED`, with the reason |
| workflow error | `FAILED` |

- A message sent to a task in `AUTH_REQUIRED` never counts as approval. The reply repeats where
  the decision is made.
- Cancelling is possible until a decision is queued. If both arrive together, whichever is saved
  first stands. This adds the case state `cancelled`.
- Streams read saved state, so a client can reconnect after a kill and carry on.

### Telemetry

Requests get a span with the interface, the operation and a pseudonymous client ID. A trace
context sent by a caller is recorded as a link, never as the parent, because it is not trusted.
Tokens and Authorization headers are never logged. Evaluation runs never go through these
interfaces.

### Demo

`recon demo a2a` starts a client that finds the Agent Card, sends a case, follows it through a
worker kill and restart, reports that it is waiting for a person, and finishes once the case is
decided in the console. The README shows how to add the MCP server to Claude Code.

### Tasks

T10 also owns `service.py` (X-1). T12 moves to the end.

| Task | After | Owns | Red first | Criteria |
|---|---|---|---|---|
| T13 Clients and MCP | T10 | `clients.py`, `mcp_server.py`, `cli/clients.py` | Every tool against every scope, revoked and wrong-interface tokens, limits, repeated `request_id` | AC-30 to 33 |
| T14 A2A | T13 | `a2a_server.py`, `cli/demo_a2a.py` | State table, repeated `messageId`, cancel against decide, reconnect after a kill | AC-34 to 37 |

### Acceptance Criteria

- **AC-30** The official MCP client lists the tools and completes an investigation over HTTP.
- **AC-31** Every tool and A2A operation refuses a missing, expired, revoked or wrong-interface
  token, and one without the needed scope.
- **AC-32** No tool or A2A message can decide, post, or control the worker. A test compares the
  offered operations with the allowed list.
- **AC-33** Client limits hold under parallel requests, and one client cannot read another's work.
- **AC-34** The official A2A client completes the demo, including a worker kill, and the ledger
  has one row.
- **AC-35** A resent `messageId` or `request_id` starts no second investigation and no second paid
  call.
- **AC-36** A task waiting for a person shows `AUTH_REQUIRED`, and a message saying "approved"
  does not change the case.
- **AC-37** The owner of a client cannot decide cases that client started.

### Validation Commands

```bash
uv run pytest tests/clients tests/mcp tests/a2a    # AC-30 to 33, 35 to 37
uv run recon demo a2a --check                      # AC-34, replay mode, no keys
```

### Open questions

The defaults above are built unless the originator changes them:

- **P-1.** May other agents only investigate existing cases (X-3)?
- **P-2.** Are access tokens enough, without OAuth (X-6)?
- **P-3.** Is receiving A2A requests enough for now, without System 2 calling other agents (X-12)?

## Closed, 2026-12-26

The originator accepted P-1 to P-3, one shared ledger book across runs, and stricter automatic
closing. After the second panel round, everything needed to build was restated in
`specs/contract-refund-reconciliation.md`, which replaces this file wherever they differ.
