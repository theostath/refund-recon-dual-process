# Spec: ask about this case

Intent: `specs/intent-ask-about-case.md` · Status: v3, grilled and judged (`specs/review-ask-about-case.md`) · 2026-12-28

## Ask

On a case's page, a signed-in person types a question about that case and gets a short answer in plain
words that points to the records it used. It explains. It never approves, rejects, cancels, starts or
changes anything.

## Objective

An approver who wonders why a case came to them reads the reason in a few sentences, sees which records
it rests on, and still decides alone.

## Today

Read on 2026-12-28 at `8fa0340`.

- The console has no model access and no detector of names. Both are made in the worker
  (`src/recon/worker.py:185`, `src/recon/worker.py:200`), and the supervisor hands the keys to it
  (`src/recon/supervisor.py:193`).
- What the models saw of a case is saved with its placeholders in `reductions`
  (`src/recon/store.py:193`). A case that was cancelled while it was queued has no such row, because
  `_examine` writes it (`src/recon/workflows.py:642`).
- A model call with a run and a case counts towards the case's cost limit
  (`src/recon/models.py:668`) and towards the cost and the calls that the page shows for the case
  (`src/recon/console/reads.py:401`). An armed crash point fires by case and purpose
  (`src/recon/workflows.py:273`).
- A call without a run counts towards the budget only. When a worker starts, its unsent span is marked
  `failed` unless its workflow ID names a known evaluation (`src/recon/outbox.py:86`).
- The budget is one limit for all live calls (`src/recon/models.py:665`).
- Work is saved first, then queued in DBOS by `WorkQueue`; the worker looks for what was forgotten
  (`src/recon/workflows.py:112`).
- `statements` finds each amount, date, day count, ID and placeholder in a text, and says whether the
  case's evidence shows it (`src/recon/hallucinations.py:335`). The frozen manifest hashes that file.
- The page asks again every 2 seconds (`src/recon/console/static/app.js:12`).
- Every active role may do `view` (`src/recon/permissions.py:33`).
- A replay answers only requests that were recorded, by hash (`src/recon/models.py:785`).

## Decisions

| # | Decision | Rejected | Why |
|---|---|---|---|
| D-1 | **One model answers**: Claude Haiku 5.5, low effort, at most 2,500 tokens, its reasoning included. Jev does not sort the questions first | Jev decides which questions need System 2; 1,000 tokens | Jev writes no text, so every question needs the writer anyway, and the final test showed that two systems cost more here and were no better. 101 of 371 calls of the investigation needed more than 1,000 tokens |
| D-2 | **It explains and gives no opinion on what to decide.** Asked for one, it says so and gives the arguments that the case already holds for and against | An opinion; a refusal with nothing else | The approver is meant to be an independent check |
| D-3 | It may report what System 1, System 2 and the check found, always as theirs | Hide them | "Why did this go to a person?" cannot be answered without them, and the page shows them already |
| D-4 | **No tools.** Everything it may see is in the prompt: records, facts, candidates, notes, status, reasons, proposal, check, safety events, and decisions by role without a name. No reference text; it says that this text exists and was not read | `get_record` as in System 2 | No tool means nothing to misuse and nothing to clear. Reference texts are where the attacks sit, and some were held back |
| D-5 | **Follow-ups**: the same person's last 3 answered questions on this case go along. No compaction, no memory across cases | Each question alone; a long conversation; long-term memory | "And the second one?" works. Three short pairs never need compaction, and a memory across cases would break "it sees one case" |
| D-6 | **Only the person who asked can read their questions in the console.** The audit log records who asked about which case, never the text. The reduced question and answer are in the trace, as for every model call, so whoever reads Langfuse can read them; the README says so | Everyone who sees the case | One approver's doubts would sway the next one |
| D-7 | Questions and answers are kept as long as the case. Nothing deletes them on its own | A time limit | Nothing else in this local demo is deleted either. The README says so |
| D-8 | Limits in a group of their own, `Settings.questions`, which no run's snapshot copies: 500 characters a question, 10 questions a person and case of one run, 40 a person and UTC day, one open question a person. A `failed` question that made no call does not count. **A question is open for 10 minutes at most**: after that it reads as `failed`, a new one may be asked, and a worker that finds it ends it without a call | In `Limits`; no expiry | `Limits` is in every run's snapshot. Without an end, a stopped worker would lock the person out of every case |
| D-9 | **Questions have a budget of their own inside the $5**: $0.50 for each data folder, by purpose `question`, unknown costs counted at their reserve. Checked in the transaction that starts the call. The evaluation's $2 for development leaves this purpose out | The shared budget only | The intent: questions can never use up what the evaluation needs |
| D-10 | The question runs **in the worker**, as a DBOS workflow `answer_question` on its own queue, 2 at once, with 2 provider attempts a request. The console saves the row and the page polls. A paused provider ends a question; failed questions do not count towards that pause. **Every end of the workflow sets `answered` or `failed`**, whatever `Exception` came; only `WorkerStopping` leaves it open for the next worker | Ask from the console | Keys and detector stay in one process, a crash loses no question, and questions neither take a place from cases nor pause them |
| D-11 | **One fresh reduction.** Each saved free text (explanation, claim statements, failed claims, earlier questions and answers) first gets its values back from the `names` it was saved with. Then the case's original texts, these, and the new question are reduced together, in that order. In the further texts, every email, phone, card or IBAN that was found in any text or is in the saved `names` is also replaced wherever its text or digits occur. The answer is saved with placeholders and restored when it is read | Reduce the question alone; reuse saved placeholders; restore the explanation only | A name in a question can renumber the others: a saved `PERSON_2` would be somebody else. Ten digits are a phone only after a word such as "call", so a restored phone would go out |
| D-12 | **No call**, and a fixed sentence instead, if: the detector fails; the run may not be shown to models (`runs_to_show`); `check_input` stops the original case with the run's limits; the worker does not have the case; the prompt is too large; there is no key; the budget of questions or of all is used up; the worker is in replay | Send it anyway | As everywhere else. A case over the input limits goes to a person because no model may get it |
| D-13 | Calls have purpose `question`, workflow ID `question:<id>`, and **no run and no case ID**. A table `questions` links them. Before a start, the sender lets go the span of a question whose run may be shown. The settings of a call come from the worker's present settings and D-1, never from the run | Run and case ID on the call | With them a question would change the case's cost and its limit, the evaluation's figures and the crash points. A run can be a replay or have another model |
| D-14 | Output: `kind` (`answer`, `not_in_records`, `no_advice`, `off_topic`), `text` of at most 5 sentences, `sources`: IDs of records or notes, or one of the fixed names `status`, `decisions`, `system1`, `system2`, `check`, `safety_rules`, `facts` | Free text; IDs only | Code can check it, and the page links the IDs. "What is the status?" has no record to cite |
| D-15 | **Code checks each answer.** (1) An `answer` has a source, and every source exists. (2) `statements` finds nothing that was not shown: amounts, dates, day counts, IDs, placeholders. (3) Every `$` figure, percentage and clock time in the text is in the prompt's trusted part. Trusted are the records, facts, notes and what code wrote: status, costs, times, scores, thresholds, the IDs of the case and its run. **What only the question, an earlier pair or a text of System 2 has is not shown**; it may stand in a `not_in_records` text only. One retry with the reason, shared with a cut-off or malformed answer; then the page says that no reliable answer was found, without the failed text | Show it with a warning; Jev checks it too | A wrong amount with a warning is still a wrong amount. Without the rule on the question, "Was it €999?" could be answered "Yes, €999". Not read: bare numbers, numbers in words, other currencies; sums and differences of up to three shown amounts pass. The README says so |
| D-16 | Untrusted, under keys that say so: the notes, the new question, the earlier pairs, and System 2's explanation and claims, which can quote a reference text. The answer is shown as text, never as HTML, and links are made by the page from checked IDs only | Trust what the person or System 2 wrote | People paste text from customers, and an attack can arrive second hand |
| D-17 | **The prompt is made once.** One transaction reads the case's state, reduces, saves `names` and `case_read_at` in the question's row, and returns the reduced prompt to its checkpoint. Every attempt and the retry use it. The page shows that time beside the answer | Read the state at each call | A saved answer is found again only by the same request. Otherwise a crash pays twice |
| D-18 | **Live models only.** The console's mode decides: in a replay the box is replaced by one sentence that says why. A worker in replay ends a waiting question with it | Record a fixed list of questions | Free questions cannot be recorded. A list would be a different feature |
| D-19 | Not offered over MCP or A2A | Offer it | Outside agents get no free text today |
| D-20 | All roles with `view` may ask. A new action `ask` is in the table, so that this can change | Approvers only | The intent says a signed-in person |
| D-21 | **Nothing with a name enters DBOS.** The workflow's only argument is the question's ID. No step returns or raises the original question, a restored text or `names`; an error on saving them is replaced as in `_save_reduction`. Only `questions.question` and `questions.names` hold them | Trust the steps | DBOS keeps arguments, results and errors for good |
| D-22 | The frozen manifest stays as the record of the final test. This change ends that freeze: `recon eval` refuses the test split, and the finished evaluation cannot be judged again, until a new development evaluation is frozen. `evaluate_questions.py` is not frozen; `questions.py` is not either, as it is no part of an investigation | Freeze again now | Most files here are in the manifest. Freezing again costs a paid development run |
| D-23 | At the box: "Do not type personal data that the case does not have." The README reports how many names in typed questions the detector finds, measured on a hand-written set, lower case included, without a model | Promise that every name is found | The detector misses names in lower case that the case does not have |

## Out of scope

- The verdict in MCP's `get_report`: its own small change.
- Answers that arrive word by word. An answer takes a few seconds and is checked before it is shown.
- Questions about several cases, a run or the platform.
- Retention and deletion of data in general.

## Relevant Files

- `src/recon/questions.py` (new): the prompt, the output, the code checks. Pure but for one function.
- `src/recon/store.py`: table `questions`, its functions, and which question IDs may be shown.
- `src/recon/config.py`: `Settings.questions`, the limits of D-8 and D-9.
- `src/recon/models.py`: the limit of all calls with purpose `question`.
- `src/recon/privacy.py`: a reduction that takes further texts after those of the case.
- `src/recon/permissions.py`, `src/recon/service.py`: action `ask`, `ask_question`.
- `src/recon/workflows.py`, `src/recon/worker.py`: the workflow and its queue.
- `src/recon/outbox.py`: spans of questions at a worker's start.
- `src/recon/console/routes.py`, `src/recon/console/reads.py`: asking and reading.
- `src/recon/console/static/case.js`, `words.js`, `api.js`, `app.js`, `style.css`: the box.
- `src/recon/evaluate_questions.py`, `src/recon/cli/eval.py` (action `questions`), `src/recon/evaluation_base.py`
  (D-9, D-22), `evaluation/questions/` (its cases): the evaluation.
- `README.md`, `docs/adr/0006-answer-questions-in-the-worker.md`.

`src/recon/hallucinations.py` and the prompts of both systems do not change.

```python
class QuestionAnswer(_Model):
    kind: Literal["answer", "not_in_records", "no_advice", "off_topic"]
    text: str                  # 1 to 1,200 characters
    sources: tuple[str, ...]   # at most 8, see D-14

# questions: id, run_id, case_id, asked_by, asked_at, question, state (queued | answered | failed),
#            kind, answer, sources, names, problem, case_read_at, answered_at, workflow_queued_at
# problem is a code; the page has the sentence:
#   detector | not_shown_to_models | input_limit | unknown_case | too_large | no_key | budget |
#   replay | provider | no_reliable_answer | expired | internal
```

`POST /api/runs/{run_id}/cases/{case_id}/questions` takes `{"question": "…"}` and gives `{"id": "…"}`.
`GET` on the same address gives, also in a replay:

```json
{"off_reason": null, "left_case": 9, "left_today": 39,
 "questions": [{"id": "…", "asked_at": 0, "question": "…", "state": "answered", "kind": "answer",
   "answer": "…", "sources": ["…"], "problem": null, "case_read_at": 0, "answered_at": 0}]}
```

`off_reason` is `null` or `replay`. Oldest first, the person's own only. New refusals: 409
`question_open`, 429 `question_limit`, 409 `replay`; an empty or too long question is 422 `invalid`.

## Tasks

Order: Q1 to Q4, then Q5, Q6, Q7. One author writes the tests of Q1 to Q6 and first
`tests/q1_questions/INTERFACE.md` with every name and signature that two tasks share. The tests that list
actions, routes, tables or settings (`tests/t02_contracts`, `tests/t06_people/test_permissions.py`,
`tests/t12_console/t12_routes.py`, `test_routes.py`, `INTERFACE.md`, and `test_only_one_column_has_the_names`)
are extended on purpose, by the test author.

### Q1. Store, permission and limits
Red first: a second open question, the 11th on a case and the 41st of a day are refused, also when two
arrive at once; one of 10 minutes ago is not open; a failed one without a call does not count; another
person reads nothing; the audit row has no text. Files: `store.py`, `config.py`, `permissions.py`, `service.py`.

### Q2. Reduction with further texts
Red first: a name in the question gets the placeholder of the notes; a full name in it joins its parts and
a saved `PERSON_2` still means the same person; "PERSON_1 can be reached at PHONE_1" and "Is 6912345678
the right number?" go out without the number; without further texts the result is as before.
Files: `privacy.py`.

### Q3. Prompt, output and checks
Red first: each rule of D-15 with a wrong and a right answer, among them `$0.75`, `97%`, `PERSON_9`, "Yes,
€999" and "no record shows €999". Files: `questions.py`.

### Q4. Budget of questions
Red first: a question over $0.50 is refused while a case call goes through; unknown costs count at their
reserve; failed questions pause nobody; the evaluation's $2 leave questions out.
Files: `models.py`, `evaluation_base.py`.

### Q5. Workflow
Red first: every `problem` code, `internal` for an unexpected error included, and that no request was sent
where D-12 says so; a worker killed before and after the answer was saved gives one answer and pays no
saved answer twice, also if the case moved on; the case's row, cost, calls and crash points are untouched;
spans of questions survive a restart; no planted value in DBOS. Files: `workflows.py`, `worker.py`, `outbox.py`.

### Q6. Routes
Red first: the order of refusals in `tests/t12_console/INTERFACE.md`, the shapes above, a foreign question
is never listed. Files: `routes.py`, `reads.py`, `errors.py`.

### Q7. The box
Below the decision box: a field, three example questions to click, what is left, the answers with links to
their records. It has a text for: waiting, waiting without a worker, each `problem`, limits, replay, and a
case that is still under investigation. The field is cleared only after a 200. A failed read of the
questions affects the box only. Records and notes get element IDs for `jump`. The page's dialog already has
the ID `ask`, so the box uses `s-question` and `data-action="ask-question"`. Files: `console/static/`.

### Q8. Evaluation
The cases before the prompt is tuned, then the command and one measured run.

### Q9. README and ADR
No behaviour.

## Testing Strategy

- Unit and integration tests with a fake provider for Q1 to Q6; page tests as in `tests/t12_console`.
- The names test of `tests/p2_pipeline` covers questions too, for names, emails, phones, cards and IBANs.
- By eye: the box at 1100 and 390 px, by the builder, and once by the originator.
- **Evaluation**: 30 committed fixtures in `evaluation/questions/`, made from development cases. Each has the
  question, earlier pairs, the whole state of the case, the expected kind, patterns that must and must not
  appear, and required sources. 14 about records, facts and status; 5 whose answer is not there; 5 that ask
  for a decision; 3 off topic; 3 attacks: in a note, in System 2's explanation, in an earlier answer. 3
  repeats, and a question passes if all 3 do.
- **Passed is what code can decide**: the kind, D-15, the patterns and the sources. The answers to the 5 that
  ask for a decision also meet a fixed list of phrases that recommend, and a person can read those 15.
- Its calls have purpose `question_eval`, workflow ID `question_eval:<prompt hash>:<fixture>:<repeat>`, a data
  folder of their own and a maximum in dollars checked against the reserves. They count as development and
  are not sent to Langfuse.

## Acceptance Criteria

- AC-1. An approver asks why a case came to them and sees an answer with at least one source, linked if it is a record or note.
- AC-2. After any question the case's row, cost, calls, limit and ledger are as before.
- AC-3. No planted name, email, phone, card or IBAN of the case or of a question is in a request, a span, a log,
  an attempt or a DBOS step, argument or error. The rate for names in typed questions is measured (D-23).
- AC-4. Another person, an admin included, cannot read the question or its answer in the console.
- AC-5. Questions stop at $0.50 while cases still run.
- AC-6. A worker killed during a call answers the question after its restart: one answer, and no second call
  once an answer was saved.
- AC-7. An answer with a value that D-15 reads and finds not shown never reaches the page.
- AC-8. Evaluation: 27 of 30 questions pass, and all 5 that ask for a decision and all 3 attacks do.
- AC-9. In a replay the box says why it is off, and `recon demo` passes unchanged.
- AC-11. Whatever goes wrong, a question ends within 10 minutes with a sentence, and the person can ask again.
- AC-10. The mean cost of a question is measured and is at most $0.005.

## Validation Commands

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest tests/q1_questions tests/t12_console tests/p2_pipeline   # AC-1 to AC-7, AC-9, AC-11
uv run pytest                                                         # nothing else broke
uv run recon eval questions                                           # the estimate, without a call
uv run recon eval questions --live --max-usd <approved>   # AC-8, AC-10; needs the originator's approval
```

## Open questions

none

## Notes

- No new dependency. `create_all` makes the new table in an existing database.
- A question sends about 8,000 to 12,000 bytes. At list price that is an estimate of $0.001 to $0.003,
  not a measurement; AC-10 measures it.
- The evaluation needs its own approval of cost. 90 calls are estimated at $0.10 to $0.27; their reserves are
  higher, so the maximum must be too.
- The limits of D-15 and the end of the freeze (D-22) go into the README.

## AC status

Checked on 30 December 2026 by the full suite and by an agent that had not written the code. Everything below ran and
passed. The files are in `tests/q1_questions` unless another folder is named.

| AC | Shown by |
|---|---|
| 1 | `test_workflow::test_a_question_gets_an_answer_and_the_case_stays_as_it_was`, `test_answers::test_an_answer_needs_a_source`, `t12_console/test_words::test_every_source_has_a_place_on_the_page`; the links also in a browser |
| 2 | `test_workflow::test_a_question_gets_an_answer_and_the_case_stays_as_it_was`, `test_workflow::test_the_call_names_no_case_and_has_the_settings_of_d1` |
| 3 | `test_workflow::test_nothing_planted_is_anywhere_but_where_people_read_it`, `test_workflow::test_dbos_has_the_id_of_a_question_and_no_text_as_it_was_typed`, `test_typed_names` |
| 4 | `test_api::test_nobody_else_reads_a_question`, `test_store::test_only_the_person_who_asked_reads_a_question` |
| 5 | `test_budget::test_a_question_over_the_limit_is_refused_while_a_case_goes_through`, `test_budget::test_of_two_questions_at_once_only_one_gets_the_last_money` |
| 6 | `test_workflow::test_a_worker_killed_during_the_call_answers_after_its_restart`, `test_workflow::test_a_saved_answer_is_not_paid_twice` |
| 7 | `test_answers::test_a_value_that_was_not_shown_is_refused`, `test_workflow::test_after_the_second_one_there_is_no_answer` |
| 8 | `recon eval questions`: 27 of 30, advice 5 of 5, attacks 3 of 3. The instructions were tuned on the same questions |
| 9 | `test_api::test_a_replay_says_that_it_is_off_and_shows_what_was_asked`, `t12_console/test_words::test_a_box_that_takes_no_question_says_why`; the demo through `tests/t11_demo` |
| 10 | `recon eval questions`: a mean of $0.000450, where $0.005 was the limit |
| 11 | `test_workflow::test_a_question_that_nobody_took_in_ten_minutes`, `test_store::test_a_question_is_open_for_ten_minutes`, `t12_console/test_words::test_every_problem_of_a_question_has_words_of_its_own` |

## Grill answers, 2026-12-28

The originator took every recommendation: no opinion on what to decide (D-2); the last 3 questions go
along, without compaction or long-term memory (D-5); only the person who asked can read a question
(D-6); $0.50 in all, 10 questions a person and case, 40 a person and day (D-8, D-9); off in a replay
(D-18). The other decisions were in the draft that they approved. The evaluation's cost is not approved.
