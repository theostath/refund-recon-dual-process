# T2 interface

What the T2 tests assume. The tests in this folder check it, and T3 to T15 build on it.
`§n` is a section of `specs/contract-refund-reconciliation.md`. **[C]** marks something the contract
does not say; the reason is under [Choices made here](#choices-made-here).

## `recon.domain` (§2, §3, §4, §6, §7)

`Literal` aliases, assigned with `=` so that `typing.get_args` lists their values:

| Alias | Values |
|---|---|
| `CorrectionType` | the nine types in §2 |
| `Reason` | `low_confidence order_sensitive notes_contradict suspected_instruction not_enough_evidence high_value s1_unavailable` (§3) |
| `CaseState` | `queued investigating in_review decision_queued posted already_posted closed_match closed_no_correction closed_rejected cancelled` (§4) |
| `Role` | `viewer operator approver senior_approver admin` (§6) |
| `Scope` | `cases:read investigations:read investigations:create reports:read` (§7) |
| `Relation` | `before same_day after` [C] |

`frozenset` constants: `FINAL_STATES` (the last six states, §4), `CANCELABLE_STATES` (`queued`,
`investigating`, `in_review`, §4), `NO_ACTION_TYPES` (`settlement_pending`,
`fee_retained_correctly`, §2).

Models are frozen pydantic models. Unknown fields are rejected [C]. Sequences are tuples, sets are
frozensets [C]. Cents are strict integers: a float, a string or a bool is rejected (§2). Every model
survives `model_validate_json(m.model_dump_json())` and
`model_validate(json.loads(m.model_dump_json()))`.

| Model | Fields |
|---|---|
| `Note` [C] | `id: str`, `text: str` |
| `Candidate` | `id: str`, `type: CorrectionType`, `record_ids: tuple[str, ...]`, `amount_cents: int` (0 or more), `counterparty: str \| None`, `target_record_id: str \| None = None` |
| `Facts` | `case_id: str`, `differences: dict[str, int]` (signed cents), `day_counts: dict[str, int]`, `candidates: tuple[Candidate, ...]`, `amount_at_stake_cents: int` (0 or more), `clear_match: bool`, `supported_no_action: frozenset[str]` |
| `S1Result` | `order_a: dict[str, float]`, `order_b: dict[str, float]`, and `confidence_a`, `confidence_b`, `notes_contradict`, `suspected_instruction`, `enough_evidence`, each a float from 0 to 1 |
| `Handoff` | `case_id: str`, `facts: Facts`, `notes: tuple[Note, ...]`, `s1: S1Result \| None`, `reasons: tuple[Reason, ...]` |
| `RecordExists` | `kind = "record_exists"`, `record_id: str` |
| `AmountEquals` | `kind = "amount_equals"`, `record_id: str`, `field: str`, `cents: int` (signed) |
| `DateRelation` | `kind = "date_relation"`, `record_a`, `field_a`, `relation: Relation`, `record_b`, `field_b` |
| `NoteMeaning` | `kind = "note_meaning"`, `note_id: str`, `statement: str` |
| `Proposal` | `candidate_id: str`, `claims: tuple[Claim, ...]` (may be empty: the check fails it, §3), `explanation: str` |
| `CheckResult` | `status: "passed" \| "failed" \| "unavailable"`, `failed_claims: tuple[Claim, ...]`, `supports_candidate: bool \| None` (`None` when unavailable) |
| `Objection` | `failed_claims: tuple[Claim, ...]`, `supports_candidate: bool` |
| `Decision` | `kind: "approve" \| "reject" \| "replace"`, `candidate_id: str \| None = None`, set exactly when `kind` is `replace` [C] |

`Claim` is the union of the four claim models, discriminated by `kind`. `kind` has a default, so
`RecordExists(record_id="r")` works. `supported_no_action` is written to JSON **sorted**: Python's
set order changes between processes, and recordings are keyed by request hash (§4).

Functions (§4):

```python
def case_workflow_id(run_id: str, case_id: str) -> str          # "case:{run_id}:{case_id}"
def decision_workflow_id(review_item_id: str) -> str            # "decision:{review_item_id}"
def outside_run_id(interface: str, client_id: str, request_key: str) -> str
    # 32 or more lowercase hex digits; the same in every process; ("ab","c") differs from ("a","bc")
```

`ModuleLoadError(RuntimeError)`: a module in `cli/` or `interfaces/` could not be loaded.

## `recon.config` (§3, §4, §5; AC-21)

```python
class Settings(BaseSettings)
def load_settings(env_file: Path | None = None) -> Settings
```

`Settings()` reads the process environment only and never opens `.env` by itself [C]. Entry points
call `load_settings(Path(".env"))`. The environment wins over the file. Unknown names in the file are
ignored, because pydantic's error for them prints the value. An empty value counts as unset.

| Field | Environment variable | Default |
|---|---|---|
| `typesafe_api_key`, `openrouter_api_key`, `langfuse_public_key`, `langfuse_secret_key`: `SecretStr \| None` | the same in capitals | `None` |
| `langfuse_base_url: str` | `LANGFUSE_BASE_URL` | `https://cloud.langfuse.com` |
| `model_mode: "live" \| "replay"` | `MODEL_MODE` | `live` |
| `budget_usd: Decimal` | `BUDGET_USD` | 5 |
| `prompt_version: str` | `PROMPT_VERSION` | not empty |
| `data_dir: Path` | `RECON_DATA_DIR` | `var` |
| `thresholds`, `limits`, `system1`, `system2` | nested with `__`, as in `THRESHOLDS__CONFIDENCE` | below |

Properties: `budget_nusd: int`; `app_db_path`, `dbos_db_path`, `telemetry_db_path`, three different
files in `data_dir`, the last named `telemetry.sqlite`.

- `Thresholds`: `confidence`, `notes_contradict`, `suspected_instruction`, `enough_evidence`, `check`.
  Each is 0 to 1. Defaults are free until T15 tunes them.
- `Limits`, defaults from §3 to §5: `high_value_cents` 50000, `book_limit_cents` 1000000,
  `max_notes` 20, `max_note_chars` 8000, `tool_calls_per_turn` 2, `tool_calls_per_case` 6,
  `tool_timeout_seconds` 5, `tool_result_chars` 4000, `violations` 2, `tool_turns` 4,
  `final_turns` 1, `output_retries` 1, `revisions` 1, `call_timeout_seconds` 60,
  `case_active_seconds` 300, `provider_failures` 5, `provider_pause_seconds` 60, `model_attempts` 4.
- `System1Settings`: `model` `jev-1.16.0`.
- `System2Settings`: `model` `anthropic/claude-haiku-5.5`, `effort: str`, `max_tokens: int`,
  `provider: str`, `case_cost_nusd` 50000000. For Sonnet, set `SYSTEM2__CASE_COST_NUSD=300000000`.
- `QuestionSettings`, as `Settings.questions` and in no snapshot: `max_chars` 500, `per_case` 10,
  `per_day` 40, `open_minutes` 10, `budget_nusd` 500000000 (`tests/q1_questions/INTERFACE.md`).

`Settings.snapshot() -> RunSnapshot`, a frozen model with frozen parts: `thresholds`, `limits`,
`system1`, `system2`, `prompt_version`, `mode`. It has no key and no budget (the budget is read live).

## `recon.store` (§1, §4)

```python
def make_engine(path: Path) -> Engine              # a DBOS datasource can use this engine
def init_db(engine: Engine) -> None                # may be repeated; creates the first book
def write_session(engine: Engine) -> AbstractContextManager[Session]   # BEGIN IMMEDIATE, commit or roll back
def read_session(engine: Engine) -> AbstractContextManager[Session]    # takes no write lock
```

Every connection has WAL, `busy_timeout` 30000 and foreign keys on.

Every other function takes a `Session` first and keyword arguments after it. It **never** begins,
commits or rolls back, so that it works inside a DBOS datasource transaction (§4, posting).

| Function | Result | Allowed from | New state |
|---|---|---|---|
| `current_book(session)` | `int` | | |
| `open_book(session, *, actor)` | `int`, now current | | |
| `create_run(session, *, run_id, kind, started_by, snapshot, case_ids, client_id=None, book_id=None, on_unavailable="skip")` | `RunStart` | | `queued` |
| `load_snapshot(session, *, run_id)` | `RunSnapshot` | | |
| `start_investigating(session, *, run_id, case_id, actor)` | `None` | `queued` | `investigating` |
| `save_findings(session, *, run_id, case_id, facts=None, s1=None, reasons=None, proposal=None, check=None)` | `None`; `None` leaves a column as it is | `investigating` | unchanged, no audit row |
| `close_without_person(session, *, run_id, case_id, state, candidate_id, actor)` | `None`; `state` is `closed_match` or `closed_no_correction`, else `ValueError` naming it | `investigating` | `state` |
| `send_to_review(session, *, run_id, case_id, cause, reasons, proposed_candidate_id, proposal=None, check=None, actor)` | `str`, the review item's ID | `investigating` | `in_review` |
| `cancel_case(session, *, run_id, case_id, actor)` | `None` | `CANCELABLE_STATES` | `cancelled` |
| `queue_decision(session, *, review_item_id, decision, actor)` | `None` | `in_review` | `decision_queued` |
| `finish_decision(session, *, review_item_id, limit_cents, actor)` | the new `CaseState` | `decision_queued` | see below |
| `void_decision(session, *, review_item_id, reason, actor)` | `str`, the new item's ID | `decision_queued` | `in_review` |
| `starts_without_workflow(session)` | `list[tuple[run_id, case_id]]` | | |
| `decisions_without_workflow(session)` | `list[review_item_id]` | | |
| `mark_start_queued(session, *, run_id, case_id)`, `mark_decision_queued(session, *, review_item_id)` | `None`; may be repeated | | |
| `write_audit(session, *, actor, action, target, detail=None)` | `None` | | |

- **Changing state.** One `UPDATE cases SET state … WHERE … state …` for each change, and one audit
  row with action `case.{new state}` and target `case:{run_id}:{case_id}`. `create_run` writes one
  row, `run.start`, and `open_book` one, `book.open`.
- **`create_run`** saves the run, its snapshot and its cases in the given book, or the current one.
  `RunStart` has `run_id`, `book_id`, `queued: tuple[str, ...]` and
  `skipped: dict[str, "open" | "posted"]`. With `on_unavailable="refuse"` an unavailable case raises
  `CaseUnavailable` and writes nothing. `kind` is `full`, `outside` or `evaluation`.
- **`queue_decision`** accepts only a `user:*` actor. The chosen candidate (the proposed one for
  `approve`, the given one for `replace`) must be in the case's saved facts. An item can be decided
  only while its status is `open`. `send_to_review` does not check the candidate: a model may have
  invented it, and then a person can still reject or replace.
- **`finish_decision`** gives `closed_rejected` for `reject`; `closed_no_correction` for a no-action
  type or `insufficient_evidence`; `already_posted` if the book already has a ledger row for the
  case; and otherwise inserts the ledger row and gives `posted`. If the book's total would go
  **over** `limit_cents` it raises `BookLimitExceeded` before writing, and the caller can go on to
  `void_decision(reason="book_limit")` in the same transaction. An `agent:*` actor is refused. T10
  checks permissions first, in the same transaction.
- **`void_decision`** sets the decision to `void` with the reason, and opens an item with
  `previous_item_id`, `cause = reason` and the old item's proposal, check and reasons. The old item
  stays `decided`.
- **`cancel_case`** also sets the case's open item to `cancelled`. Saved reasons stay on the case.
- **`starts_without_workflow`** lists cases in `queued` that are not marked.
  **`decisions_without_workflow`** lists decisions with status `queued` that are not marked.
- **Actors** are `user:<id>`, `client:<id>`, `system:<name>`, `agent:<name>` or exactly `cli:local`.

Errors all derive from `StoreError`, and all survive pickling, because DBOS saves a step's error with
pickle:

| Error | When | Attributes |
|---|---|---|
| `StateConflict` | not in an allowed state, or the item is not the open one | `state`: the current state |
| `NotFound` | unknown run, case or item | |
| `RunExists` | the run ID is taken | |
| `CaseUnavailable` | see `create_run` | `case_id`, `why`: `open` or `posted` |
| `InvalidDecision` | nothing to approve, or an unlisted candidate | |
| `InvalidActor` | a malformed actor, or one that may not do this | |
| `BookLimitExceeded` | see `finish_decision` | |

### Tables

Each is a SQLAlchemy `Table` in `store.metadata` and an attribute of `store` with the same name.
`at` and columns named `*_at` are integer milliseconds since 1970 UTC. `closed_without_person` is a
boolean. `*_nusd` are integer billionths of a
dollar. **Bold** columns are `NOT NULL` without a default. A further column must be nullable or have
a default. Foreign keys: `cases.run_id`, `sessions.user_id`, `clients.owner_id`, `tokens.client_id`
and `client_requests.client_id` point to their parent rows; nothing else in the tables below needs
one, and `ledger` has none on `case_id`. Actor columns (`opened_by`, `started_by`, `decided_by`, `armed_by`, `asked_by`, `actor`) are text
without a foreign key.

| Table | Columns | Unique |
|---|---|---|
| `books` | `id` (autoincrement), **opened_by**, **opened_at** | |
| `runs` | **id** (text), **book_id**, **kind**, **started_by**, `client_id`, **snapshot** (JSON), `split`, `arm`, `repeat`, `manifest_hash`, **created_at** | `id` |
| `cases` | **run_id**, **case_id**, **book_id**, **state**, `facts`, `s1_result`, `reasons`, `proposal`, `check_result` (all JSON), `final_candidate_id`, `closed_without_person` (default false), `traceparent`, `active_ms` (default 0), `error`, `workflow_queued_at`, **created_at**, **updated_at** | `(run_id, case_id)`; index `uq_cases_one_open` on `(book_id, case_id)` for states that are not final |
| `review_items` | **id** (text), **run_id**, **case_id**, `previous_item_id`, **cause**, **reasons** (JSON), `proposed_candidate_id`, `proposal`, `check_result` (JSON), **status** (`open`, `decided`, `cancelled`), **created_at** | `id` |
| `decisions` | **review_item_id**, **kind**, `candidate_id`, **decided_by**, **decided_at**, **status** (`queued`, `done`, `void`), `void_reason`, `workflow_queued_at`, `finished_at` | `review_item_id` |
| `ledger` | `id` (autoincrement), **book_id**, **case_id**, **run_id**, **review_item_id**, **candidate_id**, `proposed_candidate_id`, **correction_type**, **amount_cents**, `counterparty`, `target_record_id`, **decided_by**, **posted_at** | index `uq_ledger_book_case` on `(book_id, case_id)`; no other |
| `attempts` | **id** (text), **workflow_id**, **purpose**, **turn**, **revision**, **output_try**, **request_hash**, **attempt_number**, `run_id`, `case_id`, **process_id**, **mode**, `client_id`, **status** (`started`, `completed`, `failed`), **provider**, **model**, `served_model`, `served_provider`, `input_tokens`, `output_tokens`, **reserve_nusd**, `cost_nusd` (`NULL` is "cost unknown"), `response` (JSON), `error`, **started_at**, `finished_at` | `id`; `(workflow_id, purpose, turn, revision, output_try, request_hash, attempt_number)` |
| `guardrail_events` | `id` (autoincrement), `run_id`, `case_id`, **place**, **rule**, **action**, `detail` (JSON), **created_at** | |
| `audit` | `id` (autoincrement), **at**, **actor**, **action**, **target**, `detail` (JSON) | append-only |
| `users` | **id** (text), **username**, **password_hash**, **role**, `failed_logins` (default 0), `locked_until_at`, `disabled_at`, **created_at** | `id`; `username` |
| `sessions` | **token_hash**, **user_id**, **created_at**, **last_seen_at**, **expires_at**, `ended_at` | `token_hash` |
| `clients` | **id** (text), **name**, **owner_id**, **created_at**, `disabled_at` | `id` |
| `tokens` | **token_hash**, **client_id**, **interface**, **scopes** (JSON), **created_at**, **expires_at**, `revoked_at` | `token_hash` |
| `client_requests` | **client_id**, **interface**, **request_key**, **content_hash**, `run_id`, `case_id`, `context_id`, `outcome`, `reserve_nusd` (default 0), **created_at** | `(client_id, interface, request_key)` |
| `crash_points` | `id` (autoincrement), **name**, **case_id**, **system**, **armed_by**, **armed_at**, `cleared_at` | |
| `questions` | **id** (text), **run_id**, **case_id**, **asked_by**, **asked_at**, **question**, **state** (`queued`, `answered`, `failed`), `kind`, `answer`, `sources`, `names` (both JSON), `problem`, `case_read_at`, `answered_at`, `workflow_queued_at` | `id` |

- `uq_cases_one_open` and `uq_ledger_book_case` are named indexes, not table constraints. SQLite can
  drop an index, and AC-5 runs the ledger test once without the unique key.
- The audit log is protected by database triggers, against every connection: `UPDATE`, `DELETE` and
  `INSERT OR REPLACE` of an existing row all fail.
- Telemetry has its own file and schema, which T9 owns.

## `recon.tracing` (§8)

```python
def enable(*processors: SpanProcessor) -> TracerProvider
def disable() -> None
def span(name: str, attributes: Mapping[str, str | int | float | bool] | None = None, *,
         parent: str | None = None, link: str | None = None) -> AbstractContextManager[Span]
def current_traceparent() -> str | None
```

- Tracing starts switched off. `span` then still gives an object that accepts `set_attribute`, and
  `current_traceparent()` is `None`.
- `enable` builds a provider that samples every span, even under an unsampled parent. It leaves
  OpenTelemetry's global provider alone. T9 may install the returned one. Calling it again replaces
  the earlier provider.
- `parent` and `link` are W3C `traceparent` strings. `parent` continues a saved trace. `link` starts a
  new root, even inside another span, and links to the caller. A malformed string is ignored.
  Without either, the span is a child of the current one.
- `current_traceparent()` is also `None` outside any span.
- An exception marks the span as an error and passes through unchanged.

## `recon.cli` and `recon.interfaces` (§11)

```python
recon.cli.main(argv: Sequence[str] | None = None) -> int
recon.interfaces.load_interfaces() -> tuple[ModuleType, ...]
```

- Both look through their package's `__path__` at call time. Names that start with `_` are ignored.
- A module in `cli/` defines `register(subparsers)`, adds its parser with
  `set_defaults(handler=fn)`, and `fn(args: argparse.Namespace) -> int` gives the exit code.
- `load_interfaces` returns, by name, the modules that define a callable `mount`. Others, such as
  `auth.py`, are imported and left out. T12 and T13 settle the arguments of `mount`.
- If any module fails to load, `load_interfaces` raises `ModuleLoadError` with the module's full name
  and the original message, and the original error as `__cause__`. `main` prints the same on stderr,
  without a traceback, returns a non-zero code and runs nothing. A `cli` module without `register`
  counts as broken.

## Choices made here

1. **Note** is a model with an ID, because `NoteMeaning` cites a `note_id`.
2. **Tuples and frozensets** replace the contract's `list` and `set`, so that frozen models hold
   less that can change. The JSON is the same.
3. **`kind`** discriminates claims, and `Relation` has three values.
4. **Unknown fields are rejected**, so that a wrong field from a model is an error, not a silence.
5. **`Decision.candidate_id`** is set only for `replace`. An approval always means the item's proposal.
6. **`counterparty` and `cause`** are free text: later tasks add values without editing T2's files.
   `book_limit` is the one cause the contract names.
7. **`Settings()` does not open `.env`**, so tests and CI cannot read real keys by accident.
8. **Costs are integer nano-dollars**, so budget sums are exact and small Jev costs are not lost.
9. **Times are integer milliseconds.**
10. **Every decision passes through `decision_queued`**, including `reject` and approving a no-action
    type, because the decision workflow is the one place that finishes a case.
11. **Permissions are not in the store.** It refuses only actors that can never act.
12. **The rate limit and open streams have no table**: §7 says those errors store nothing.
13. **`crash_points`** is a table, because a crash point must survive the crash it causes.
14. **Limits for sign-in, sessions, tokens and clients** are not in `Limits`: they belong to no run,
    so T6 and T13 keep them in their own modules.
