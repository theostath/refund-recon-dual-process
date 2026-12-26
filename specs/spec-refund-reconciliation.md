# Spec: refund reconciliation with System 1 and System 2

Intent: `specs/intent-refund-reconciliation.md` · Status: grilled v2 · 2026-12-26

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
