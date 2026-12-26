# T10 interface

What the T10 tests assume of `src/recon/service.py`, `worker.py`, `workflows.py` and `cli/worker.py`.
T11 to T15 build on it. `§n` is a section of `specs/contract-refund-reconciliation.md`. **[C]** marks
something the contract does not say; the reason is under [Choices made here](#choices-made-here).
Tables, states and errors are those of `tests/t02_contracts/INTERFACE.md`.

## `recon.service`

```python
class Service:                                   # one for each process; may be used from several threads
    def __init__(self, settings: Settings, *, cases: Sequence[RefundCase] | None = None) -> None
    def close(self) -> None

    # People, and the evaluation
    def start_run(self, *, actor: str, case_ids: Sequence[str] | None = None,
                  model: str | None = None, effort: str | None = None) -> RunStart
    def start_evaluation(self, *, case_ids: Sequence[str], snapshot: RunSnapshot, book_id: int,
                         arm: Literal["system1", "system2", "both"] = "both", repeat: int = 0,
                         split: str | None = None, manifest_hash: str | None = None) -> RunStart
    def decide(self, *, actor: str, review_item_id: str, decision: Decision) -> None
    def cancel_case(self, *, actor: str, run_id: str, case_id: str) -> None
    def open_book(self, *, actor: str) -> int
    def arm_crash_point(self, *, actor: str, name: str, case_id: str,
                        system: Literal["system1", "system2"] | None = None) -> None
    def get_case(self, *, actor: str, run_id: str, case_id: str,
                 until: Collection[CaseState] = (), timeout: float = 0) -> CaseView

    # Outside clients
    def start_investigation(self, *, token: str, interface: Interface, case_id: str,
                            request_key: str) -> Investigation
    def get_investigation(self, *, token: str, interface: Interface, handle: str,
                          timeout: float = 0) -> Investigation
    def cancel_investigation(self, *, token: str, interface: Interface, handle: str) -> None

class ClientLimit(Exception)                     # .limit: "active", "waiting" or "daily"
class RequestMismatch(Exception)                 # a request key used again for another case
```

- **The service creates the application database if it is missing.** `cases` are the cases that can
  be started; `None` is `load_served()`. Nothing in T10 reads the truth.
- **Every function checks the permission itself**, in the transaction that does the work: `require`,
  `require_decision`, or `authorize` with the scope `investigations:create` (start, cancel) or
  `investigations:read`. `get_case` needs `view`. Errors of `store`, `permissions`, `clients` and
  `models` pass through: a `StateConflict` is a 409.
- **After its commit**, a start or decision is queued in DBOS and marked. If that fails, or DBOS has no
  tables yet, the call still succeeds and the worker queues the work (§4).
- **`start_run`** takes all cases without `case_ids`, and skips those that are open or posted. An
  unknown case is `NotFound`, and nothing starts. Every start goes through `choose_system2`, also for
  the default model. An outside start always gets the default.
- **`start_evaluation`** is for T15: no permission, `started_by` is `cli:local`, unavailable cases are
  refused. The caller opens the book. The values are saved in `runs`, and `repeat` is that of every `Call`.
- **`arm_crash_point`**: one of the four names of §4. `system` is needed for the first three, and must be
  `None` for the ledger's, which is saved with the system `posting`; anything else is a `ValueError`
  that says "crash point".
- **`until` and `timeout`**: `get_case` returns once the state is one of `until`, or after `timeout`
  seconds with the case as it is. `get_investigation` waits in the same way for `in_review`, a final
  state or a refusal.
- **Audit**, besides the store's rows: `crash_point.arm` with the case ID as target, and `decision.void`
  by `system:worker` with target `decision:{item}` and detail `{"reason": …}`.

Frozen dataclasses:

| Class | Fields |
|---|---|
| `CaseView` | `run_id`, `case_id`, `state`, `model`, `effort`, `reasons` (tuple), `cause` and `proposed_candidate_id` of the newest review item, `review_item_id` (`None` unless it is open), `error`, `trace_id`, `active_ms`, `attempts: tuple[Attempt, ...]` in the order of `started_at`, `cost_nusd` (what is known), `unknown_costs` (how many attempts have no known cost) |
| `Attempt` | `id`, `purpose`, `turn`, `revision`, `output_try`, `attempt_number`, `process_id`, `status`, `model`, `reserve_nusd`, `cost_nusd: int \| None` |
| `Investigation` | `handle` (the run ID), `case_id`, `refused: "unknown" \| "open" \| "posted" \| None`, `state`, `candidate: Candidate \| None` (the final or else the proposed one), `reasons`, `check` (the status), `cost_nusd`, `unknown_costs`. Never free text (§7) |

**Starting for a client.** In one write transaction and this order:

1. `authorize`.
2. A known request key gives the same investigation, also when a limit is reached, or `RequestMismatch`.
3. A case that is unknown, open or posted is **refused**: no error and no run, but a `client_requests` row
   with `outcome`, so that a repeat gives the same answer [C]. Cancelling it is a `StateConflict`.
4. The limits. `active`: 3 `queued`, `investigating` or `decision_queued`. `waiting`: 10 `in_review`. `daily`:
   what the client's live attempts cost today (UTC, unknown costs at their reserve), plus, for each active
   investigation, what is left of its $0.05, plus $0.05 for this one, may equal $0.25 but not pass it [C].
   `ClientLimit` stores nothing.
5. The run, with the ID of `outside_run_id`, and the request with `reserve_nusd` 50000000.

Someone else's handle and an unknown one give the same `NotFound`.

## `recon.worker`

```python
class WorkerRunning(Exception)
def run_worker(settings: Settings, *, cases: Sequence[RefundCase] | None = None,
               recordings: Path | None = None, record: bool = False,
               replay_delay_seconds: float = 0,
               transport: httpx2.BaseTransport | None = None, queue_seconds: float = 30,
               send_seconds: float = 5, retry_seconds: float = 1,
               stop: threading.Event | None = None) -> None
def running_worker(settings: Settings) -> int | None      # the process ID of the one that runs
```

`recon worker [--recordings DIR [--record]] [--replay-delay SECONDS]` runs it in the foreground with
`load_settings(Path(".env"))`. Exit code 0 after a stop, and another with one line on stderr if a worker
is running.

- **Models without keys.** With `MODEL_MODE=replay` the answers come from `recordings`. `transport` is handed
  to `ModelAccess`. The tests pass a fake one to `run_worker` from their own script, so no setting or
  environment variable can put fake answers into the real program.
- **Recording.** With `record`, a live worker also writes each answer to `recordings`, for T11. `--record` without
  `--recordings`, or in replay mode, prints one line on stderr and gives another exit code than 0.
- **One worker for a data folder**, by an operating-system lock taken before anything else is touched. It
  ends with the process, so a lock file that is left over means nothing. A worker tries for about a second
  before it raises `WorkerRunning`, because `running_worker` may take the lock for a moment to look.
- **Then**: `init_db`, `start_telemetry`, `trace.set_tracer_provider`, `make_sender`, `recover` once, DBOS, the
  first look for work without a workflow, and again every `queue_seconds`. `send_due` runs every
  `send_seconds` in a thread of its own. `application_version` and `executor_id` are fixed.
- **Stop**: `stop`, Ctrl+C, SIGTERM, or on Windows `CTRL_BREAK_EVENT` to a process started with
  `CREATE_NEW_PROCESS_GROUP`. `run_worker` returns within 5 seconds, also while a provider does not
  answer. Such a call keeps its thread, so a program must then end itself with `os._exit`, as the
  command does. The case goes on at the next start, and that attempt's cost is unknown.
- **Process IDs.** On Windows the `python.exe` of a virtual environment is a launcher with the worker as
  its child, so `Popen.pid` is not the worker. `running_worker` is right. Ending the launcher ends the
  worker, but slightly later.
- **The budget** is `settings.budget_nusd` of the worker process, not of the run.

## How a case goes

| When | State | Review cause |
|---|---|---|
| Clear match, before any model | `closed_match` | |
| `check_input` has a cause | `in_review` | `input_limit` |
| `route(...).action` is `close` | `closed_no_correction` | |
| `route(...).action` is `review` | `in_review` | `approval` [C] |
| System 2 ended with a cause | `in_review` | that cause |
| It passed its check and `may_close(...)` holds | `closed_no_correction` | |
| It passed its check otherwise | `in_review` | `approval` |
| Any other error, `UnknownRequest` in either system included | `in_review` | `workflow_error` |

- `cases.error` has the text of an unexpected error, or the outcome's `detail`. For `UnknownRequest` it is that
  error's message, no attempt is made, and `s1_unavailable` is not a reason.
- Any other `ModelError` of System 1 left after its retries gives `s1_unavailable`, and System 2 is asked.
- The review item has System 1's choice, or System 2's last proposal.
- **Arms** [C]: `system1` stops after the router with its first choice as the proposal, cause `approval`, or
  `s1_unavailable` without an answer. `system2` starts without System 1 and with `use_jev=False`. Neither closes a
  case, and neither records `escalated`.
- **A model step** has `limits.model_attempts` durable attempts, waiting `retry_seconds` and then twice as long
  each time. Only errors with `retryable` are tried again. `ProviderPaused` waits for `retry_after_seconds` and
  uses up no attempt.
- **Active time** is what the attempts of a step took, by a monotonic clock, saved with the step. Waiting and downtime are
  not in it. `cases.active_ms` is kept up to date.
- **Before each step, and in each transaction**, a case that is no longer `investigating` stops the workflow,
  which ends with `SUCCESS`, saves no result and asks nothing more.
- **Guardrail rows** are written once, in the transaction that saves the step, each with a span
  `guardrail` that has `place`, `rule` and `action`. Besides T8's events:

| `place` | `rule` | `action` | When |
|---|---|---|---|
| `time` | `call_timeout_seconds` | `stopped` | a `ProviderError` without a status after at least that long; once an attempt [C] |
| `provider` | `provider_failures` | `paused` | the case met a paused provider; once for each wait |

**A decision.** One datasource transaction reads the decision, calls `require_decision` for the person who
decided, and `finish_decision` with the snapshot's `book_limit_cents`. `PermissionDenied` (its code) and
`BookLimitExceeded` (`book_limit`) void the decision there. After any other error, a second transaction
voids it with `workflow_error` and saves the error on the case.

**Crash points.** The worker ends itself with `os._exit` and a code other than 0. A model point fires at the first call whose
`purpose` is the armed system. It is marked `cleared_at` and committed before the exit; the ledger's is
cleared in the posting transaction itself.

**Traces.** `case.start` is a root span for each case, made by the service if tracing is on in its process, or else the worker's
first span is the root. `cases.traceparent` is saved with it, and everything later has it as parent.
`case.decide` and `case.post` are the other fixed names. `bind` has the workflow ID in the worker.

**Scores**: `escalated` when the router has run; `check_passed` when a check passed or failed; `person_agreed` when a decision
on a proposal was carried out: true for `approve`, false otherwise.

## For later tasks

- **T11, T12**: start `recon worker` as a process of its own. Create the `Service` first, so that the database exists.
- **T13, T14**: `Investigation` has all that may leave. Requests a minute, streams and sizes are yours. Check a stream's token with
  `get_investigation` for each event.
- **T15**: use a data folder of its own, `run_worker(..., cases=...)`, and set `stop` when every case is in review or closed.
- DBOS deletes a workflow's rows in `datasource_outputs` when it completes. Do not build on them.

## Choices made here

1. **Two views**, one for people and one for clients, so that text cannot reach a client by mistake. A page that
   needs more reads the store.
2. **Clients give their token, not a `Grant`**: a grant must not be kept, and the check belongs in the transaction.
3. **A refused start is remembered**, because A2A shows it as a task in state `REJECTED`.
4. **The daily limit counts the larger of reserve and cost** for active cases, so nothing is counted twice.
5. **`approval`** is one cause for all ordinary cases: the reasons say why it is not closed.
6. **The arms are here**, since T15 would otherwise write retries, spans and guardrail rows again.
7. **A slow call is known by its length**: `ProviderError` does not say whether it was a timeout or a refused connection.
8. **`running_worker`** exists because a console that restarts cannot know a worker that it did not start.
9. **Changing `BUDGET_USD` needs a restart** of the worker, which reads its settings once.
