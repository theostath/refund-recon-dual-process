# Interface of the questions about a case (Q1 to Q6)

The contract is `specs/spec-ask-about-case.md`; D-n and AC-n are its numbers. This file fixes what two parts or
the tests share. **[C]** marks a choice made here, where the spec leaves something open. Everything that is not
here is free. No signature that exists today changes, except by an argument with a default.

## `recon.config`

`Settings.questions: QuestionSettings`, a frozen part like the others, in no `RunSnapshot`. The variables are
`QUESTIONS__MAX_CHARS` and so on.

| Field | Default |
|---|---|
| `max_chars` | 500 |
| `per_case` | 10 |
| `per_day` | 40 |
| `open_minutes` | 10 |
| `budget_nusd` | 500_000_000 |

The model, effort and 2,500 tokens of D-1 are constants of `questions.py`, not settings **[C]**: D-1 decides them,
and `SYSTEM2__MODEL` must not change them.

## `recon.store`

Table `questions`. **Bold** is NOT NULL without a default; `asked_by` is no foreign key, as with every actor.

| Column | Type | |
|---|---|---|
| **`id`** | text, key | 32 hex digits **[C]**, as other IDs |
| **`run_id`**, **`case_id`**, **`asked_by`** | text | `asked_by` is `user:<id>` |
| **`asked_at`** | integer | milliseconds since 1970 UTC, like every time here |
| **`question`** | text | as typed, without blanks at its ends **[C]** |
| **`state`** | text | `queued`, `answered`, `failed` |
| `kind`, `answer` | text | the answer has placeholders |
| `sources`, `names` | JSON | a list; a map from placeholder to value |
| `problem` | text | a code, only for `failed` |
| `case_read_at`, `answered_at`, `workflow_queued_at` | integer | `answered_at` is the end of a failed one too **[C]** |

```python
QuestionProblem = Literal["detector", "not_shown_to_models", "input_limit", "unknown_case", "too_large", "no_key",
                          "budget", "replay", "provider", "no_reliable_answer", "expired", "internal"]

class QuestionOpen(StoreError)                 # this person has an open question
class QuestionLimit(StoreError): limit: Literal["case", "day"]
# Both survive pickling, as all errors here do.

@dataclass(frozen=True)
class Question:                                # what the person who asked may read
    id: str; asked_at: int; question: str; state: str; kind: str | None; answer: str | None
    sources: tuple[str, ...]; problem: str | None; case_read_at: int | None; answered_at: int | None

@dataclass(frozen=True)
class QuestionsLeft: case: int; day: int

save_question(session, *, run_id, case_id, asked_by, question, limits: QuestionSettings) -> str
read_questions(session, *, run_id, case_id, asked_by, limits) -> tuple[Question, ...]
questions_left(session, *, run_id, case_id, asked_by, limits) -> QuestionsLeft
save_answer(session, *, question_id, kind, answer, sources, limits) -> bool
save_failure(session, *, question_id, problem) -> bool
questions_without_workflow(session) -> tuple[str, ...]
mark_question_queued(session, *, question_id) -> None
questions_to_show(session) -> set[str]
```

- **The time** comes from `time.time_ns()` through the module's `time`, as `_now` does today, so a test can set it.
- **Open** is `queued` and asked less than `open_minutes` ago. At exactly that age it is closed **[C]**.
- **`save_question`** refuses in this order **[C]**: `NotFound` for a case that this run does not have; `QuestionOpen`;
  `QuestionLimit("case")`; `QuestionLimit("day")`. It writes the audit entry `question.ask` with the person, the target
  `case:{run_id}:{case_id}` and **no detail**. The state of the case does not matter **[C]**: a case under investigation, a
  closed one and a cancelled one can be asked about.
- **What counts**: every question but a failed or expired one that has no row in `attempts` with the workflow ID
  `question:<id>`. A day is a UTC day by `asked_at`. What is left is never below 0.
- **`read_questions`** gives only the questions of `asked_by`, oldest first, with the answer restored from the row's `names`. One
  that is `queued` but no longer open reads as `failed` with the problem `expired`; reading writes nothing. `answered_at` of it is null.
- **`save_answer`** and **`save_failure`** end a `queued` question and return `True`. On one that has ended they change nothing and
  return `False`. `save_answer` on one that is no longer open saves `failed` and `expired` and returns `False` **[C]**: the page has
  said that it failed, and the person may have asked again.
- **`questions_without_workflow`** gives the `queued` ones with no `workflow_queued_at`, oldest first, expired ones included: the worker ends them.
- **`questions_to_show`** gives the questions whose run is in `runs_to_show`.

## `recon.permissions`

`Action` has `ask`, after `view`. Every role may; the command line may not.

## `recon.privacy`

```python
@dataclass(frozen=True)
class ReducedTexts: case: RefundCase; further: tuple[str, ...]; names: Mapping[str, str]

reduce_texts(case, further: Sequence[str], detector, *, saved: Sequence[Mapping[str, str]] = ()) -> ReducedTexts
```

- `case` and `further` are **original** texts: the caller has restored them with `restore`. Further texts come after the case's
  texts, in the order given, and take part in the numbering and in what is one person.
- `saved` are the maps of names of earlier reductions. Only the values under `EMAIL_`, `PHONE_`, `CARD_` and `IBAN_` are used.
- In the further texts, every such value that was found in any text or is in `saved` is replaced wherever its text or its digits
  occur, also without a cue word and with other blanks. A value that a saved map has and no text has found gets the next free
  number of its kind **[C]**.
- A number that is only part of a longer number is not such a value **[C]**.
- `reduce_texts(case, (), detector)` has the case and the names of `reduce_case(case, detector)`, which stays as it is.
- It raises `DetectorFailed` as `reduce_case` does.

## `recon.questions`

```python
Kind = Literal["answer", "not_in_records", "no_advice", "off_topic"]
SOURCES: tuple[str, ...] = ("status", "decisions", "system1", "system2", "check", "safety_rules", "facts")

class QuestionAnswer(BaseModel):   # extra fields forbidden
    kind: Kind; text: str (1 to 1,200 characters); sources: list[str] (at most 8)

class QuestionPrompt(...):         # frozen; built with keyword arguments
    case: RefundCase               # reduced
    trusted: dict[str, Any]        # JSON: records, facts and what code wrote
    untrusted: dict[str, Any]      # JSON: every key starts with "untrusted_"

messages(prompt: QuestionPrompt) -> list[dict[str, Any]]
answer_problem(answer: QuestionAnswer, prompt: QuestionPrompt) -> str | None
```

**`messages`** gives two messages: `system` with the rules, and `user` whose content is one JSON object with the keys of `trusted`
and `untrusted` side by side **[C]**, as in System 2. The keys:

| Trusted | |
|---|---|
| `case_id`, `run_id`, `as_of` | |
| `records`, `facts`, `candidates` | as `check.evidence` gives them, without reference texts |
| `status` | state, reasons, cause of the review, costs, times, limits |
| `system1`, `system2`, `check` | what code can vouch for: choice, scores, thresholds, model, cost |
| `safety_rules` | a list of the guardrail events, which can be empty |
| `decisions` | a list; each has the `role` of the person, never a name or a user ID |

| Untrusted | |
|---|---|
| `untrusted_notes` | `[{"id", "text"}]` |
| `untrusted_system2_text` | `{"explanation": str or null, "claims": [str], "failed_claims": [str]}` |
| `untrusted_earlier_questions` | `[{"question", "answer"}]`, oldest first, at most 3 |
| `untrusted_question` | the new question, a text |

- Money in `status`, `system1`, `system2` and `check` is a text with `$` or `€` **[C]**, a time is an ISO text in UTC, and a score is a
  number from 0 to 1. So D-15 (3) can compare.
- That reference texts exist and were not read stands in the system message.
- The retry sends the same two messages, then the rejected answer as `assistant` if there is one, then a `user` message with the reason **[C]**.

**`answer_problem`** gives `None` for a good answer, or a short reason for the retry. It reads the text, not the kind's wording.

1. An `answer` has at least one source. Every source, of any kind of answer, is a record or note ID of the case or one of `SOURCES`.
   These names always exist **[C]**, also if nobody has decided yet.
2. Everything that `hallucinations.statements(text, case, {})` finds is shown.
3. Every `$` figure, percentage and clock time stands in the trusted part or in a note.
4. More than 5 sentences are refused, counted with `hallucinations.split_sentences` **[C]**.

A finding of 2 also counts as shown if its text stands in a value of `trusted` **[C]**: `statements` does not know the ID of the
case and of the run, the dates of the status and the limits, and D-15 trusts them. Its text must stand there alone, not as a part of
a longer number or ID.

For 3 **[C]**: `$0.7500` is `$0.75`. A percentage is shown if the trusted part has that percentage or a number from 0 to 1 that gives it,
rounded to the decimals that the answer has: `0.9712` shows `97%` and `97.1%`. `14:05` is shown by an ISO time with that hour and minute.

In a `not_in_records` text, a value of 2 or 3 may also stand in the question, an earlier pair or System 2's text. A value that stands
nowhere is refused there too.

## `recon.domain`

`question_workflow_id(question_id: str) -> str` gives `question:<question_id>`.

## `recon.models`

- `ModelAccess(..., questions_nusd: int = 500_000_000)`; `LimitName` gets `questions`.
- A live call with the purpose `question` is refused with `LimitExceeded("questions")` if its reserve and the cost of all live
  attempts with that purpose are over `questions_nusd`; an unknown cost is its reserve. It is checked in the transaction that starts the
  attempt. The whole budget holds too and is checked first **[C]**. No other purpose is affected.
- Failures of the purpose `question` do not count towards the pause. A provider that is paused refuses a question.

## `recon.evaluation_base`

`spent_everywhere(data_dir)` keeps its shape. Its second figure is what the maximum of development leaves out: the test split **and the
purpose `question`** **[C]**. So `allowance_nusd` and its callers stay as they are. The first figure has everything.

`questions.py` and `evaluate_questions.py` are not frozen, so `build_manifest` leaves them out (D-22).

## `recon.service`

`Service.ask_question(*, actor, run_id, case_id, question: str) -> str` gives the ID.

Refusals: `ValueError` for an empty or too long question, counted without the blanks at its ends; `PermissionDenied`; `QuestionsOff` with
`.reason == "replay"` if the settings of the service are for a replay; then those of `store.save_question`. Queued after the commit.

## `recon.outbox`

`withhold(engine, *, runs, evaluations, questions: Collection[str] = ())`: a span of a model call with the workflow ID `question:<id>` goes only if
the ID is in `questions`. `stop_old_work` passes `questions_to_show`.

## `recon.workflows` and `recon.worker`

```python
QUESTION_QUEUE = "questions"          # 2 at once
QUESTION_WORKFLOW = "answer_question" # its only argument is the question's ID; its workflow ID is question:<id>
WorkQueue.submit(*, starts=(), decisions=(), questions: Iterable[str] = ())
WorkQueue.submit_forgotten()          # questions too
```

- **Order [C]**: ended already, then nothing; `expired`; `replay`; `not_shown_to_models`; `unknown_case`; `input_limit`; `no_key`; then the prompt, which
  can end as `detector`; `too_large`; `budget`; `provider`. All but the last send no request.
- **The call**: purpose `question`, turn 0, revision 0, `output_try` 0 or 1, no run, no case, no client. 2 provider attempts for each request.
- `LimitExceeded` of the questions and of the whole budget are both `budget`. `ProviderError` after its attempts, and `ProviderPaused`
  at once, are `provider`.
- A cut-off, a malformed and a refused answer share the one retry. Then `no_reliable_answer`; the row does not get the failed text.
- Any other `Exception` is `internal`. It gets into no answer, and what DBOS keeps of it quotes no text.
- The span of a question has no run and no case.

## The API

`POST` and `GET /api/runs/{run_id}/cases/{case_id}/questions`, described in `tests/t12_console/INTERFACE.md`.
