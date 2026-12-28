# T14 interface

What the T14 tests assume of `src/recon/interfaces/a2a.py` and `src/recon/cli/demo_a2a.py`. `§n` is a section of
`specs/contract-refund-reconciliation.md`. **[C]** marks something the contract does not say; the reason is under
[Choices made here](#choices-made-here). `Shared` is that of T12, `Service` and its errors those of T10, `ClientGate` and
the shape of an investigation those of `tests/t13_mcp/INTERFACE.md`.

Nothing outside T14's two files has to change.

## `recon.interfaces.a2a`

```python
SEND_SECONDS = 120        # how long a blocking send waits
STREAM_SECONDS = 1_800    # how long a stream lasts
MAX_STREAMS = 2           # open streams of one client

def mount(app: FastAPI, shared: Shared) -> AbstractAsyncContextManager[object] | None
```

The three numbers are read from the module when a request begins, because the tests replace the first two [C]. `mount` adds exactly two
addresses; `/a2a/` and anything below it is a 404.

| Address | |
|---|---|
| `GET /.well-known/agent-card.json` | The Agent Card. Public: no token, and the same bytes for everyone |
| `POST /a2a` [C] | JSON-RPC, behind `ClientGate(..., interface="a2a")`. Any other method is a 405 |

The gate gives 401, 429, 413 and 500 as for MCP, in the same shape, and counts requests together with MCP. The console
checks Host and Origin before both addresses. A missing Origin is fine. No answer of `/a2a` has a `Content-Length`, apart from the
console's own refusals (400, 403).

### Agent Card

`name`, `description`, `version`; `capabilities` with `streaming` and neither push notifications, extensions nor an extended card; one entry in
`supportedInterfaces`: `{"url": "http://127.0.0.1:PORT/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}`, where the port is
that of `shared.hosts`; one bearer scheme (`httpAuthSecurityScheme`) and one requirement that names it; both default modes
`["application/json"]`; one skill, whose description says that a person decides. No case, user, model, provider or library is named.

## Operations

`SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks` [C], `CancelTask`, `SubscribeToTask`. Every other method is -32601, also those of
protocol 0.3. A request without `A2A-Version: 1.0` is -32009. The service gets the token itself and checks it in its own transaction.

| Operation | Scopes [C] |
|---|---|
| A new message with `returnImmediately` | `investigations:create` |
| Any other message, and every `SendStreamingMessage` | `investigations:create` and `investigations:read`, both checked before anything is saved |
| `GetTask`, `ListTasks`, `SubscribeToTask` | `investigations:read` |
| `CancelTask` | `investigations:create` |

### A message

```json
{"message": {"messageId": "key-1", "role": "ROLE_USER", "parts": [{"data": {"case_id": "case-f3f649a4"}}]},
 "configuration": {"returnImmediately": true}}
```

- **New message**: exactly one data part, an object with exactly `case_id`, a string of 1 to 200 characters. `messageId` has 1 to 200 characters [C], and is the
  service's `request_key`, unchanged. The role is `ROLE_USER`. Anything else is -32602.
- **`contextId`**: the server assigns it, one for each task and always the same one. A new message that brings one is refused: -32602.
- **Ignored**, never saved and never sent back [C]: metadata, extensions, `referenceTaskIds`, `tenant`, `historyLength`, file names. A push configuration
  is not ignored: -32003, and nothing is saved.
- **Repeat**: the same `messageId` and case give the same task as it is now, also after its end and at a limit. With another case: -32602, `request_mismatch`.
- **Message to a task** (`taskId`): its parts may be anything and mean nothing. An unfinished task comes back at once and unchanged [C], and nothing is saved. A finished
  task is -32004. A `contextId` that is not the task's is -32602. A task of someone else is -32001, whatever else is wrong.
- **Blocking send**: returns once the task is final or `AUTH_REQUIRED`, or after `SEND_SECONDS` as it is. It checks the token while it waits. Many waiting sends hold up
  neither the console nor other clients, so they must not keep threads: a client can have 30 of them. Once its client has gone, a send stops looking.
- **JSON-RPC `id`**: a text with half a surrogate pair (`"\ud800"`) cannot be sent back. For every operation it gives HTTP 200 and one JSON answer with -32600 and `id` null,
  and nothing is saved. Any other text comes back as it was.

### A task

```json
{"id": "9b1c…", "contextId": "…",
 "status": {"state": "TASK_STATE_AUTH_REQUIRED", "timestamp": "2026-12-26T10:00:00.123Z",
            "message": {"messageId": "…", "role": "ROLE_AGENT", "taskId": "9b1c…", "contextId": "…",
                        "parts": [{"text": "A person must decide the case in the console."}, {"data": {"handle": "9b1c…", "…": "…"}}]}},
 "artifacts": []}
```

- `id` is the run ID, which is the service's handle. There is never a `history` or `metadata` [C].
- **`status.message`** [C] has two parts in every state: a sentence by code, and T13's investigation, with its ten fields. `handle` is the task's ID and `summary` is
  the same sentence. The sentence differs for each state of a case; that of `in_review` has the words "person" and "console".
- **`artifacts`**: one for a `COMPLETED` task, with one data part, the same investigation, and always the same `artifactId`. None in any other state.
- **`timestamp`** [C]: `cases.updated_at`; for a refused case `client_requests.created_at`.

| Case | Task |
|---|---|
| `queued` | `SUBMITTED` |
| `investigating`, `decision_queued` | `WORKING` |
| `in_review` | `AUTH_REQUIRED` |
| `posted`, `already_posted`, `closed_match`, `closed_no_correction`, `closed_rejected` | `COMPLETED` |
| `cancelled` | `CANCELED` |
| refused: `unknown`, `open`, `posted` | `REJECTED` |

**`CancelTask`** gives the task without the data part and without artifacts [C]. After a decision was queued, and in every final state, it is -32002.

**`ListTasks`** [C]: the client's own tasks that A2A started, newest `timestamp` first. `pageSize` 1 to 100, default 50; `pageToken`; the filters `contextId`,
`status` and `statusTimestampAfter`; `includeArtifacts`. A wrong size or token is -32602.

### Streams

- The first event is the whole `task`. Then one `statusUpdate` for each new state of the case that the server sees, never two for the same state. A completed task sends an `artifactUpdate` just
  before its last `statusUpdate`. The stream ends with the task, and stays open in `AUTH_REQUIRED`.
- `SendStreamingMessage` for something that is over (a repeat, or a refused case) gives the task and ends. `SubscribeToTask` for a finished task is -32004. A message to an unfinished task is like subscribing.
- **The token is checked before each event.** Once it does not work, the next event is an error (`event: error`, -32600, `token`) and the stream ends. A demoted owner may still read; a disabled one may not.
- **Two open streams a client**, over all its tokens. The third is refused before anything is saved: -32600, `limit` with `"limit": "streams"`. A place is free again when the stream ends, fails, was never opened, or its client has gone.
- After `STREAM_SECONDS` a stream ends without an error [C]. The task goes on, and the client can subscribe again.
- An error before the first event is a normal JSON answer, not a stream.

## Errors

HTTP status 200, in the SDK's shape. Our own `code` is in the metadata of `ErrorInfo`, so the official client has it in `error.data` [C]:

```json
{"code": -32600, "message": "…", "data": [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "INVALID_REQUEST",
                                           "domain": "a2a-protocol.org", "metadata": {"code": "limit", "limit": "active"}}]}
```

| Number | Exception of the SDK | `code` | When |
|---|---|---|---|
| -32600 | `InvalidRequestError` | `scope`, `role`, `token` | `PermissionDenied`, `TokenRefused` |
| -32600 | `InvalidRequestError` | `limit`, with `limit` | `ClientLimit` (`active`, `waiting`, `daily`), and `streams` |
| -32602 | `InvalidParamsError` | `invalid`, `request_mismatch` | wrong format; `RequestMismatch` |
| -32001 | `TaskNotFoundError` | | unknown, or another client's: the same bytes |
| -32002 | `TaskNotCancelableError` | | `StateConflict` |
| -32003 | `PushNotificationNotSupportedError` | | the four push operations, and a push configuration in a message |
| -32004 | `UnsupportedOperationError` | | finished tasks; `GetExtendedAgentCard` |
| -32603 | `InternalError` | `internal` | anything else: the message says nothing, and the log has only its kind and place |

**An error stores nothing.** A refused case (`REJECTED`) is a task and is stored. Our messages never repeat what was sent; what the SDK refuses before our handler (JSON, types) has the SDK's own text.

## Privacy and traces

- No answer has a note, reference text, explanation, saved error, name or placeholder. `restore` and `load_names` are not used here.
- The gate's span is the only one. The SDK's own tracing must be off (F-22) also if something else imported the SDK first.
- The token is in no log.

## `recon demo-a2a`

```python
def run_demo(settings: Settings, *, check: bool = False, recordings: Path | None = None,
             command: Sequence[str] | None = None, cases: Sequence[RefundCase] | None = None,
             case_id: str = "case-f3f649a4") -> None
```

- **The story**: a console with the A2A server on a free port of 127.0.0.1, a client and a token of its own, a worker. The official client finds the Agent Card, sends the case and follows it in a stream. The
  worker is killed by the crash point `mid_model_call` for `system2`, another one goes on, the task reaches `AUTH_REQUIRED`, the script approves with an account that does not own the client, and the task ends `COMPLETED`.
- **Command line**: `--check` also looks at what the databases hold; `--recordings DIR`, default `tests/recordings`. The command calls `run_demo` of its module with `check` and `recordings` by name.
- **It never costs anything** [C]: the command always replays, has no `--live`, and passes no key on, whatever the environment says. Of the settings it takes only `RECON_DATA_DIR`. `run_demo` itself uses the mode it is given,
  so that the tests can give it a worker with fake models: `command` is that of `Supervisor`, `cases` that of `create_app`.
- **Files**: one new folder, `<data folder>/demo/<any name>`, as T11's demo makes.
- **Failure**: `run_demo` raises `recon.demo.DemoError`, also if no worker was killed. The command then prints one line, `recon: …`, on stderr and gives 1. No worker is left, whatever happens, with one exception: if the demo itself is killed hard, its worker can stay, as the supervisor of the console lets it.
- **Output** names the case, the states `AUTH_REQUIRED` and `COMPLETED`, and the process IDs of both workers. It has no path, token, key, name or placeholder, and nothing goes to stderr if all is well.

With the committed recordings `recon demo-a2a --check` gives 0. The tests here use fake models, so that a new recording changes nothing.

## What this relies on in a2a-sdk 1.4.1

Read in the installed package (`a2a/…`):

- `utils/errors.py`, `JSON_RPC_ERROR_CODE_MAP`: `TaskNotFoundError: -32001`, `TaskNotCancelableError: -32002`, `PushNotificationNotSupportedError: -32003`, `UnsupportedOperationError: -32004`, `VersionNotSupportedError: -32009`.
- `utils/constants.py`: `AGENT_CARD_WELL_KNOWN_PATH = '/.well-known/agent-card.json'`; `MAX_LIST_TASKS_PAGE_SIZE = 100`; `INTERRUPTED_TASK_STATES` has `TASK_STATE_AUTH_REQUIRED`.
- `server/routes/jsonrpc_dispatcher.py`: "Eagerly fetch the first event to trigger validation/upfront errors": so an error before the first event is no stream.
- The same file: `except Exception as e: … InternalError(message=str(e))`, after `logger.exception('Unhandled exception')`. **The text of an unexpected error would reach the client and the log**, so the handler must catch it.
- `utils/telemetry.py`: `env_value = os.getenv(ENABLED_ENV_VAR, 'true')`, read on import, and `def disable_tracing()`: "Turns legacy tracing off for the rest of the process." Only the second works if the SDK was imported before.
- `utils/version_validator.py`: "If the header is missing or empty, it is interpreted as … ('0.3')."
- `client/transports/jsonrpc.py`, `_create_jsonrpc_error`: `a2a_data = d.get('metadata')`; `_handle_http_error` also reads the gate's 401 as `InvalidRequestError`.

In the specification (a2a-protocol.org, read on 2026-12-28 through a summarising reader, so check the wording before quoting it further):

- Blocking: wait for a terminal state "or an interrupted state (TASK_STATE_INPUT_REQUIRED, TASK_STATE_AUTH_REQUIRED) before returning."
- "If an agent cannot accept a client-provided contextId, it MUST reject the request with an error and MUST NOT generate a new contextId."
- "Agents MUST reject messages containing mismatching contextId and taskId."
- "The operation MUST return a Task object as the first event in the stream." "The stream MUST terminate when the task reaches a terminal state."
- "Implementations MUST return tasks sorted by their status timestamp time in descending order." "If unspecified, at most 50 tasks will be returned." Without `includeArtifacts` "the artifacts field MUST be omitted entirely".
- "Servers MUST NOT reveal the existence of resources the client is not authorized to access."

## Choices made here

1. **`/a2a`**: next to `/mcp`, and F-21 has nothing against it.
2. **The numbers can be replaced**, since no test should wait 120 seconds. One test checks their values.
3. **`ListTasks`**: §7 does not mention it, X-11 in the history does, and the official client has it.
4. **Two scopes for what waits or streams**: it tells later states, which `investigations:read` is for. Starting alone tells no more than MCP's `start_investigation`.
5. **The investigation is in every status**: a client must see the proposal while a person decides, and why a case was refused. An artifact is only for results.
6. **A message to a task never waits**: §7 says "returns it unchanged".
7. **Our codes for scopes and limits use -32600**, as the gate does. The protocol has no number for them.
8. **`CancelTask` tells only the state**: as in T13, a token may cancel and not read.
9. **No history**: it would give the client's own text back, and we do not save it.
10. **A stream that is too old ends quietly**: nothing is wrong, and an error would look like a failed task.
11. **The demo approves by itself**: T11's demo already shows a person at the terminal.
