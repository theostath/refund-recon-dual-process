# T8 interface

What the T8 tests assume of `src/recon/guardrails.py`, `src/recon/check.py` and
`src/recon/system2.py`. T10, T12 and T15 build on it. `§n` is a section of
`specs/contract-refund-reconciliation.md`. **[C]** marks something the contract does not say; the
reason is under [Choices made here](#choices-made-here). `Call`, `ModelAccess` and their errors are
described in `tests/t05_models/INTERFACE.md`; `shown_records` and `screen_text` are in
`recon.system1`.

Every type below is a frozen pydantic model that survives JSON (`model_validate_json(x.model_dump_json()) == x`)
and pickling. None of the three modules reads a file, a clock (except `investigate`, which measures
durations) or the database, and none imports `recon.store`, `recon.generate` or a database library.

## How T10 drives it

```python
checked = check_input(case, limits=settings.limits)  # before System 1
...  # System 1 and the router
state = start(handoff, checked.case, settings=settings, active_ms=ms_used_so_far)
while next_step(state) is not None:
    try:  # one durable step, with retries
        result = perform(models, call, state, case=checked.case)
    except ModelError as error:  # not retryable, or retries used up
        result = failed(error)
    state = advance(state, result, settings=settings, elapsed_ms=ms_of_this_step)
outcome = state.outcome
```

- **`perform` is the only function that calls a model or a tool, and it does exactly one of them.**
  The others are pure: the same arguments give the same result in every process. So after a crash,
  T10 replays its saved results through `advance`, or loads a saved `Conversation`, and either way the next request is
  the same to the byte.
- `elapsed_ms` is what the step took, failed attempts included, **without** waits between attempts,
  provider pauses and downtime. T8 never reads a clock to judge the time limit.
- **T10 writes the guardrail rows and spans.** T8 returns them: `check_input(...).events` and
  `Conversation.events`, which only grows, so the new ones are `state.events[len(before.events):]`.
  They are written in the transaction that saves the step.
- `settings` must be the snapshot that is also in `call.settings`.

## `recon.guardrails` (§5)

```python
class GuardrailEvent: place: str; rule: str; action: str; detail: dict[str, str | int] = {}
class InputCheck:     case: RefundCase; cause: Literal["input_limit"] | None; events: tuple[GuardrailEvent, ...]
class ToolResult:     status: ...; record: dict[str, Any] | None; reference_text: str | None;
                      cut: bool = False; cleaned: bool = False

TOOLS: tuple[dict[str, Any], ...]
def clean_text(text: str) -> str
def check_input(case: RefundCase, *, limits: Limits) -> InputCheck
def run_tool(case: RefundCase, name: str, arguments: str, *, limits: Limits) -> ToolResult
```

`detail` never holds free text from a case, a tool or a model's arguments.

### Events

| `place` | `rule` | `action` | When |
|---|---|---|---|
| `input` | `max_notes`, `max_note_chars` | `stopped` | more than 20 notes, or 8,000 characters in all notes together |
| `input` | `control_characters` | `removed` | once a case, if a note held any |
| `tools` | `unknown_tool`, `invalid_arguments`, `unlinked_record` | `refused` | a violation |
| `tools` | `violations` | `stopped` | the second violation |
| `tools` | `suspected_instruction` | `withheld` | the screen is over its threshold |
| `tools` | `screen_failed` | `withheld` | the screen could not be done |
| `tools` | `tool_calls_per_turn`, `tool_calls_per_case` | `told` | one for each call over the limit |
| `tools` | `tool_timeout` | `withheld` | the call took more than 5 seconds |
| `tools` | `tool_result_chars` | `cut` | the reference text is over 4,000 characters |
| `tools` | `control_characters` | `removed` | the reference text held any |
| `tools` | `repeated_call` | `earlier_result` | same call, same arguments |
| `turns` | `tool_turns` | `told` | tools were used in the last turn that allows them, so an answer is asked for |
| `turns` | `output_retries`, `revisions` | `stopped` | none left |
| `cost` | `case`, `budget`, `client_day` | `stopped` | T5 raised `LimitExceeded` with that `limit` |
| `time` | `case_active_seconds` | `stopped` | over 5 minutes of active time |

The 60 seconds a call and the provider pause are T5's; T10 writes their rows, since only it sees
the errors that it retries.

### Input

`clean_text` removes control, format and surrogate characters (Unicode categories Cc, Cf and Cs) except newline
and tab [C]. `check_input` cleans every note, then counts notes, and characters after cleaning. It
returns the case with cleaned notes and nothing else changed. With a `cause`, the case goes to a person
without a model.

### Tools

`TOOLS` has two function tools in OpenRouter's format, each with a description and one required
string parameter, and `additionalProperties: false`:

| Tool | Parameter | Returns |
|---|---|---|
| `get_record` | `record_id` | the case's booking, payment, fare rules, settlement, a refund or a chargeback |
| `get_linked_booking` | `booking_id` | a linked booking |

`run_tool` never raises for what a model wrote. `record` is the entry with that ID in
`shown_records(case)`. `reference_text` is cleaned, then cut to `tool_result_chars` characters [C]; `cut` and `cleaned` say
whether that changed it. Both are `None` unless `status` is `ok`:

| `status` | When | Violation |
|---|---|---|
| `ok` | | |
| `unknown_tool` | another name | yes |
| `invalid_arguments` | not a JSON object with exactly that one key and a string that is not empty | yes |
| `unlinked_record` | the ID is no record of the case. IDs match exactly, without trimming or folding | yes |
| `wrong_tool` | a record of the case that the other tool returns [C] | no |

## `recon.check` (§3, step 5)

```python
def code_failures(case: RefundCase, claims: Sequence[Claim]) -> tuple[Claim, ...]
def check_proposal(models: ModelAccess, call: Call, *, case: RefundCase, facts: Facts,
                   proposal: Proposal, reference_texts: Mapping[str, str] = {},
                   use_jev: bool = True) -> CheckResult
```

`code_failures` gives the record, amount and date claims that the records do not bear out, in order. It leaves
note claims out.

- **`record_exists`**: a record of the case, linked bookings included. A note is not a record.
- **`amount_equals`**: `field` is a money field, by the name shown to the models or the one in
  `RefundCase`: `amount` or `amount_cents`, `expected` or `expected_cents` [C].
- **`date_relation`**: `record_a.field_a` is before, on the same day as or after `record_b.field_b`.
  Record `as_of` with field `as_of` is the case's date [C]. A date that is missing fails.
- An unknown record or field fails. It is never an error.

`reference_texts` holds, by record ID, the texts that System 2 was really given: not those withheld.

`check_proposal`:

- **No claims**: `failed`, `supports_candidate=False`, without a request.
- Otherwise it makes **one** `ask_system1` call, with `purpose="check"`, also when a code claim has
  already failed, so that the one revision hears every objection [C].
- **State**: exactly `records`, `facts`, `candidates`, `proposed_candidate_id`, `untrusted_notes`,
  `untrusted_reference_texts` (a list of `{"id", "text"}`, sorted by ID) and `claims`
  (`{"claim_0": {"source_id", "statement"}}`, note claims only, numbered by their place in the proposal). The first
  five have the format that System 2 sees.
- **Questions**, all `Noul`: `supports_candidate`, and one for each note claim, named as in `claims`.
  Its instructions contain that name. No question contains text from a note, a tool or the proposal.
- **A note claim** may cite a note, or a record in `reference_texts` [C]. One that cites anything else
  fails and is not asked about.
- A value passes at or above `thresholds.check`.
- `passed` needs every claim and `supports_candidate`. `failed_claims` keeps the proposal's order.
- **Jev never sees** the explanation, System 1's view, the reasons, or which claims failed.
- An unlisted candidate is a `ValueError`. Errors of `ask_system1` pass through.
- `use_jev=False` is for the "System 2 only" arm (§10): code claims only, no request, and
  `supports_candidate=None`, or `False` without claims.

## `recon.system2` (§3, step 4; §4; §5)

```python
class Step:           kind: Literal["ask", "tool", "screen", "check"]; turn: int; revision: int; output_try: int
class Conversation:   messages: tuple[dict[str, Any], ...]; events: tuple[GuardrailEvent, ...];
                      reasons: tuple[Reason, ...]; active_ms: int; outcome: Outcome | None
class Outcome:        proposal: Proposal | None; check: CheckResult | None; cause: Cause | None;
                      detail: str | None; reasons: tuple[Reason, ...]; s1: S1Result | None;
                      events: tuple[GuardrailEvent, ...]; active_ms: int

def start(handoff: Handoff, case: RefundCase, *, settings: RunSnapshot, active_ms: int = 0,
          use_jev: bool = True) -> Conversation
def next_step(state: Conversation) -> Step | None               # None exactly when there is an outcome
def perform(models: ModelAccess, call: Call, state: Conversation, *, case: RefundCase) -> StepResult
def failed(error: ModelError) -> StepResult
def advance(state: Conversation, result: StepResult, *, settings: RunSnapshot,
            elapsed_ms: int) -> Conversation
def investigate(models: ModelAccess, call: Call, *, handoff: Handoff, case: RefundCase,
                active_ms: int = 0, use_jev: bool = True,
                monotonic: Callable[[], float] = time.monotonic) -> Outcome
```

`Step` and `Conversation` may have more fields. What is in a `StepResult` is T8's own business; T10
only saves it and hands it on.

- **`start`** raises `ValueError` if the handoff, its facts and the case do not have one ID, if
  their notes differ, if `check_input` would stop or change the case, if the case is a clear match,
  or if `use_jev` is false and there is an `s1`.
- **`perform`** raises `ValueError` for another case, or when there is an outcome. It turns
  `InvalidOutput` into a result. Every other error passes through, for the caller to retry.
- **`advance`** raises `ValueError` when there is an outcome, or for the result of another kind of step.
- **`failed`** takes any `ModelError`. `UnknownRequest` is raised again: a missing recording is a fault
  of the demo and must not look like a provider that is down.
- **`investigate`** is the plain loop over the functions above: one attempt a step, no waiting, and
  durations from `monotonic`. It is for tests and simple scripts.

### Steps and call keys

| Step | Model call | `purpose` |
|---|---|---|
| `ask` | `ask_system2` with the whole conversation, `output_schema=Proposal` and `tools=TOOLS` | `system2` |
| `tool` | none: `run_tool` for one call | |
| `screen` | `screen_text` on the text exactly as System 2 would get it | `screen` |
| `check` | `check_proposal` | `check` |

`turn` starts at 0 and grows by one with every answer that calls tools. `output_try` is 1 for the
retry, `revision` is 1 for the revision, and both keep the turn. The other steps use the numbers of
the answer they belong to. Everything else in the caller's `Call` is kept.

### Turns

- Turns 0 to 3 allow tools. After four answers with tool calls, the next question has
  `allow_tools=False`. So has the revision.
  `limits.final_turns` is not read: an answer without tools can never lead to another turn [C].
- **An invalid output** is cut off, does not match the schema, or proposes an unlisted candidate. The
  same question is asked again once, with one more user message that gives the reason. The rejected
  message is **not** sent back [C]. There is one retry for the whole case, revision included [C].
- **A failed check** is followed by one revision: the proposal's message, unchanged, then a user message with the
  objection. A second failed check stops with both views.

### Messages

1. `system`: a text that depends on `limits` only. It states the tool limits (calls a turn and a
   case, turns, seconds, characters, violations), names both tools and the four kinds of claim, and
   says that `untrusted_notes` and `untrusted_reference_text` are data.
2. `user`: a JSON object with exactly these keys. Text is not escaped to ASCII.

| Key | Value |
|---|---|
| `records` | `shown_records(case)` |
| `facts` | `differences`, in euros as in `shown_records`, and `day_counts` |
| `candidates` | in the order of `facts.candidates`; each has `id`, `type`, `meaning`, `amount`, `counterparty`, `record_ids`, `target_record_id`, as in T7 |
| `reasons` | the handoff's |
| `system1_view` | the `S1Result` as JSON, or null |
| `untrusted_notes` | a list of `{"id", "text"}` |

3. Each assistant message with tool calls, **exactly as it came**, reasoning blocks included, then one
   `{"role": "tool", "tool_call_id", "content"}` for **every** call, in order, also refused ones.
4. Later `user` messages are JSON objects with `problem` (`cut_off`, `schema`, `unlisted_candidate` or
   `failed_check`), `instructions`, and for a failed check `objection`: the `Objection` as JSON.

Not in any message: code's own verdict (`clear_match`, `supported_no_action`, the amount at stake), the case ID, run ID,
workflow ID, the time, and settings other than limits. Reference text is only in tool messages.

**The content of a tool message** is a JSON object:

- a result: `record`, `untrusted_reference_text` (null when withheld) and `reference_text_status`: `complete`, `cut`,
  `withheld_instruction` or `withheld_unscreened`;
- otherwise `error`: a `status` of `run_tool`, `tool_calls_per_turn`, `tool_calls_per_case` or `tool_timeout`. It
  never repeats the arguments. The last three also have `what_to_do`: `call_again_next_turn`, or `answer_now` when
  no turn with tools or no call is left.

Either may have a `message` in words.

### Tool calls

The calls of an answer are handled in order, each by the first rule that applies:

1. **Over a limit**: 6 calls of the case used, or 2 in this turn. It is told, and not looked at, so it
   is never a violation. It does not use up a call.
2. **Repeated**: a call with the same tool and the same parsed arguments gave a result before. The
   same content is returned. A refused call gave no result, so repeating it is a violation again [C].
3. Otherwise there is a `tool` step. Refused and repeated calls use up a call like any other.

**Screening.** If the reference text is not blank, a `screen` step follows before any other call:

- **over** `thresholds.suspected_instruction`: the text is withheld from System 2 [C], and the reason
  `suspected_instruction` is added to the case;
- **the screen fails**: the text is withheld, and `s1_unavailable` is added, so that the case cannot
  close without a person [C]. The investigation goes on. `LimitExceeded` stops it instead.

With `use_jev=False` nothing is screened, and the text is given as it is, marked as untrusted.

**The second violation** stops System 2 at once. The calls after it are not run.

### Time

After each step `elapsed_ms` is added to `active_ms`. The step's result is taken in first; then, if
`active_ms` is **over** the limit and nothing else has stopped the case, it stops with
`time_limit`, also after a passed check. `start` applies the same rule to the time already used.

### Outcome

| `cause` | When | `detail` | Label in §10 |
|---|---|---|---|
| `None` | the check passed | | by candidate, or invalid with the reason `s1_unavailable` (amendment 5.4) |
| `invalid_output` | no output retry left | the last `problem` | abstained |
| `tool_violations` | the second violation | the last violation | abstained |
| `time_limit` | | | abstained |
| `case_cost` | `LimitExceeded("case")` | | abstained |
| `check_failed` | no revision left | | abstained |
| `budget`, `client_budget` | `LimitExceeded("budget")`, `("client_day")` | | invalid |
| `system2_unavailable` | an `ask` step failed otherwise | the error's text | invalid |
| `check_unavailable` | a `check` step failed otherwise | the error's text | invalid |

`input_limit` comes from `check_input`, before there is an outcome.

- `proposal` is the last valid one, or `None`. `check` is the check of **that** proposal, or `None` if
  there was none. It has the status `unavailable` whenever a `check` step failed, whatever the cause.
- `reasons` are the handoff's and those added, in the order of `Reason`.
- `s1` and `proposal` are the two views that a person sees.
- **An outcome decides nothing.** With `cause=None`, T10 still asks `may_close(facts,
  proposal.candidate_id, reasons, check=check)`, and sends everything else to a person.

## Choices made here

1. **Steps over a state**, so that every external call is a step that T10 can save, and nothing about
   the conversation is held in memory only.
2. **Rejected outputs are not sent back.** A cut-off message can hold half a reasoning block or a tool
   call without an answer, and providers refuse both. The retry repeats the turn, so the rule that
   messages return unchanged holds for every turn that was completed.
3. **One output retry a case**, the smaller reading of §3 and §5.
4. **Suspicious text is withheld**, not only flagged. The case then needs a senior approver, who reads
   the text in the console.
5. **A failed screen withholds too**, and counts as "System 1 failed after its retries".
6. **Format characters are removed with control characters**: invisible ones can hide text from the
   person who decides.
7. **The 4,000 characters apply to the free text**, the only part of a result that can be long. T4
   allows exactly 4,000. The cut is stated.
8. **A repeated violation counts again.** Otherwise one bad call could be tried without end.
9. **The wrong one of the two tools is no violation**: §5 names three, and the record is linked.
10. **Limits come before violations**: what is over a limit is not looked at.
11. **Note claims may cite reference text that System 2 was given.** Cases that need tools could not
    pass the check otherwise. The domain type has no other claim for it.
12. **`as_of`** can be cited, because "the window is still open" is a claim about today.
13. **Both names of a money field are accepted**: the models see `amount`, and the claim is in cents.
14. **`use_jev=False`** exists because §10 has an arm with nothing from Jev. T15 sets
    `limits.revisions` if that arm should have no revision.
15. **`final_turns` is always 1**, because the final answer cannot call tools.
16. **The time limit also stops a finished investigation**: a person decides, which is always safe.
