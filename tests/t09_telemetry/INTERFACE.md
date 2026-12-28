# T9 interface

What the T9 tests assume about `recon.telemetry`, `recon.outbox` and `recon.cli.telemetry`. The
tests in this folder check it, and T10 to T15 build on it. `§n` is a section of
`specs/contract-refund-reconciliation.md`. Settings, tables and `tracing` are those of
`tests/t02_contracts/INTERFACE.md`. **[C]** marks something the contract does not say; the reason is
under [Choices made here](#choices-made-here).

## `recon.telemetry`

```python
State = Literal["pending", "sending", "sent", "uncertain", "failed"]
ScoreName = Literal["check_passed", "escalated", "person_agreed", "outcome"]

def start_telemetry(settings: Settings, *, clock: Callable[[], float] = time.time) -> Telemetry
class Telemetry:                       # one for each process; may be used from several threads
    engine: Engine
    provider: TracerProvider           # the one that `tracing.enable` returned
    failed_writes: int                 # in this process
    def record_attempts(self, app: Engine, *, workflow_id: str, prompt: object = None) -> int
    def record_score(self, *, trace_id: str, name: ScoreName, value: bool | str, repeat: int = 0) -> str
    def pseudonym(self, identity: str) -> str
    def close(self) -> None            # also switches tracing off

def open_store(path: Path) -> Engine   # creates what is missing; may be repeated,
                                       # also by two processes at once
def bind(*, run_id: str | None = None, case_id: str | None = None, system: str | None = None,
         workflow_id: str | None = None) -> AbstractContextManager[None]
def save_traceparent(session: Session, *, run_id: str, case_id: str) -> str | None
def score_id(trace_id: str, name: str, repeat: int) -> str       # "{trace_id}-{name}-{repeat}"
def read_spans(engine: Engine, *, run_id: str, case_id: str | None = None) -> list[StoredSpan]
def export_spans(engine: Engine, out: TextIO) -> int             # the number of spans
def read_status(engine: Engine) -> Status
```

`engine` is the telemetry store and `app` the application database. `StoredSpan` and `Status` are
frozen dataclasses:

- `StoredSpan`: `trace_id`, `span_id` (lowercase hex), `parent_span_id: str | None`, `name`, `scope`
  (the tracer's name), `start_ns`, `end_ns`, `attributes: dict[str, Any]`, `state: State | None`
  (`None`: stored, not queued).
- `Status`: `spans: int`, `span_states` and `score_states: dict[State, int]` with all five states,
  `failed_writes: int`, `last_error: str | None`.

**Store.** `settings.telemetry_db_path`, with WAL and `busy_timeout` 30000. Two table names are
fixed: `spans` gets one row for each span, `outbox` one for each queued span. Nothing deletes a span.

**Storing.** When a span ends, it is written whole, together with its outbox row, in one transaction.
Spans of the tracers `recon` and `dbos-tracer` are queued as `pending`; all others are stored only. In
replay mode, nothing is queued. Whether Langfuse is configured makes no difference here.

**A failed write** never reaches the work. It is logged without the span's content, added to
`failed_writes`, and saved in the store with the next write that works, so that `read_status` shows
it in another process too [C]. An unfinished span is lost if its process is killed.

**Export.** One line for each span, in the order stored: an OTLP/JSON `ExportTraceServiceRequest`, the
format of OpenTelemetry's file exporter (IDs in hex, enums as integers). It holds exactly what
OpenTelemetry's own encoder gives for the span, after the replacements below.

**Attributes.** Every span of the `recon` tracer gets `process_id`, and what `bind` holds at its start:
`run_id`, `case_id`, `system`, `workflow_id`, and `langfuse.session.id`, which is the run ID [C]. Inner
`bind`s add to outer ones. An attribute given to the span itself wins.

**Reading.** `read_spans` gives our spans with that `run_id` (and `case_id`), and DBOS spans whose
`operationUUID` is the workflow ID of such a case or is a `workflow_id` on one of those spans. Order:
by start time, but a parent always before its children, because clocks tick coarsely on Windows.

**One trace for a case.** `save_traceparent` writes the current trace context to
`cases.traceparent` unless one is saved, and returns the saved one: the first stands, also when a
workflow starts over. It returns `None` if there is neither, and raises `store.NotFound` for an
unknown case. Like the functions of `recon.store`, it never commits. Pass the result to
`tracing.span(parent=…)`.

### Attempts

`record_attempts` emits one span for each row of `attempts` with that workflow ID whose attempt ID is
on no stored span, and returns how many. T10 calls it after every model call, reused, failed or not,
and passes the request as `prompt`, which goes on the spans this call emits. It works by workflow
because `ProviderError` names no attempt, and because it then also finds the attempt lost in a crash
[C]. Also when called from several threads, an attempt gets one span.

| Attribute | From the row |
|---|---|
| `langfuse.observation.type` | `generation` |
| `langfuse.observation.model.name` | `served_model`, or else `model` |
| `langfuse.observation.usage_details` | JSON `{"input": …, "output": …}`; absent without tokens |
| `langfuse.observation.cost_details` | JSON `{"total": dollars}`; absent if the cost is unknown |
| `langfuse.observation.input`, `.output` | JSON of `prompt` and of `response`; absent if `None` |
| `attempt_id`, `attempt_number`, `workflow_id`, `purpose`, `turn`, `revision`, `output_try`, `request_hash`, `provider`, `model`, `mode`, `status` | the same column |
| `run_id`, `case_id`, `langfuse.session.id`, `process_id` | the row's, not the current process's |
| `client_id` | its pseudonym; absent if NULL |
| `system` | `system1` for `typesafe`, `system2` for `openrouter` |
| `cost_nusd` | the same column; absent if NULL |

The span is a child of the current one and runs from `started_at` to `finished_at`. Without
`finished_at` it ends when it starts. A row that is not `completed` gives an error status, with the
row's `error` as its description if there is one. A row with mode `replay` is stored and never queued.

### Scores

`check_passed`, `escalated` and `person_agreed` take a bool, `outcome` one of `correct`, `wrong`,
`abstained`, `invalid`; anything else is a `ValueError`. `record_score` saves the score with the
time of `clock` as `pending` (stored only in replay mode), and returns its ID. Recording the same
score again changes nothing. A new value keeps the original time and goes back to `pending`, also
while the old value is being sent [C]. A failed write is counted, as for spans.

### What never enters a span

The processor changes each span before it is written, whoever made it. This covers names, attributes,
events, links, status and resource, and strings inside JSON:

- **Secrets.** The value of any attribute whose name says `authorization`, `password`, `secret`,
  `cookie`, `api_key` or `token` (but not `tokens`), in any case and with `-`, `_` or `.` around it,
  becomes `[redacted]`. So do, anywhere, the four keys in the settings, and 16 or more characters
  without a space after `Bearer` or `Basic` (a "basic fare" stays). A password in free text cannot be recognised: callers must not write one.
- **People and clients.** `user_id`, `client_id`, `actor`, `langfuse.user.id` and DBOS's
  `authenticatedUser` are replaced with a pseudonym. Callers pass real IDs.
- **Home directories**, as in stack traces: `C:\Users\<user>`, `/home/<user>` and `/Users/<user>`
  become `~`, with either slash, also doubled as in JSON. The rest of the stack trace stays.

`pseudonym("user:u-1")` is `user:` and 16 hex digits, an HMAC with a random key that the first process
to need it saves in the telemetry store. The same ID gives the same pseudonym in every process on that
store, and another in a different store. `client:…` works the same way. A bare `user_id` counts as
`user:…`, a bare `client_id` as `client:…`. `system:*`, `agent:*` and `cli:local` stay as they are.

## `recon.outbox`

```python
Delivery = Literal["on", "replay", "ci", "test", "not_configured"]

def delivery(settings: Settings, environ: Mapping[str, str] = os.environ) -> Delivery
def make_sender(settings: Settings, engine: Engine, *, environ: Mapping[str, str] = os.environ,
                transport: httpx2.BaseTransport | None = None,
                clock: Callable[[], float] = time.time) -> Sender | None     # None unless "on"
class Sender:
    def __init__(self, engine: Engine, *, base_url: str, public_key: SecretStr, secret_key: SecretStr,
                 transport: httpx2.BaseTransport | None = None, clock: Callable[[], float] = time.time,
                 max_request_bytes: int = MAX_REQUEST_BYTES) -> None
    def recover(self) -> None          # once, before the first `send_due`
    def send_due(self) -> int          # spans and scores that became `sent`; never raises an Exception
    def close(self) -> None            # leaves the engine open

MAX_REQUEST_BYTES = 5_000_000
```

`delivery` gives the first that applies: `replay` (`MODEL_MODE`), `ci` (`CI` is set), `test`
(`PYTEST_CURRENT_TEST` is set, which child processes inherit), `not_configured` (a key is missing).
Only the worker makes a sender. Nothing else in T9 sends; `compare_run` only reads.

`send_due` sends all pending spans in batches, then all pending scores. Rows are marked `sending` and
committed before a request, no transaction is open during it, and only rows still `sending` are
changed after it. Two senders never take the same row.

| Answer | Spans | Scores |
|---|---|---|
| 2xx without rejections | `sent` | `sent` |
| 2xx, all rejected | `failed` | `failed` |
| 2xx, some rejected (nobody says which), or a body that cannot be read [C] | `uncertain` | `uncertain` |
| no connection (refused, connect timeout), 401, 429 | `pending` | `pending` |
| timeout or lost connection after that, 5xx, any other error | `uncertain` | `pending` |
| any other status; redirects are not followed | `failed` | `failed` |
| `sending` when `recover` runs | `uncertain` | `pending` |

- **Rejections** are `rejectedSpans` in the OTLP answer (JSON or protobuf, by its content type; an
  empty body has none), and `rejected` in a 207 for scores.
- **Scores can be sent again.** Langfuse replaces a score with the same ID, name and date, so a score
  is resent with all its fields and its original time. It asks not to retry a 207.
- **Pause.** Any answer but the first row ends the pass, and nothing is sent for 5 seconds. Each
  further one in a row doubles that, up to 300. A longer `Retry-After` in seconds is kept. The first
  row resets it. The pause covers spans and scores, and is in memory [C].
- `read_status(…).last_error` says what went wrong last, with the status if there was one, and is `None`
  after a success.

**Requests.** `POST {base}/api/public/otel/v1/traces` with an `ExportTraceServiceRequest`, as
`application/x-protobuf` or `application/json`; gzip is allowed. What is sent is what is stored,
with prompts and responses: all data here is synthetic. `POST {base}/api/public/scores` with a
JSON array of `id`, `traceId`, `name`, `value` (1 or 0 for a bool), `dataType` (`BOOLEAN` or
`CATEGORICAL`) and `timestamp` (ISO 8601 with an offset). A slash at the end of the base URL is ignored.
Both use Basic auth with `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`; spans also need
`x-langfuse-ingestion-version: 4`. A body, uncompressed, has at most `max_request_bytes`. A span
that is too large by itself becomes `failed` without a request, and the others are sent. With
`transport=None`, requests go through `httpx2.HTTPTransport(verify=<truststore.SSLContext>)`, looked
up on the `httpx2` module when the sender is built. No key appears in an error, a row, a log from
INFO up, or `repr`.

### Comparing (AC-9)

```python
def compare_run(engine: Engine, *, run_id: str, base_url: str, public_key: SecretStr,
                secret_key: SecretStr, transport: httpx2.BaseTransport | None = None,
                sleep: Callable[[float], None] = time.sleep) -> Comparison
class CompareError(Exception)          # no such run here, or Langfuse did not answer with a 200
```

It reads `GET {base}/api/public/v2/observations` (field groups `core` and `usage`), following
`meta.cursor` until it is absent or null, also after an empty page. After a 429 it waits for the seconds in
`Retry-After`, at least 1, and asks again, up to 5 times in a row; a pause over 120 seconds is an error. Each queued span of
`read_spans(run_id=…)` is in exactly one of these fields of the frozen `Comparison`, each a tuple of
`StoredSpan`. The first that applies:

| Field | Meaning |
|---|---|
| `doubled` | there more than once, with the same trace and span ID |
| `uncertain` | `uncertain` here, and there once or not at all |
| `missing` | not there |
| `cost_differs` | `totalCost` and `cost_nusd` differ by more than $0.000001; no cost counts as 0 |
| `matching` | there once, with the same cost |

`local_cost_nusd: int` and `langfuse_cost_usd: Decimal` are the totals, with every copy there counted.

## `recon telemetry`

- `status` prints `name: value` lines: `delivery`, `spans`, `spans pending` and so on for the five
  states, `scores pending` and so on, `failed writes`, and `last error` if there is one.
- `export [--output FILE]` writes the export as UTF-8 to standard output or the file.
- `compare-langfuse --run ID` prints a line `name: count` for each field above, and the span ID of
  each span that is not matching. The exit code is 0 only if all match. Without keys, or after a
  `CompareError`, it prints one line on stderr and gives another code.

## For later tasks

- **T10**: call `trace.set_tracer_provider(telemetry.provider)` once, before DBOS starts, with
  `enable_otlp` on and DBOS's default attribute names. Take the worker's lock before `recover`. Call
  `send_due` every few seconds from one thread. Put `workflow_id` in `bind`, or a decision's DBOS spans are
  not found with its case.
- **T15**: evaluation has its own data folder, so its spans and `outcome` scores are sent only if a
  worker's sender runs on that folder.

## Choices made here

1. **Failed writes** are kept in memory until the store works again, as there is nowhere else to put them.
2. **The session is the run**, so that Langfuse groups a run's case traces.
3. **Attempts are recorded by workflow**, not by ID; see above.
4. **A changed score** is needed when a refused posting leads to a second decision on the same trace.
5. **An unreadable 200 and a partial rejection are `uncertain`**, since some of it may be stored.
6. **Every failure pauses everything.** Otherwise an outage would turn the whole queue `uncertain`, or
   a wrong URL turn it `failed`, in one pass. No jitter, as there is one sender.
7. **408 is `failed`**, as the contract puts it with "other 4xx", though OTLP calls it retryable.
8. **Pseudonym key in the store**: it is never in git, needs no setting, and is not deleted.
9. **`invalid` is an `outcome`**, because §10 has that label.
10. **`PYTEST_CURRENT_TEST` stops sending**, since later tests start real workers near a real `.env`.
