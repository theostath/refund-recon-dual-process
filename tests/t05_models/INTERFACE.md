# T5 interface

What the T5 tests assume about `recon.models`. The tests in this folder check it, and T7 to T11 and
T15 build on it. `§n` is a section of `specs/contract-refund-reconciliation.md`. Tables, settings and
sessions are those of `tests/t02_contracts/INTERFACE.md`. **[C]** marks something the contract does
not say; the reason is under [Choices made here](#choices-made-here).

## Calls

One `ModelAccess` serves a whole process. It can be used from several threads.

```python
class ModelAccess:
    def __init__(
        self,
        engine: Engine,
        *,
        budget: Callable[[], int],                     # nano-dollars, read for every new attempt (§4)
        typesafe_api_key: SecretStr | None = None,
        openrouter_api_key: SecretStr | None = None,
        client_daily_nusd: int = 250_000_000,          # §7: $0.25 a day for each client
        recordings: Path | None = None,                # read in replay mode
        record: bool = False,                          # in live mode, also write to `recordings`
        replay_delay_seconds: float = 0,
        transport: httpx2.BaseTransport | None = None, # None: HTTPS, see below
        clock: Callable[[], float] = time.time,        # seconds since 1970 UTC
        monotonic: Callable[[], float] = time.monotonic,  # measures the length of a call
        sleep: Callable[[float], None] = time.sleep,   # used only for the replay delay
        crash: Callable[[CrashPoint, Call], None] = ...,  # does nothing by default
    ) -> None

    def ask_system1(self, call: Call, *, state: str | Mapping[str, Any] | Sequence[Any],
                    questions: Mapping[str, typesafe_sdk.Choice | typesafe_sdk.Noul]) -> System1Answer
    def ask_system2(self, call: Call, *, messages: Sequence[Mapping[str, Any]],
                    output_schema: type[BaseModel], tools: Sequence[Mapping[str, Any]] = (),
                    allow_tools: bool = True) -> System2Answer
    def close(self) -> None                            # leaves the engine open

CrashPoint = Literal["mid_model_call", "after_response_before_save"]
```

`Call` is a frozen dataclass, given by keyword:

| Field | Meaning |
|---|---|
| `workflow_id`, `purpose`, `turn = 0`, `revision = 0`, `output_try = 0` | The workflow and the call key (§4) |
| `settings: RunSnapshot` | The run's snapshot: models, limits and mode |
| `repeat: int = 0` | The run's repeat number. Used only to choose a recording |
| `run_id`, `case_id`, `client_id`: `str \| None = None` | Saved with the attempt; they choose the limits that apply |

Both answers are frozen and have `attempt_id: str`, `request_hash: str` and `reused: bool`.

- `System1Answer`: `choices: Mapping[str, typesafe_sdk.ChoiceAnswer]` and `yes_no: Mapping[str, float]`,
  by question name.
- `System2Answer`: `message: dict[str, Any]`, the complete assistant message exactly as it came;
  `tool_calls: tuple[ToolCall, ...]`; `output`, an instance of `output_schema`, or `None` when the
  model called tools. `ToolCall` has `id`, `name` and `arguments`, the unparsed JSON string.

## What one call does

1. Refuse a snapshot outside the catalogue, then build the request body and refuse one that is too
   large. `request_hash` is lowercase hexadecimal and depends on the provider and
   the body only.
2. If a completed attempt has the same workflow, call key and hash, answer from it. This comes before
   every check below, also in replay mode.
3. If the provider is paused, raise `ProviderPaused`. In live mode only.
4. In one `store.write_session`: check the limits, and insert the attempt as `started` with its
   reserve and `cost_nusd` NULL. Commit. No transaction is open during the provider call.
5. `crash("mid_model_call", call)`, then the request [C].
6. `crash("after_response_before_save", call)`, then complete the row.

If a crash hook raises, the exception passes through and the row stays `started`. The same holds for
any other `BaseException` that is not an `Exception`.

**Rows.** `provider` is `typesafe` or `openrouter`; `model` is the requested one; `process_id` is
`os.getpid()`; `mode` is the snapshot's; `response` is the provider's whole JSON body.
`attempt_number` starts at 1 and grows for each workflow, call key and hash [C]. `served_provider` is
OpenRouter's `provider` field; Jev reports none, so it is NULL.

**Reserve.** `(bytes of the request body + INPUT_ALLOWANCE_TOKENS) * input + max_tokens * output`, at
list price. The allowance covers what providers add: Jev reports 357 tokens for a documented request
of 359 bytes, and OpenRouter documents 302 output tokens for a `max_tokens` of 300. The body is
counted as compact JSON in UTF-8, with non-ASCII characters unescaped, which is what both SDKs send [C].

**Cost.** System 2: `usage.cost`, converted to whole nano-dollars without losing one to float
rounding. System 1: `usage.input_tokens` at list price. A real cost above the reserve is saved as it
is. A response without that figure leaves `cost_nusd` NULL. A failed attempt costs 0 if the provider
refused it with a 4xx status other than 408, and is otherwise unknown (NULL) [C].

Prices are in the catalogue below, and nowhere else.

**Limits.** For each limit, `spent + reserve` may equal it but not pass it. `spent` adds up
`cost_nusd`, or `reserve_nusd` where the cost is NULL, over attempts whose `mode` is `live`:

| `limit` | Attempts counted | Maximum |
|---|---|---|
| `budget` | all | `budget()` |
| `case` | same `run_id` and `case_id`; checked if both are given | `settings.system2.case_cost_nusd` |
| `client_day` | same `client_id`, `started_at` in the current UTC day [C]; checked if given | `client_daily_nusd` |

## The System 2 catalogue (§4, "Choosing the System 2 model")

```python
@dataclass(frozen=True)
class Price: input_nusd: int; output_nusd: int                 # nano-dollars for each token
@dataclass(frozen=True)
class System2Model: provider: str; price: Price; case_cost_nusd: int; efforts: tuple[str, ...]

SYSTEM2_MODELS: dict[str, System2Model]    # in the order of the contract's table
SYSTEM1_PRICES: dict[str, Price]           # {"jev-1.16.0": Price(42, 0)}
INPUT_ALLOWANCE_TOKENS = 500
MAX_REQUEST_BYTES = 100_000

def choose_system2(snapshot: RunSnapshot, model: str, effort: str | None = None) -> RunSnapshot
```

Prices and the allowance are read at call time.

| Model | Provider | Input | Output | Case limit | Efforts |
|---|---|---|---|---|---|
| `anthropic/claude-haiku-5.5` | `anthropic` | 100 | 500 | 50000000 | `low`, `high` |
| `mistralai/mistral-5-flash` | `mistral/zdr` | 105 | 300 | 50000000 | `low`, `high` |
| `openai/gpt-6.1-terra` | `openai` | 1000 | 5000 | 150000000 | `low`, `high` |
| `anthropic/claude-sonnet-5.6` | `anthropic` | 2000 | 10000 | 300000000 | `low`, `high` |

- `choose_system2` is pure. It returns a new snapshot whose `system2` has the model, its provider and
  its case limit; everything else, with `max_tokens`, stays. Without `effort` the snapshot's own is
  kept, and must be offered too [C]. An unknown model or effort is an `InvalidCall` that names the
  allowed ones.
- **Whoever starts a run calls it, also for the default:**
  `choose_system2(snapshot, snapshot.system2.model)`. `SYSTEM2__MODEL` alone changes the model but not
  the provider or the case limit.
- `ask_system2` refuses a snapshot whose model is not in the catalogue, whose provider is not that
  model's, or whose effort is not offered [C], in live and in replay mode, before anything else.
- A body over `MAX_REQUEST_BYTES` is refused for both systems, counted as for the reserve.

## Requests

Only the transport is replaced in tests, so the real SDKs build and read every request. SDK retries
are off.

**Time.** `settings.limits.call_timeout_seconds` is both the SDK's timeout for each network operation
and the limit for the whole call, from sending the request to the last byte. Once that many seconds
have passed, the call ends with a retryable `ProviderError` with status `None`, the row is `failed`,
the cost is NULL, and the response is closed. A response that ends exactly at the limit is too late.
`monotonic` measures this; `clock` is wall time, which can be adjusted, and is used for saved times,
the client's day and the pause. The total is checked when headers or a chunk arrive. In a silence the
SDK's timeout ends the call, so the last silence can add at most one more timeout.


- System 1: `POST https://api.typesafe.ai/v1/systemone` with `model`, `state` and `questions`. The
  order of a choice's options is kept, and is part of the hash.
- System 2: `POST https://openrouter.ai/api/v1/chat/completions` with `model`, `messages` unchanged but for the cache marker behind Claude's system prompt (A-23),
  `max_tokens`, `reasoning: {"effort": …}`,
  `provider: {"order": [<provider>], "allow_fallbacks": false, "require_parameters": true,
  "max_price": {"prompt": …, "completion": …}}`, `service_tier: "default"`, and
  `response_format` of type `json_schema`, `strict`, in which every object lists all its properties as
  required and allows no others. `tools` is sent if there are any. `allow_tools=False` keeps them and
  adds `tool_choice: "none"`: OpenRouter wants the tools in every request of a conversation that has
  used them, and the final answer may not call any [C].
- `max_price` is the catalogue's price in dollars for a million tokens, as a number or a string: the
  guide shows numbers and the API's schema strings. A provider that raises its price then refuses
  the request instead of costing more. `service_tier` is needed because `openai` also matches
  `openai/fast` when that tier is let in, and a default tier set for the workspace does that.
  `mistral/zdr` is an endpoint's full slug and does not match `mistral/contributor`. As the price is
  part of the body, changing one changes the request hashes, and recordings must be made again [C].
- With `transport=None`, requests go through
  `httpx2.HTTPTransport(verify=<truststore.SSLContext>)`, looked up on the `httpx2` module when
  `ModelAccess` is built.

## Errors

All derive from `ModelError(Exception)`, have `retryable: bool`, and survive pickling with their
attributes, because DBOS saves a step's error with pickle.

| Error | When | `retryable` | Attributes | Row |
|---|---|---|---|---|
| `ProviderError` | the provider failed or refused | 408, 429, 5xx, timeout, connection, a malformed 200: yes. Other 4xx: no | `provider`, `status: int \| None` | `failed`, with `error` |
| `ProviderPaused` | see below | yes | `provider`, `retry_after_seconds: float` | none |
| `LimitExceeded` | over a limit | no | `limit`: `budget`, `case` or `client_day` | none |
| `InvalidOutput` | the answer is cut off or does not match | no | `reason`: `cut_off` or `schema`; `message`, the assistant message; `attempt_id` | `completed`, with its cost |
| `UnknownRequest` | replay has no recording | no | `request_hash`, `repeat` | none |
| `InvalidCall` | no key in live mode, a choice outside the catalogue, a System 1 model without a price, a body that is too large, no questions | no | | none |

- **One attempt for each method call.** T5 never retries. The caller retries when `retryable` is true.
- **An error inside a 200.** OpenRouter can answer 200 with `error` at the top level or on the choice.
  Its `code` is the `status`. A 200 that is not the documented shape, or lacks an answer to a
  question, is a `ProviderError` with status 200.
- **`InvalidOutput`** means: ask again once with `output_try + 1`. The same call key raises it again
  from the saved row, without a request. `finish_reason` `length` is always `cut_off`, even if the text
  happens to parse. Arguments of tool calls are not checked here; that is T8's rule.
- **Pause.** `limits.provider_failures` retryable `ProviderError`s in a row pause that provider for
  `limits.provider_pause_seconds`. Other errors neither count nor reset. A completed response resets,
  including one with invalid output. After the pause one more failure pauses again [C]. The count is
  kept in memory, so a new process starts at zero [C].
- **Keys** never appear in an error, its traceback or its pickle, in `repr`, in rows, in recordings
  or in logs from INFO up, even if the provider's own error text repeats one. (The TypeSafe SDK's DEBUG
  log hides the header but prints bodies.)

## Replay

Each recording is one UTF-8 JSON file, `{request_hash}.{repeat}.json`, an object with `provider` and
`response`, the whole response body. No headers. Other fields are allowed.

In replay mode nothing is sent, no key is needed, no limit applies and nothing is paused. Rows are
saved with mode `replay` and the recorded tokens and cost. The crash hooks run. If
`replay_delay_seconds` is over 0, `sleep` is called once, after `mid_model_call` and while the row is
`started`. With `record=True`, live responses are written once they complete; an existing recording
for the key is replaced.

## For later tasks

- T5 emits no spans. T9 builds an attempt's span from its saved row, called from T10's steps, with
  `attempt_id` and `reused`.
- When T8 asks again after `InvalidOutput`, it adds the reason to the messages. The retry then has
  another request hash, and so its own recording.

## Choices made here

1. **The snapshot travels in `Call`**, because one worker serves runs with different snapshots, while
   the pause belongs to the process.
2. **The input is the whole request body**, because schemas, tools and option names are paid for too.
3. **`mid_model_call` runs before the request leaves.** For the database this cannot be told apart
   from a kill during the call, and it wastes no money in a live demo.
4. **Attempts are numbered within a call key and hash**, as the table's unique key suggests.
5. **A 4xx costs 0**; without this, rate limits would eat the budget. Timeouts, 5xx and lost
   connections stay unknown and keep their reserve.
6. **A client's day is the UTC calendar day.** `client_daily_nusd` is an argument, because T2 keeps
   client limits out of `Limits`. T5 counts attempts only. The $0.05 reserved when an investigation
   starts is checked by whoever inserts the `client_requests` row.
7. **The pause is in memory**, and the first failure after it pauses again: it is still at least the
   fifth in a row.
8. **Jev is priced at $0.042**, though it is billed at half that until 2026-12-31.
9. **A refused call saves no row.** Guardrail rows and spans for a refusal are the caller's.
10. **An effort that is not offered is refused like a model**, since nothing else can be chosen.
11. **SDK question types are used as they are**, instead of a second set with the same fields.
