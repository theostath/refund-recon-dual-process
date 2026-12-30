# T13 interface

What the T13 tests assume of `src/recon/interfaces/mcp.py` and `src/recon/interfaces/auth.py`. T14 builds on
`auth.py`. `§n` is a section of `specs/contract-refund-reconciliation.md`. **[C]** marks something the contract does
not say; the reason is under [Choices made here](#choices-made-here). `Shared`, `Mountable` and `create_app` are those of
`tests/t12_console/INTERFACE.md`, `Service` and its errors those of `tests/t10_workflows/INTERFACE.md`, `authorize` that
of `tests/t06_people/INTERFACE.md`.

## Changes outside T13

**`Shared` gets one more field, `cases: Mapping[str, RefundCase]`**: the cases that `create_app` serves, by ID. It is one
line in the class and one argument in `create_app` (`src/recon/console/app.py`), which already has this mapping for the console.
`list_cases` and `get_case` need it, and nothing public gives it. Calling `load_served()` again would be wrong when `create_app` gets
`cases`. The coordinator makes this change; the tests make every `Shared` through `create_app`.

Nothing else is needed. T12's table of routes stays as it is, because its tests mount no interface.

## `recon.interfaces.mcp`

```python
def mount(app: FastAPI, shared: Shared) -> AbstractAsyncContextManager[object]
```

- It adds one route, exactly `/mcp`; `/mcp/` and anything below it is a 404. What it returns runs the session manager,
  so it is new for each call.
- **Stateless**: no `Mcp-Session-Id`, no stream, no subscriptions. Every answer to a request is one JSON document [C], so
  only `POST` is served and any other method is a 405. Both the handshake versions and 2026-07-28 work.
- **The SDK's own tracing is off** (F-22), and its Host and Origin check gets exactly `shared.hosts` and `http://` with each of them,
  so that they are also checked without the console before it.
- Tools run outside the event loop: while one waits for the database, the console still answers.

## `recon.interfaces.auth`

```python
REQUESTS_PER_MINUTE = 30
MAX_BODY_BYTES = 65_536
TOKEN = "recon.client_token"        # key in the ASGI scope: the token, for the app behind the gate

class RequestLimit:                 # may be used from several threads
    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None
    def take(self, client_id: str) -> int | None
        # None: the request is counted and may go on. Otherwise: whole seconds to wait, 1 to 60

REQUESTS: RequestLimit              # the one of this process, for MCP and A2A together

class ClientGate:                   # ASGI middleware around the app of one interface
    def __init__(self, app: ASGIApp, *, shared: Shared, interface: Interface) -> None
```

## Every request to `/mcp`

Checked in this order. A later check only happens if the earlier ones passed.

| | Status | `code` |
|---|---|---|
| Host, and an Origin if there is one: the console does this before us | 400, 403 | `host`, `origin`, in the console's shape |
| `Authorization: Bearer TOKEN`, once, `Bearer` in any case, and `authorize` for this interface | 401 | `token` |
| 30 requests a minute | 429 | `rate` |
| 65,536 bytes, counted as they arrive | 413 | `too_large` |
| What the SDK refuses: method, `Accept`, JSON, protocol version | 4xx | its own |
| Anything unexpected in the gate or behind it, such as a database that cannot be read | 500 | `internal`, with the JSON-RPC code -32603; the log has only its kind and place |

- **A missing Origin is fine**, because the token is valid by then. **Cookies and the query are ignored**: a token there, or a person's session, is
  the same as nothing.
- **What counts as a request** [C]: every HTTP request with a valid token, whatever it asks and also if it then turns out too large or invalid. So a client's
  handshake counts, and a repeated `request_id` too. A request without a valid token counts for nobody, and one that got a 429 is not counted.
- **The minute slides** [C]: a request is refused if 30 were counted in the 60 seconds before it. One that is exactly 60 seconds old is out.
- **A client is counted once**, whichever of its tokens it uses, and over MCP and A2A together. Two clients of one person are two clients.
- **401** has `WWW-Authenticate: Bearer`. It is the same answer, byte for byte, whatever is wrong with the token. **429** has `Retry-After` with what `take` gave.
- **No answer has a `Content-Length`** (F-21), also no 401, 405, 413 or 429. The console leaves it out of its own answers too, if the path has a part
  `mcp` or the request has an `MCP-Protocol-Version` header: its refusals of a Host or an Origin, and its 404 for `/mcp/`.

The three refusals of the gate have a body that the official client turns into an `MCPError` with this code, message and data:

```json
{"jsonrpc": "2.0", "id": null, "error": {"code": -32600, "message": "The token is missing or not valid.",
                                         "data": {"code": "token"}}}
```

## Tools

Exactly these six. Each has a description, an input schema with exactly the arguments below, all of them required strings of 1 to 200
characters [C], and refuses any other argument [C].

| Tool | Scope | Arguments | Result |
|---|---|---|---|
| `list_cases` | `cases:read` | | `{"cases": [{"case_id", "status"}]}`, by ID |
| `get_case` | `cases:read` | `case_id` | see below |
| `start_investigation` | `investigations:create` | `case_id`, `request_id` | an investigation |
| `get_investigation` | `investigations:read` | `handle` | an investigation |
| `cancel_investigation` | `investigations:create` | `handle` | `{"handle", "state": "cancelled"}` |
| `get_report` | `reports:read` | | see below |

A result is given twice, as the protocol wants: in `structuredContent`, and as JSON in a single text block. A field without a value is there and `null`.
Money and names of fields are as in the console's API: `*_cents`, and `*_nusd` for billionths of a dollar, with `unknown_costs` beside `cost_nusd`.

**`status`** [C] of a case, in the current book: `available`, `open` or `posted`. The last two are what `refused` would say if it were started now. No
answer says who has a case open, or how it went.

**`get_case`**: from the records alone, so nothing of anyone's investigation is in it [C]. `candidates` are the possible corrections of `compute_facts`.

```json
{"case_id": "case-f3f649a4", "status": "available", "record_ids": ["booking-0f…", "payment-51…", "fare-a2…"],
 "clear_match": false, "amount_at_stake_cents": 70510,
 "candidates": [{"id": "c-b393…", "type": "posted_to_wrong_booking", "record_ids": ["refund-df5d5ebc"],
                 "amount_cents": 70510, "counterparty": null, "target_record_id": "booking-4051e328"}],
 "summary": "…"}
```

`record_ids` are those of the booking, payment, fare rules, refunds, settlement, chargebacks and linked bookings, in this order. Notes are free text and are not
mentioned. **A case that the console does not serve is `not_found`**, also if the database has it.

**An investigation**: the fields of T10's `Investigation`, and a summary.

```json
{"handle": "9b1c…", "case_id": "case-f3f649a4", "refused": null, "state": "in_review",
 "candidate": {"id": "c-b393…", "type": "posted_to_wrong_booking", "record_ids": ["refund-df5d5ebc"],
               "amount_cents": 70510, "counterparty": null, "target_record_id": "booking-4051e328"},
 "reasons": ["high_value"], "check": "passed", "cost_nusd": 2014454, "unknown_costs": 0, "summary": "…"}
```

- `start_investigation` returns at once. The request key of the service is `request_id`, unchanged.
- **A case that is unknown, open or posted is not an error**: `refused` says which, `state` is `null`, and a repeat gives the same answer.
- `get_investigation` does not wait: it gives what is saved now.

**`get_report`**: `{"cost_nusd": 4283006, "unknown_costs": 1, "verdict": {…}, "summary": "…"}`. The two costs are those of `budget` in the
console's `GET /api/summary`: live attempts of everyone, known costs only.

`verdict` is what the file `mcp.VERDICT_FILE` (`evaluation/verdict.json`, committed) holds: the result of the final test, once for all. No case is in it, only
the rule of section 10 and what it was applied to. It is read at every call.

```json
{"worth_it": false, "near_system2": true, "cheap_enough": false, "ahead_of_system1": false, "no_more_wrong": true,
 "cases": 50, "repeats": 3, "model": "anthropic/claude-haiku-5.5", "effort": "low", "manifest_hash": "6c80…"}
```

The summary has the words "was worth it" or "was not worth it", and the number of cases. If the file is missing, or does not have exactly these fields with
these types, `verdict` is `null` and the summary has the words "no verdict yet". The committed file says the same as `docs/results/final-test.md`.

**Summaries** are sentences written by code from the other fields. That of an investigation `in_review` has the word "person". Nothing from a note, a reference text,
an explanation or a saved error is in any answer.

## Errors of a tool

HTTP status 200, `isError: true`, and in both places the console's shape. The message is a sentence. `state` is only there for `conflict`, `limit` only for `limit`.

```json
{"error": {"code": "limit", "message": "…", "limit": "active"}}
```

| `code` | When |
|---|---|
| `scope`, `role` | `PermissionDenied`: the token lacks the scope, or its owner's role does not allow it now |
| `not_found` | a case that is not served; a handle that is unknown, or that of another client: the same answer for both |
| `conflict` | cancelling after a decision was queued, or in a final state; `state` is `StateConflict.state`, so `refused` for a refused start |
| `limit` | `ClientLimit`, with `limit`: `active`, `waiting` or `daily` |
| `request_mismatch` | the `request_id` was used for another case |
| `invalid` | an argument is missing, unknown, or not as described; the message does not repeat what was sent |
| `token` | the token stopped working after the gate had let the request in |
| `internal` | anything else; the message says nothing about it |

The scope is checked before the arguments are looked up in the database. An unknown tool is an error, of the protocol or of the tool. The checks that count are those in the
transaction: the service gets the token itself, and `list_cases`, `get_case` and `get_report` call `authorize` in the read transaction that they use.

## Traces

`ClientGate` runs each request that it lets through in one span `outside.request`, with the attributes `interface` and `client_id`. It is a **root span** whatever the
caller sends, and a valid `traceparent` header becomes its only link, also if it says "not sampled". A trace in the `_meta` of an MCP request is ignored. The token is in no span and no log.

## For T14

- Wrap the A2A app, but not the Agent Card, in `ClientGate(app, shared=shared, interface="a2a")`. The token is in `scope[TOKEN]`.
- It reads a request's body whole and never collects an answer, so streams pass. **"2 open streams" is yours to count**: MCP has none.

## Choices made here

1. **JSON and no event streams**: every tool returns at once, and without streams there is none to count, to check again or to hang.
2. **Errors of a tool are results**, so that the model behind the client can read them. Errors of the connection are HTTP statuses.
3. **Every valid HTTP request counts**, since the gate must decide before it reads the body. §7 recognises a repeat before "limits" are checked; that holds for the limits of
   investigations and money. A repeat that gets a 429 has started nothing either, and works a minute later.
4. **The count is in memory**: a restarted console starts at zero. The limits that protect money are in the database.
5. **A sliding minute**, because fixed ones let 60 requests through in two seconds.
6. **`status` and records only in `get_case`**: outcomes of others are another client's or a person's work. The client's own are in `get_investigation`.
7. **`cancel_investigation` gives only the state**: a token may be allowed to cancel and not to read.
8. **200 characters**, since `request_id` and `case_id` are saved. Real ones have fewer than 70.
9. **Refused requests leave no span**: otherwise anyone without a token could fill the disk.
