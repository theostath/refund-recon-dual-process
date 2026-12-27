# Spec: personal data, latency and hallucinations

Intent: `specs/intent-privacy-latency-hallucination.md` · Status: v2, grilled · 2026-12-27
Extends `specs/contract-refund-reconciliation.md` (sections 3, 5, 8, 10) and T15.

## Ask

"I also want to add PII reduction before a prompt gets into the LLM model. Evaluate the p95 and p99
latency of the models. Check for hallucinations on the agents."

## Objective

No prompt that leaves this computer has a person's name, email address, phone, card or account number
that the detector can find, and the share it misses is known. The evaluation says how slow each model
is at its worst, and how often the agents state what the evidence does not support.

## Today

Read on 2026-12-27.

- A case enters the pipeline once, in `src/recon/workflows.py:586` (`_examine`), which cleans the notes
  with `check_input` and gives `examined.case` to System 1 (`:555`) and System 2 (`:618`).
- `start` refuses a case that `check_input` would still change (`src/recon/system2.py:311`).
- System 1 gets the notes as written (`src/recon/system1.py`, `assess`), and so do System 2 and the
  check (`src/recon/check.py`, `evidence`). Reference texts reach System 2 through `run_tool`
  (`src/recon/system2.py:369`), after the screen by Jev (`:372`).
- The notes-only baseline of the evaluation asks Jev outside that path
  (`src/recon/evaluation_live.py:334`, `_ask_baseline`).
- Prompts and answers go to the local telemetry and to Langfuse (`src/recon/telemetry.py:630`).
- Each attempt saves `started_at` and `finished_at` in milliseconds (`src/recon/models.py:662`, `:677`).
  No figure is made from them.
- Code refuses wrong IDs, amounts and dates in claims, and Jev checks note claims
  (`src/recon/check.py`, `code_failures` and `check_proposal`). `explanation` is checked by nothing.
- The 122 distinct texts of the development cases have 173 words that are part of a name. None has an
  email address, phone, card or account number.
- **Measured on those texts**, labelled by hand, per name word:

| Detector (all on this computer) | Found | Texts with a missed name | Other words replaced |
|---|---|---|---|
| spaCy small, `PERSON` | 64.7% | 37 | 11 of 2,512 |
| spaCy small, `PERSON` and proper nouns | 97.1% | 5 | 39 |
| spaCy large, `PERSON` | 89.6% | 12 | 13 |
| **spaCy large, `PERSON` and proper nouns** | **100%** | **0** | **35** |

  About 15 ms a text. This is the set that the rule was chosen on, so expect less on new texts.

## Decisions

| # | Decision | Rejected | Why |
|---|---|---|---|
| D-1 | Reduce once, for the whole case (notes and reference texts), in a step of its own before `_examine` hands the case on | In each prompt builder, or in `ModelAccess` | One place cannot be forgotten by a new prompt. Numbers stay the same across all calls of a case |
| D-2 | Names: spaCy `en_core_web_lg`, `PERSON` entities and capitalised proper nouns, less a list of words that are no names (roles, weekdays, months, airline words) | Presidio, GLiNER, an outside model | 100% on development. Presidio wraps the same spaCy model. GLiNER brings PyTorch. An outside model would get the names |
| D-3 | Emails, phones, cards (Luhn) and IBANs (checksum) by pattern, before names | Leave them, as today's data has none | Real notes have them |
| D-4 | Placeholders `PERSON_1`, `EMAIL_1`, `PHONE_1`, `CARD_1`, `IBAN_1`, numbered by first appearance in the case: notes in order, then records in the order they are shown | One `[NAME]` for all; made-up names | "The second refund is the companion's" needs two people to stay two. A made-up name could be read as fact |
| D-5 | A first or last name alone gets the number of the full name in the same case, if exactly one full name has it; otherwise its own. A name found once is replaced everywhere in the case, in any case of letters | Match only what the detector marks | "Anton" and "Anton Sellerby" are one person. Customers write "anton" |
| D-6 | Text that already looks like a placeholder is changed to `[placeholder]` first | Leave it | A note could pose as another person of the case |
| D-7 | IDs, amounts, dates and gendered words stay | Remove them | A case cannot be solved without them. IDs are random and name nobody. The README says that the result is reduced, not anonymous |
| D-8 | Any failure of the detector ends as a `workflow_error`, with a person and without a model call. The worker loads the model at start and refuses to start without it | Send the text as it is | The constraint of the intent |
| D-9 | The worker saves what each placeholder stands for in a new table `pseudonyms`. The console shows approvers the original notes, and puts the names back into explanations. No span, log, outside answer or DBOS step has the mapping | Compute it again in the console | The console would need the 400 MB model. A new table needs no migration |
| D-10 | Both systems' prompts say what a placeholder is, and that it is no evidence | Say nothing | Models could take `PERSON_1` for a data error |
| D-11 | A switch `REDUCE_PERSONAL_DATA`, on by default, saved in the run's settings. Off is refused in live mode, except for the development comparison of D-12 | No switch | The effect on right answers can only be measured with both |
| D-12 | One comparison on development: 30 exceptions, arm `both`, one repeat, with and without the reduction. The reduction stays on whatever it shows, and a loss is reported | Skip it; all cases three times; switch it off after a loss | Shows a large loss for about $0.15. A small one stays unseen, and the report says so. Privacy goes first (G-2) |
| D-13 | Latency of a **call**: `finished_at - started_at` of one finished live attempt, by model and purpose. Failed attempts are counted beside it, with their own slowest | Mix failures in | A timeout of 60 s says something else than a slow answer |
| D-14 | Latency of a **case**: the sum of its calls, retries included, from first to last answer without waits in line or for a person | Wall time | Waits depend on the load that the evaluation makes itself |
| D-15 | Percentiles by nearest rank, no interpolation. p95 needs 20 calls and p99 needs 100, else `null` and "too few". The number of calls is always shown, with p50 and the slowest | Always print a number | A p99 of 30 calls is the slowest one under another name |
| D-16 | Calls: Jev and Haiku from the evaluation; Mistral to 100 calls; GPT and Sonnet about 30 each on development cases, so p95 only (option A, chosen by the originator) | 100 for each | $2.50 would leave too little for the evaluation |
| D-17 | A **hallucination** is a statement that the evidence shown to the agent does not support. It is not the same as a wrong choice, and a right choice can have one | Count wrong answers | They have different causes, and the labels already count wrong answers |
| D-18 | Counted by code, for each System 2 output: claims refused by code; candidates not listed; tool calls for IDs outside the case; and amounts, dates, IDs and placeholders in the explanation that were not shown. An amount passes if it is shown, or is the sum or difference of two that are | Ask a model for these | Code can decide them, and free |
| D-19 | Judged by Jev, in the evaluation only: each sentence of the explanation, "does the evidence say this, or does it follow from it?", in one request with purpose `judge` | A second big model | About $0.0002 a case. Jev never wrote the text it judges |
| D-20 | Jev's judgement counts only after a person has labelled 40 development sentences without seeing it. Its number is published with the agreement; below 90% it is reported as unreliable, and only D-18 stands | Trust it | A judge that nobody audited is a number generator |
| D-21 | Hallucinations are counted, and stop nothing new | Fail the check on them | Its false alarms are unknown. A later change can add it, with these numbers |
| D-22 | System 1 writes no text, so it cannot invent any. The report shows its confident mistakes instead (already in T15: `uncaught_mistakes`) | A made-up rate | Honest for a model that only picks from a list |

## Out of scope

Languages other than English. Images and attachments. Removing names from the databases on this
computer. Blocking on hallucinations (D-21). Latency targets: there is no baseline to set one from.
The "ask about this case" box, which must use the same reduction when it is built.

## Relevant Files

- `src/recon/privacy.py` (new): patterns, detector, `reduce_case`.
- `src/recon/workflows.py`, `worker.py`, `store.py`, `config.py`: the step, loading, table, switch.
- `src/recon/system1.py`, `system2.py`, `check.py`: one sentence each about placeholders.
- `src/recon/console/reads.py`: names back into explanations.
- `src/recon/evaluation_live.py`: the baseline and the judge. `src/recon/evaluate.py`,
  `evaluation_base.py`: report. `src/recon/evaluation_quality.py` (new): latency, hallucinations.
- `tests/recordings/`: made again. `pyproject.toml`, `uv.lock`: spaCy and its model.

## Tasks

### P1 Reduction (after T15 is committed)

Behaviour: D-2 to D-8, pure. `reduce_case(case, detector) -> Reduced(case, names)`. Red first: tests on
a list of texts written for the tests, with names, emails, phones, cards, IBANs, near misses (amounts,
dates, record IDs, order numbers) and hostile placeholders. Files: `privacy.py`, `pyproject.toml`,
`uv.lock`, `tests/p1_privacy/`.

### P2 In the pipeline (after P1)

Behaviour: D-1, D-8 to D-11. Red first: with a fake provider that keeps every request, no request of any
arm, screen, check or baseline has a planted name; a failing detector sends nothing; the console shows
the names and no span has them. Then the demo's cases are recorded again, live.
Files: the pipeline and console files above, `tests/p2_pipeline/`, `tests/recordings/`.

### P3 Latency (after T15)

Behaviour: D-13 to D-15. Red first: small sets of rows with percentiles worked out by hand, at 19, 20,
99 and 100 calls. Files: `evaluation_quality.py`, the report, `tests/p3_quality/`.

### P4 Hallucinations (after P3)

Behaviour: D-17 to D-22. Red first: explanations with one invented amount, date, ID or placeholder each,
and right ones with sums and differences. `recon eval label` shows sentences one by one and saves a
person's answers outside git. Files: as P3, `cli/eval.py`.

### P5 Paid runs (no new code)

In order: recordings; D-12; development runs, tuning and labelling; freeze; test split; latency calls of
D-16. An estimate comes first, and the originator approves it.

## Testing Strategy

Unit tests for P1, P3 and P4. P2 with a real worker and fake providers. The detector runs for real in
tests: a fake would hide what it misses. Evaluation: recall of names on development, and once on the test
texts by code that prints the share only. A person labels the 40 sentences.

## Acceptance Criteria

- **AC-P1** On the development texts the detector finds at least 98% of name words, and replaces at most
  2% of the others. The figure for the test texts is reported, whatever it is.
- **AC-P2** All planted emails, phones, cards and IBANs in the tests are replaced, and no amount, date or
  ID of any served case is.
- **AC-P3** No request, span, log, outside answer or DBOS step has a planted name, in any arm.
- **AC-P4** With a detector that raises, no attempt is written and a person gets the case.
- **AC-P5** Two people of a case never share a placeholder, and one person has one where D-5 applies.
- **AC-P6** An approver sees the original notes, and names in the explanation.
- **AC-P7** `MODEL_MODE=replay uv run recon demo --check` passes with the new recordings.
- **AC-P8** The report has p50, p95, p99, the slowest and the number of calls by model and purpose, and
  for cases, and says "too few" under the limits of D-15.
- **AC-P9** The report has hallucinations by kind for each arm with System 2, for first and final
  outputs, how many the check caught, and Jev's agreement with a person.
- **AC-P10** The report compares right answers with and without the reduction, with its sample size.
- **AC-P11** All live calls of the project together stay under $5.

## Validation Commands

```bash
uv run --no-sync pytest tests/p1_privacy tests/p2_pipeline tests/p3_quality   # P1 to P6, P8, P9
MODEL_MODE=replay uv run recon demo --check                                    # P7
uv run recon eval report --split test                                          # P8 to P10
uv run recon cost --openrouter                                                 # P11
```

## Open questions

None. The grill settled them, below.

## Notes

New dependencies: `spacy`, and `en_core_web_lg` 3.8.0 as a pinned URL with its hash in `uv.lock`. CI
downloads it once and caches it. The prompts change, so every recording and every development result
before P2 is void. Table `pseudonyms` is new; existing databases get it from `init_db`.

## Grill, 2026-12-27

The originator took every recommendation.

| # | Question | Answer | In |
|---|---|---|---|
| G-1 | Is a language model of about 400 MB acceptable? | Yes. The small one missed a name in 5 of 122 texts | D-2 |
| G-2 | Is the reduction kept if it costs right answers? | Yes, always, and the loss is reported | D-12 |
| G-3 | Who labels the 40 sentences? | The originator. Without the labels, only what code proves is reported | D-20 |
| G-4 | Does a hallucination stop a proposal? | No, it is only counted for now | D-21 |
| G-5 | Do people see real names in explanations? | Yes, when signed in. Other programs and Langfuse never do | D-9 |

## AC status

Not started.
