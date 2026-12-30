# T12 interface

What the T12 tests assume of `src/recon/console/`, `src/recon/supervisor.py` and `src/recon/cli/serve.py`.
T13 and T14 build on it. `§n` is a section of `specs/contract-refund-reconciliation.md`. **[C]** marks something
the contract does not say; the reason is under [Choices made here](#choices-made-here). `Service`,
`recon worker` and `running_worker` are those of `tests/t10_workflows/INTERFACE.md`.

Two people build this: one writes everything in Python, the other `console/static/`. The [API](#the-api) is what
they share. The page's author needs [Every request](#every-request), the API and [The page](#the-page).

## `recon.console.app`

```python
def create_app(settings: Settings, *, supervisor: Supervisor | None = None,
               cases: Sequence[RefundCase] | None = None,
               interfaces: Sequence[Mountable] | None = None, port: int = 8000,
               saved_cases: Collection[str] | None = None) -> FastAPI

@dataclass(frozen=True)
class Shared:                       # what T13 and T14 get
    settings: Settings
    service: Service
    engine: Engine                  # the application database
    hosts: frozenset[str]           # {"127.0.0.1:8000", "localhost:8000"}

class Mountable(Protocol):          # a module of `recon.interfaces`
    def mount(self, app: FastAPI, shared: Shared) -> AbstractAsyncContextManager[object] | None: ...
```

- **It opens no socket and starts no worker.** The tests call it with `starlette.testclient.TestClient`. Several apps
  can exist in one process. `supervisor=None` is `Supervisor(settings)`; the tests also pass an object of their own
  with the three methods below. `cases=None` is `load_served()`: the cases that can be started, and whose records can
  be shown.
- **It makes one `Service`.** Everything that changes something goes through it, except the worker's two routes.
  What it lacks are read functions in `recon/console/`, which check `view` in the same read transaction.
- **Lifespan.** At the start `start_telemetry(settings)`, so that the start and the decision of a case are in its trace;
  at the end `Telemetry.close()`, `Service.close()`. The worker is left alone.
- **Interfaces.** `None` is `load_interfaces()`. Each one's `mount` is called once, in order, after the console's own
  routes. If it returns an async context manager, the lifespan enters it at the start and leaves it at the end, in the
  same task. MCP's session manager needs that.
- **FastAPI's own extras are off**: `docs_url`, `redoc_url`, `openapi_url` are `None`, and
  `telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False}` (F-22).
- A route is found by the tests with `fastapi.routing.iter_route_contexts(app.routes)`. In this version, `app.routes`
  alone does not show the routes of an included router. **A route that the tests' table does not know fails.**

## Every request

Checked in this order. Later problems are only looked at if the earlier checks passed.

1. **Host** is in `hosts`, on every path. Otherwise 400 `host`.
2. **Origin**: if there is one, it is `http://` and the request's own `Host`, on every path and method. A `POST` below
   `/api` without one is refused as well. 403 `origin`. Cookies do not depend on the port, so another local program
   on another port is stopped here and not by `SameSite`.
3. **Every `POST` below `/api`** has the content type `application/json` (parameters such as `charset` are allowed), or
   415 `content_type`, and a body of at most 65,536 bytes, counted as it arrives, or 413 `too_large`. A route
   without fields takes `{}`.
4. **Session**, for everything below `/api` except `/api/sign-in`: 401 `signed_out`. A client token, in the
   `Authorization` header or as the cookie, is the same as nothing.
5. The body and the parameters: 422 `invalid`.
6. The role: 403 `role`, before anything is looked up. Every read except `/api/me` asks for `view`, although every role has it today.
7. The rest: 403 with another code, 404, 409 and a 422 of the service, in any order.

Rules 1 and 2 hold for mounted interfaces too, except that a missing Origin, the content type, the size and the token are
theirs to check. The console's middleware must not collect or resize their answers (F-21): it streams.

**The session cookie** is `recon_session`: `HttpOnly`, `SameSite=Strict`, `Path=/`, no `Domain`, and no `Secure`, because the
console is plain HTTP on the loopback address.

**Activity** [C]. A session ends after 30 minutes without activity. A `POST` counts as activity. A `GET` counts only if it
has the header `X-Recon-Action: 1`, which the page sends when a person clicked or typed something and never for its
polling. Without it `check_session(touch=False)` is used, so a forgotten header ends a session early and never keeps one alive.

**Headers of every answer**, also of a 400, a 404 and a 500 (Starlette answers a 500 outside the other middleware):

| Header | Value |
|---|---|
| `Content-Security-Policy` | `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'` |
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `no-referrer` |
| `Cache-Control` | `no-store` below `/api`; `no-cache` for the page |

There is no CORS header.

**Errors** below `/api`, all of them, have one shape. `message` is a sentence that the page can show. `state` is only there
for `conflict`.

```json
{"error": {"code": "conflict", "message": "This case is already decided.", "state": "decision_queued"}}
```

| Status | `code` | When |
|---|---|---|
| 400 | `host` | see above |
| 401 | `signed_out` | no session, or one that has ended |
| 401 | `refused` | `sign-in` only; the message is that of `SignInRefused` |
| 403 | `origin` | see above |
| 403 | `role`, `inactive`, `own_run`, `own_client`, `needs_senior` | `PermissionDenied`, with its code and message |
| 404 | `not_found` | `store.NotFound`, and a path below `/api` that does not exist |
| 405 | `method` | the path exists with another method |
| 409 | `conflict` | `store.StateConflict` |
| 409 | `no_worker` | nothing to kill |
| 409 | `question_open` | `store.QuestionOpen`: this person already waits for an answer |
| 409 | `replay` | `service.QuestionsOff`: no questions in a replay |
| 429 | `question_limit` | `store.QuestionLimit`, for the case or for the day |
| 413, 415 | `too_large`, `content_type` | see above |
| 422 | `invalid` | the body or a parameter is not as described; an unknown field; `InvalidCall`, `InvalidDecision`, and `ValueError` of `arm_crash_point` |
| 503 | `worker_failed` | `WorkerFailed` |
| 500 | `internal` | anything else; the message says nothing about it |

A 422 names the fields and never repeats what was sent: it could be a password. FastAPI's own 422 does repeat it.

**No answer has** a key, a token, a password or its hash, or an absolute path of this machine. Error texts that were saved with a
case or an attempt can have a path: `recon.demo_report.problem_text` cuts them. Notes and model text are not touched.

## The API

All answers are JSON objects. A successful one has status 200. IDs are strings; money is an integer in **cents** (`*_cents`) or
**billionths of a dollar** (`*_nusd`); times are integer milliseconds since 1970 UTC (`at`, `*_at`). A field that has no
value is there and `null`. In a request, `null` and a missing field are the same.

**An unknown cost** is `null` on its attempt. Everywhere else, `cost_nusd` is the sum of what is known and `unknown_costs`
the number of attempts whose cost is not. They are always side by side (AC-6).

**Actor**: `{"id": "user:6e9b…", "name": "demo-operator"}`. `id` is the actor of the audit log; `name` is the username, or the
client's name, or `null` for `system:*`, `agent:*` and `cli:local`.

| Method and path | Who (§6) | |
|---|---|---|
| `GET /` , `GET /static/{path}` | anyone, no session | [the page](#the-page) |
| `POST /api/sign-in` | anyone, no session | `{"username", "password"}` |
| `POST /api/sign-out` | every role | ends this session and deletes the cookie; gives `{}` |
| `GET /api/me` | every role | who is signed in |
| `GET /api/options` | every role | what a run can be started with |
| `GET /api/summary` | every role | totals, worker, telemetry |
| `GET /api/runs` | every role | the runs |
| `GET /api/cases` | every role | the cases of a run, or all that wait |
| `GET /api/runs/{run_id}/cases/{case_id}` | every role | everything about a case |
| `GET /api/runs/{run_id}/cases/{case_id}/questions` | every role | one's own questions about a case |
| `GET /api/audit` | admin | the audit log |
| `POST /api/runs` | operator | start a run |
| `POST /api/runs/{run_id}/cases/{case_id}/cancel` | operator | cancel a case |
| `POST /api/runs/{run_id}/cases/{case_id}/questions` | every role, by the action `ask` | ask about a case |
| `POST /api/books` | operator | open a book |
| `POST /api/crash-points` | operator | arm a crash point |
| `POST /api/worker/kill` | operator | end the worker at once |
| `POST /api/worker/restart` | operator | start a worker if none runs |
| `POST /api/reviews/{review_item_id}/decision` | approver, senior approver | decide |

Accounts and clients are managed with `recon users` and `recon clients` only.

### Signing in

`POST /api/sign-in` and `GET /api/me` give the same. `can` holds the actions of `recon.permissions` that the role allows,
sorted, so that the page needs no table of its own.

```json
{"user": {"id": "user:83c3…", "name": "demo-approver"}, "role": "approver", "can": ["ask", "decide", "view"]}
```

A refused sign-in is the same answer whatever the reason was: unknown name, wrong password, locked, disabled.

### `GET /api/options`

```json
{"mode": "live",
 "models": [{"id": "anthropic/claude-haiku-5.5", "provider": "anthropic", "default": true,
             "efforts": ["low", "high"], "case_limit_nusd": 50000000,
             "input_nusd_per_token": 100, "output_nusd_per_token": 500}],
 "default_effort": "low",
 "crash_points": [{"name": "mid_model_call", "systems": ["system1", "system2"]},
                  {"name": "after_ledger_commit_before_checkpoint", "systems": []}],
 "case_ids": ["case-07e5ff12", "case-f3f649a4"],
 "clear_case_ids": ["case-07e5ff12"],
 "saved_case_ids": ["case-f3f649a4"]}
```

`models` is `SYSTEM2_MODELS` in its order, and `crash_points` are the four of §4 in theirs. `mode`, `default` and
`default_effort` are what a run started now gets without a choice. `case_ids` are the cases that can be started.

- `clear_case_ids`: those whose records agree (`Facts.clear_match`), so that no model is asked, in either mode.
- `saved_case_ids`: those with saved answers, for the default model and effort only. It is `null` in live mode, and in replay mode if
  `create_app` got `saved_cases=None`: nobody knows then. Both lists are in the order of `case_ids` and have no other case.

### `GET /api/summary`

The page polls it. Totals are over all runs of the data folder.

```json
{"mode": "live",
 "waiting": 2,
 "budget": {"limit_nusd": 5000000000, "cost_nusd": 4283006, "unknown_costs": 1, "reserved_nusd": 3316700},
 "models": [{"model": "jev-1.16.0", "mode": "live", "attempts": 9, "cost_nusd": 882522, "unknown_costs": 0}],
 "book": {"id": 1, "opened_at": 1798325431000, "opened_by": {"id": "system:init", "name": null},
          "entries": 2, "posted_cents": 74510, "limit_cents": 1000000},
 "worker": {"process_id": 6512},
 "crash_points": [{"name": "mid_model_call", "case_id": "case-f3f649a4", "system": "system2",
                   "armed_by": {"id": "user:6e9b…", "name": "demo-operator"}, "armed_at": 1798325431470}],
 "telemetry": {"delivery": "on", "spans": 120,
               "span_states": {"pending": 0, "sending": 0, "sent": 118, "uncertain": 1, "failed": 1},
               "score_states": {"pending": 0, "sending": 0, "sent": 9, "uncertain": 0, "failed": 0},
               "failed_writes": 0, "last_error": null}}
```

- `waiting`: cases in state `in_review`, of any run.
- `budget`: live attempts only, because a replayed call costs nothing. `reserved_nusd` is the reserve of those with an unknown
  cost: known cost and reserve together are what §4 holds against the limit. The limit is that of the console's settings.
- `models`: one row for each model and mode, sorted by model and then mode. Its rows cover every attempt.
- `book`: the current one. `limit_cents` is that of the console's settings [C].
- `worker.process_id` is `null` if none runs. `crash_points` are those not used yet.
- `telemetry`: `read_status` and `delivery(settings)`.

### `GET /api/runs`

`{"runs": [Run, …], "total": 3}`, the newest 100 first; `total` counts all of them.

```json
{"run_id": "f750708c…", "kind": "full", "created_at": 1798325431479,
 "started_by": {"id": "user:6e9b…", "name": "demo-operator"},
 "book_id": 1, "model": "anthropic/claude-haiku-5.5", "effort": "low", "mode": "live",
 "cases": 5, "states": {"posted": 1, "in_review": 4}, "posted_cents": 70510,
 "cost_nusd": 2014454, "unknown_costs": 1}
```

`states` has only states that a case of the run is in. `posted_cents` is what the run's cases put in the ledger.

### `GET /api/cases`

| Query | Cases | `run` |
|---|---|---|
| none | those of the newest run that has any: a run can be empty if every case was skipped | that Run, or `null` if there is none |
| `run=ID` | those of that run; unknown is a 404 | that Run |
| `waiting=true` | every case in `in_review`, of any run | `null` |

Both together are a 422. The answer is `{"run": Run | null, "cases": [CaseRow, …]}`, ordered by run (newest first), then case ID. The
number of queries does not depend on the number of cases, here and for `/api/runs`.

```json
{"run_id": "f750708c…", "case_id": "case-f3f649a4", "book_id": 1,
 "model": "anthropic/claude-haiku-5.5", "effort": "low", "mode": "live",
 "state": "posted", "created_at": 1798325431479, "updated_at": 1798325445573,
 "reasons": ["high_value"], "cause": "approval", "review_item_id": null, "waiting_since": null,
 "amount_at_stake_cents": 70510,
 "proposed": {"id": "c-b393…", "type": "posted_to_wrong_booking", "record_ids": ["refund-df5d5ebc"],
              "amount_cents": 70510, "counterparty": null, "target_record_id": "booking-4051e328"},
 "final": {"id": "c-b393…", "type": "posted_to_wrong_booking", "record_ids": ["refund-df5d5ebc"],
           "amount_cents": 70510, "counterparty": null, "target_record_id": "booking-4051e328"},
 "posted_cents": 70510, "closed_without_person": false, "check": "passed", "error": null,
 "attempts": 6, "cost_nusd": 2014454, "unknown_costs": 1}
```

- **Was money moved?** `posted_cents` is the amount of the ledger entry that this case of this run made, or `null`. A case that is
  `already_posted` made none.
- `cause` and `proposed` are those of the newest review item. `proposed` is `null` if the item's candidate is not in the case's facts.
- `final` is the candidate the case ended with. `review_item_id` and `waiting_since` belong to the open review item.
- `check` is the status of the newest check. `amount_at_stake_cents` is `null` while there are no facts.

### `GET /api/runs/{run_id}/cases/{case_id}`

`{"run": Run, "case": CaseRow, …}` with these fields as well:

| Field | Content |
|---|---|
| `refund_case` | the `RefundCase` as its model writes it to JSON: records with `reference_text`, and `notes`. `null` if this console does not have the case |
| `facts` | the saved `Facts`, with every candidate and its type and amount |
| `thresholds` | the `Thresholds` of the run |
| `system1` | `{"result": S1Result, "choice_a": candidate ID, "choice_b": candidate ID}`, or `null`. The choices are `router.first_choice` of the two orders |
| `proposal` | System 2's newest `Proposal`: `candidate_id`, `claims`, `explanation` |
| `check` | see below; `null` without a check |
| `guardrails` | `[{"place", "rule", "action", "detail", "created_at"}]`, oldest first |
| `attempts` | oldest first; see below |
| `reviews` | every review item, oldest first; see below |
| `may_decide` | `{"allowed": bool, "code": str \| null, "message": str \| null}` for the person who asks, from `require_decision`; `null` without an open item |
| `ledger` | the entry that this case of this run made, or `null`; see below |
| `trace_id`, `active_ms` | |
| `timeline` | see below |
| `steps_known` | `false` if DBOS's database is missing or cannot be read. The timeline then has the attempts only |

```json
{"check": {"status": "failed", "supports_candidate": false, "failed_claims": [],
           "support_score": 0.33, "claim_scores": [null, 0.99]},
 "attempts": [{"id": "ab4e…", "purpose": "system2", "turn": 0, "revision": 0, "output_try": 0,
               "attempt_number": 1, "process_id": 37748, "mode": "live", "status": "started",
               "provider": "openrouter", "model": "anthropic/claude-haiku-5.5",
               "served_model": null, "served_provider": null, "input_tokens": null, "output_tokens": null,
               "reserve_nusd": 3316700, "cost_nusd": null, "error": null,
               "started_at": 1798325435110, "finished_at": null}],
 "reviews": [{"id": "43d1…", "previous_item_id": null, "cause": "approval", "reasons": ["high_value"],
              "proposed_candidate_id": "c-b393…", "status": "decided", "created_at": 1798325445391,
              "decision": {"kind": "approve", "candidate_id": "c-b393…", "status": "done", "void_reason": null,
                           "decided_by": {"id": "user:83c3…", "name": "demo-senior-approver"},
                           "decided_at": 1798325445436, "finished_at": 1798325445573}}],
 "ledger": {"id": 1, "book_id": 1, "review_item_id": "43d1…", "candidate_id": "c-b393…",
            "proposed_candidate_id": "c-b393…", "correction_type": "posted_to_wrong_booking",
            "amount_cents": 70510, "counterparty": null, "target_record_id": "booking-4051e328",
            "decided_by": {"id": "user:83c3…", "name": "demo-senior-approver"}, "posted_at": 1798325445573},
 "timeline": [{"source": "step", "name": "examine", "workflow_id": "case:f750…:case-f3f649a4",
               "started_at": 1798325434692, "finished_at": 1798325434698,
               "status": "done", "process_id": null, "attempt_id": null},
              {"source": "attempt", "name": "system2", "workflow_id": "case:f750…:case-f3f649a4",
               "started_at": 1798325435110, "finished_at": null,
               "status": "started", "process_id": 37748, "attempt_id": "ab4e…"}]}
```

- **Scores of the check.** Jev's numbers are only in the saved response of the attempt: `answers.supports_candidate.noul` and
  `answers.claim_N.noul`, where N is the position in `proposal.claims`. Take the newest completed `check` attempt with the same
  `revision` as the newest completed `system2` attempt. `claim_scores` is as long as `proposal.claims`, with `null` for a claim that code
  tested. If there is no such attempt, `support_score` is `null` and `claim_scores` is `[]`: a revision that was not checked must not show
  the score of the proposal before it.
- **The saved response itself is not given.** It has the model's raw reasoning, and all that a person needs is above [C].
- **Timeline**: the steps of `DBOSClient.list_workflow_steps` for the case's workflow and each `decision:{item}`, and every
  attempt, by `started_at`. `status` of a step is `done` or `error`. The error's text and the output are not given. Reading must not create DBOS's
  database.

### `GET /api/runs/{run_id}/cases/{case_id}/questions`

The questions of the person who is signed in, and of nobody else, oldest first. It works in a replay too.

```json
{"off_reason": null, "left_case": 9, "left_today": 39,
 "questions": [{"id": "5f0c…", "asked_at": 1798325445436, "question": "Why did this come to me?",
                "state": "answered", "kind": "answer", "answer": "…", "sources": ["payment-1", "status"],
                "problem": null, "case_read_at": 1798325446001, "answered_at": 1798325449120}]}
```

- `off_reason` is `"replay"` or null. What is left is told in a replay too.
- `state` is `queued`, `answered` or `failed`. `kind`, `answer`, `problem` and the last two times can be null; `sources` is `[]` then.
- `question` and `answer` have the names of people. Codes, limits and expiry are in `tests/q1_questions/INTERFACE.md`.

### `GET /api/audit`

`?limit=100&before=ID`. `limit` is 1 to 200, and anything else a 422. Newest first; `before` is the `id` of the last entry of the page before.

```json
{"entries": [{"id": 41, "at": 1798325445436, "actor": {"id": "user:83c3…", "name": "demo-senior-approver"},
              "action": "case.decision_queued", "target": "case:f750…:case-f3f649a4", "detail": null}]}
```

### Changes

| Path | Request | Answer |
|---|---|---|
| `/api/runs` | `{"case_ids": ["case-1"] \| null, "model": str \| null, "effort": str \| null}`. `null` is all cases; an empty list is a 422 | `{"run_id": "…", "book_id": 1, "queued": ["case-1"], "skipped": {"case-2": "posted"}}` |
| `/api/runs/{run_id}/cases/{case_id}/cancel` | `{}` | `{"state": "cancelled"}` |
| `/api/reviews/{review_item_id}/decision` | `{"kind": "approve" \| "reject" \| "replace", "candidate_id": str \| null}`, set exactly for `replace` | `{"state": "decision_queued"}` |
| `/api/runs/{run_id}/cases/{case_id}/questions` | `{"question": "…"}`, 1 to 500 characters without the blanks at its ends | `{"id": "…"}` |
| `/api/books` | `{}` | `{"book_id": 2}` |
| `/api/crash-points` | `{"name", "case_id", "system": "system1" \| "system2" \| null}` | `{}` |
| `/api/worker/kill` | `{}` | `{"process_id": 6512}`, the one that has ended |
| `/api/worker/restart` | `{}` | `{"process_id": 7001, "started": true}`; `false` if one was running already, which is left alone |

**The worker's two routes** check `kill_worker` and `restart_worker` with `require` before they touch the supervisor. When it is
done, `worker.kill` or `worker.restart` is written to the audit log, with the person, the target `worker:{process ID}` and no detail
[C]. A restart that started nothing writes none. No write transaction is open while a worker starts: it needs the
lock itself.

## `recon.supervisor`

```python
class NoWorker(Exception)
class WorkerFailed(Exception)       # the message is for a person and has no absolute path
@dataclass(frozen=True)
class Started:  process_id: int; new: bool

class Supervisor:                   # may be used from several threads
    def __init__(self, settings: Settings, *, recordings: Path | None = None,
                 replay_delay_seconds: float = 0, command: Sequence[str] | None = None) -> None
    def running(self) -> int | None           # the worker of this data folder, whoever started it
    def start(self) -> Started                # or WorkerFailed
    def kill(self) -> int                     # or NoWorker
```

- **`command`** is what is run instead of `recon worker [--recordings DIR] [--replay-delay SECONDS]`, unchanged. Only tests give it.
- **`start`** gives back the worker that runs, or starts one and returns when it has the data folder. If someone else's worker is
  faster, that one is given, with `new=False`. **It does not return while a process that it started is undecided**: that process has the
  folder, or it has ended. So any number of calls at once, in any number of consoles, leave one worker (AC-20). A process that ends
  without having had the folder, when no other worker has it either, is `WorkerFailed` at once.
- **The worker outlives the console.** It has a process group or session of its own and no pipe to the console, so that
  neither Ctrl+C nor a closed terminal reaches it. Its output is added to `worker.log` in the data folder.
- **Its environment** is the console's, but the settings in it are `RECON_DATA_DIR` as an absolute path, `MODEL_MODE`, and in live mode `BUDGET_USD`,
  the two provider keys and Langfuse's three settings, all taken from `settings`. In replay mode it has no key. It runs in the data
  folder, so that it does not read a `.env` by itself. Keys never appear on a command line.
- **`kill`** ends exactly the process that holds the data folder's lock, at once and without cleanup: `SIGKILL`, or
  `TerminateProcess` on Windows. It returns when that process has ended and `running()` is `None`.
- **Never another process.** The lock file can have an old process ID: when nothing holds it (then there is no worker), and for a moment
  when a new worker has the lock but has not written its ID yet. By then the system may have given the old ID to someone else. So take hold
  of the process (a handle on Windows, `os.pidfd_open` on Linux), ask `running_worker` again, and end it only if the
  ID is still the same; otherwise begin again. The module imports `running_worker` by name, which is where the tests put another one.

## `recon serve`

`recon serve [--port 8000] [--no-worker] [--recordings DIR] [--replay-delay SECONDS]`, with `load_settings(Path(".env"))`.

1. It listens on `127.0.0.1` only. `--port 0` takes a free port. If the port is taken: one line on stderr, exit code 1, and nothing was started.
2. **It starts a worker if none runs, and takes over one that does.** With `--no-worker` it starts none, for looking at the
   results of a finished folder; a person can still press Restart. If the worker cannot start, the console serves all the same and says why on stderr.
3. It prints these lines to stdout, and whatever else it likes. After `Console:`, requests are answered.

| Line | |
|---|---|
| `Mode: live` or `Mode: replay` | |
| `Worker: process N, started`, `Worker: process N, already running` or `Worker: none` | |
| `Console: http://127.0.0.1:8000` | with the real port |

4. **Ctrl+C ends the console and not the worker** [C]: exit code 0, and a line on stderr that names the process that goes on.

- Without any account, a line on stderr names `recon users demo`.
- `--recordings` goes to the worker, in both modes, since a run keeps the mode it was started in. Default: `recon.demo.RECORDINGS`, the committed
  ones. They cover the demo's five cases with the default model; in replay mode any other case that needs a model ends in review with the cause
  `workflow_error`. `recon.demo.saved_cases()` names those that do need one; `recon serve` gives them to `create_app`, but not with `--recordings`.
- No output has a traceback, a key or a password.
- The results of a demo: `RECON_DATA_DIR=var/demo/<name>`, once `recon users demo` to get accounts, once `recon serve --no-worker`.

## The page

`src/recon/console/static/`: `index.html`, served for `/`, and any `.js` and `.css` files (also `.svg`), served below `/static/`. JavaScript
modules without a build step, a dependency or a foreign address. The type of an answer follows from the file's suffix and not from the machine, because
Windows takes it from the registry, and `nosniff` then blocks the script: `text/html`, `text/javascript`, `text/css`, `image/svg+xml`.
`create_app` also works while the folder is missing, and `/` is then a 404. `test_page.py` belongs to the page's author, apart from the test of the types.

**Text is text.** Everything from the API goes in with `textContent`, `append` or a property, never as markup. The tests refuse
these anywhere in the folder, comments included: `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval(`, `new Function`,
`setHTML`, `DOMParser`, `createContextualFragment`, `srcdoc`, `javascript:`, a string as the first argument of `setTimeout` or `setInterval`,
`setAttribute` with a name that starts with `on` or is `style`; in `index.html` also inline scripts, `<style>`, `style=` and `on…=`; and every
address with a host except the name `http://www.w3.org/2000/svg`. The policy above blocks inline styles, but `element.style.width = …` works.

**The first screen** after signing in answers four questions about the newest run without a click: what happened to each case, was money moved, what
waits for a person (of any run, from `waiting`), and what did it cost. Below that, or a click away: every run, one case with all that the API
gives, starting a run, the worker, the crash points, the book, telemetry, and for an admin the audit log.

- **Unknown costs** are shown as unknown beside the known sum ("$0.002014 and 1 call of unknown cost"), never as 0 and never left out.
- **The mode** is on every screen in `#mode`. In replay mode it says that saved answers are used and nothing is paid. A run shows its own mode.
- **`#truth-note`**, in `index.html` itself and visible beside the results: one sentence that says that the console cannot show whether a model was
  right, because only the evaluation knows the true answers.
- **`#model-note`**, in `index.html` itself: the evaluation's verdict is about the default model. Visible at the choice of a model while another one is chosen,
  and beside a run with another one (§4).
- **In replay mode only what can be replayed is offered** when `saved_case_ids` is known: the clear cases and the saved ones, with the default
  model and effort. The page says how many cases are left out and why.
- **A case page begins with what the case is about**, before any decision: `aboutCase(refund_case)` of `about.js` gives `{headline, facts}` from
  the records alone, and never says who is right. The headline is the page's title, with the case ID below it. Beside the facts are the
  notes and, from `facts.candidates`, the possible answers, with the proposed or final one marked.
- `startChoice(options, form)` of `choice.js` gives what the start page offers and sends. Both modules touch no document, and `test_words.py` runs
  them in Node; it is skipped where Node is missing.
- **A model that is not needed** is named: before the start, how many of the chosen cases need none; after it, that System 2's model was not asked
  if every case of the run ended as `closed_match`.
- Codes have plain words; `recon.demo_report` has good ones. Cases with `closed_without_person` can be found for spot checks.
- Only actions in `can` are offered. If `may_decide.allowed` is false, its message stands where the buttons would be. The server decides in any case.
- Kill, open a book, and reject ask once more before they act.
- It polls `/api/summary` and `/api/cases`, without `X-Recon-Action`, and not faster than once a second. A 401 leads to the sign-in form, and an error is shown with its `message`.
- What a person has typed or opened survives a poll.
- It works with a keyboard and at 400 pixels, and every field has a label.

**What tests may rely on**, and nothing else:

| | |
|---|---|
| `#sign-in` | the sign-in form, with fields `username` and `password` |
| `#mode` | has `data-mode="live"` or `"replay"` |
| `#truth-note`, `#model-note` | |
| `[data-case-id][data-state]` | a case in a list |
| `[data-action]` | a button: `start-run`, `approve`, `reject`, `replace`, `cancel-case`, `open-book`, `arm-crash-point`, `kill-worker`, `restart-worker`, `sign-out` |
| `[data-error]` | the text of the last error; has the `code` as value |

**Written out in the files**, because a test looks for them as text: every path of the API with its `/api` (for the two that have IDs in the
middle, `/api/reviews/` with `/decision`, and `/cancel`), every name of an action above in quotes, and the header and the fields that must not be
forgotten, which `test_page.py` lists. `<html lang="en">`; `#truth-note` has the words "right" and "evaluation", and `#model-note` "evaluation" and "default".
Files name each other with `/static/…`, `./…` or `../…`.

## For later tasks

- **T13, T14**: write `mount(app, shared)` in a module of `recon/interfaces/`. Host and a foreign Origin are checked already.
- **T15**: a report gets a route and a place on the page of its own, a row in `t12_routes.py` and its columns here.

## Choices made here

1. **A header marks activity**, because only the page knows whether a person did something.
2. **Restart leaves a running worker alone**, so that pressing it twice does no harm. To replace a worker, kill it first, which is
   what the demo is about.
3. **Ctrl+C leaves the worker**, as a console that crashes does too, and the next one takes it over. Someone who wants to end it presses Kill first; a killed
   worker loses nothing.
4. **The audit log has `worker.kill` and `worker.restart`**. §6 lists both as actions of a person, and T10's `Service` has no function for them.
5. **`already running` is not an error**, neither for `recon serve` nor for Restart.
6. **`localhost` works as well as `127.0.0.1`**, but an Origin must match the Host of its own request.
7. **The book's limit is that of the console's settings**. Posting uses the one in the run's snapshot, which can differ after a change.
8. **The newest 100 runs**, with the total beside them. One demo has fewer than ten.
9. **Every success is a 200**, so that the page has one case less.
10. **No browser is opened**. The address is printed.
11. **The raw model response stays in the database.** Tokens, cost, scores and the explanation are given.
12. **An outside run counts as the newest run** like any other. `waiting=true` finds what an outside client's run left for a person.
