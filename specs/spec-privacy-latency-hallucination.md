# Spec: personal data, latency and hallucinations

Intent: `specs/intent-privacy-latency-hallucination.md` · Status: v3, judged by two of three · 2026-12-27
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
- **Measured with the whole reduction of D-1 to D-6**, on the development cases with repeats: 357 of 357
  name words replaced, and 4 of 4,758 others, all single initials. With names spread through the case
  without care, as draft v2 had it, 89 others were replaced, "form R" and "Receipt" among them. Known
  misses: a lower-case name that the case has nowhere else ("told priya"), and Chinese script.
- `finished_at` is read after the wait for the database lock (`src/recon/models.py:669-677`). In a trial,
  an answer of 200 ms was saved as 2,254 ms while another writer held the lock.
- Saved steps of unfinished workflows, and unsent spans, hold the names as written. A new release takes
  over unfinished work (`src/recon/workflows.py:59`).

## Decisions

| # | Decision | Rejected | Why |
|---|---|---|---|
| D-1 | One reduction for the whole case, inside `_examine`, in this order: `check_input` on the original, so that placeholders never push a case over a limit; `clean_text` and NFKC on notes **and reference texts**; then the replacement. Nothing changes a text afterwards, and only the reduced case leaves `_examine`, as its saved step does. `start` no longer compares with `check_input` | In each prompt builder or in `ModelAccess`; a step of its own | One place cannot be forgotten by a new prompt. Cleaning later would join a split name again |
| D-2 | Names: spaCy `en_core_web_lg`, words of `PERSON` entities and capitalised proper nouns. Never a name: a word of a fixed list (roles, relations, weekdays, months, numbers, words of this trade such as refund, form, receipt, bank), a possessive `'s`, or a single letter, unless it is an initial beside a name | Presidio, GLiNER, an outside model | The best measured. Presidio wraps the same spaCy model, GLiNER brings PyTorch, an outside model would get the names |
| D-3 | IBANs (checksum), cards (Luhn, a card's first digits), emails and phones by pattern. All matches are found on the one cleaned text, the longest wins where they overlap, and everything is replaced in one pass | Leave them; one pass for each kind | Real notes have them. Later passes would find names in `EMAIL_1`, and a phone inside a card |
| D-4 | Placeholders `PERSON_1`, `EMAIL_1`, `PHONE_1`, `CARD_1`, `IBAN_1`, numbered by first appearance in the case: notes in order, then records in the order they are shown | One `[NAME]` for all; made-up names | "The second refund is the companion's" needs two people to stay two. A made-up name could be read as fact |
| D-5 | Neighbouring name words are one name, not across the end of a sentence. A first name, a last name or an initial with a last name gets the number of the full name in the case if exactly one fits, else its own. Words of a full name are also replaced where the detector missed them, as whole words; in lower case only if the tagger does not see a verb, pronoun or other function word there | Match only what the detector marks; replace in any case of letters | "J. Petrakis" is Jonas Petrakis. "He will mark the form" is not Will Mark, and "the second refund" must survive a caller named Second Refund |
| D-6 | Text that looks like a placeholder, in any case, width or spacing, becomes `[placeholder]`, unless it is the start of a card or phone number | Leave it | A note could pose as another person of the case |
| D-7 | IDs, amounts, dates and gendered words stay | Remove them | A case cannot be solved without them. IDs are random and name nobody. The README says that the result is reduced, not anonymous |
| D-8 | Any failure of the detector becomes one error with a fixed text and no cause, then a `workflow_error` with a person and no model call. The worker loads the model at start and refuses to start without it, and so does the evaluation before it asks anything | Send the text as it is; keep the error's text | The constraint of the intent. An error's text can hold the note |
| D-9 | A new table `pseudonyms` keeps what each placeholder stands for, written in the transaction of `_examine`. The console puts names back into every text of a proposal and its check (explanation, `statement`, failed claims), by whole token, for people who are signed in. No span, log, outside answer or DBOS step has the mapping | Compute it again in the console | The console would need the model. A new table needs no migration |
| D-10 | Both systems' prompts say what a placeholder is, and that it is no evidence | Say nothing | Models could take `PERSON_1` for a data error |
| D-11 | `reduce_personal_data` is in the run's snapshot, true for every new run, and missing means false. Only a development evaluation can turn it off, by an option of its command | A setting of the environment | A resumed case must not change its mind |
| D-12 | One comparison on development, after tuning: the same 30 exceptions, arm `both`, one repeat, with and without the reduction, case by case. The reduction stays on whatever it shows, and a loss is reported | Skip it; all cases three times; switch it off after a loss | Privacy goes first (G-2). 30 pairs show only a large loss, of about 20 points, and the report says so |
| D-13 | Latency of a **call**: a monotonic clock around the request itself, saved in a new table `call_times`, by model and purpose. A call that ended at the 60 s limit ranks as 60 s or more in the same percentiles. Other failures are counted beside them | `finished_at - started_at`; leave timeouts out | The saved times include our own database. Without timeouts, p99 looks best when the provider is worst |
| D-14 | Latency of a **case**: the sum of its calls, retries included; no pauses between them, no waits in line or for a person | Wall time | Waits depend on the load that the evaluation makes itself |
| D-15 | Nearest rank. p95 needs 20 calls and p99 needs 100, else `null` and "too few". With 59 and 299 calls an upper bound at 95% confidence is given too (the order statistic), else "no upper bound". Always shown: p50, the slowest, the number of calls, of different cases, and how many ran at once | Always print a number | The slowest of 100 calls is below the true p99 in 37% of samples |
| D-16 | Calls: Jev and Haiku from the evaluation, Mistral to 100 calls, GPT about 30, and Sonnet from the 20 cases that section 10 of the contract already plans | 100 for each; a separate Sonnet run | Development has $2 |
| D-17 | A **hallucination** is a statement that the evidence shown to the agent does not support. It is not the same as a wrong choice, and a right choice can have one | Count wrong answers | They have different causes, and the labels already count wrong answers |
| D-18 | Counted by code, for the first and the final output of System 2: claims refused by code; candidates not listed; tool calls for IDs outside the case; and amounts, dates, day counts, IDs and placeholders in the explanation that were not shown. Forms such as "15 Feb", "€91" and "€1,234.50" are read. An amount passes if it is shown, or is the sum or difference of up to three that are | Ask a model for these | Code can decide them, and free. Blind spot, said in the report: a shown amount tied to the wrong record passes |
| D-19 | Judged by Jev, after the runs and in the evaluation only: each sentence of the **first** explanations, "supported, not supported, or no factual statement", one request a proposal with purpose `judge`. It has no run ID, counts to the split of its case, and is in no cost or latency of an arm. Arms are compared by D-18 only | Judge final outputs and compare arms by it | About $0.0002 a case. Jev's check has already filtered the final outputs of `both`, so a comparison would be circular |
| D-20 | The judge's audit: 40 real development sentences, and 30 real ones with one planted mistake each, made by code (another amount, date, person or cause), shown mixed and unmarked to the originator, who labels them blind. Wording, threshold and sentence splitter are fixed before. The report gives the share of unsupported sentences that Jev finds and its false alarms, each with a 95% interval. The judge's rate is shown only if both lower ends are at least 70%; otherwise only D-18 stands | 90% agreement on 40 | With 5% bad sentences, a judge that always says "supported" agrees in 95% |
| D-21 | Hallucinations are counted, and stop nothing new | Fail the check on them | Its false alarms are unknown. A later change can add it, with these numbers |
| D-23 | Cases that are open when this release first starts, and whose snapshot has no `reduce_personal_data`, go to a person as `workflow_error` before anything is recovered, and their unsent spans are marked `failed`. `APPLICATION_VERSION` becomes "2" | Reduce their saved steps | Their saved steps hold names, and this is rare |
| D-24 | The notes-only baseline and the judge take only a reduced case, by their types | Trust each caller | They ask Jev outside `_examine` |
| D-25 | The spaCy version, the model version and the hash of `privacy.py` are in the frozen manifest | Only our files | Another model changes the prompts |
| D-26 | Each table of the report names the runs it pools. Runs with different prompts are never pooled. The latency and with/without tables come from a command of their own, `recon eval quality`, over development and test | One report for one manifest | D-12 and D-16 are other evaluations by their hash |
| D-22 | System 1 writes no text, so it cannot invent any. The report shows its confident mistakes instead (already in T15: `uncaught_mistakes`) | A made-up rate | Honest for a model that only picks from a list |

## Out of scope

Languages other than English, and other scripts than Latin and Greek, as far as they are missed. Postal
addresses, birth dates, passport numbers and account numbers that are no IBAN. Images and attachments. Removing names from the databases on this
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

In order: recordings; one development pass; at most one tuning and a second pass if tuning changed a
prompt; D-12; labelling; freeze; test split; latency calls. The originator approves the estimate first.

| Item | Rough cost |
|---|---|
| Spent before | $0.15 |
| Recordings and D-12 | $0.15 |
| One development pass, 100 cases, three arms, once | $0.45 |
| A second pass, if needed | $0.45 |
| Mistral, 100 calls | $0.10 |
| GPT, 30 calls | $0.38 |
| **Development, limit $2** | **$1.68** |
| Test split, 50 cases, three arms, three times | $0.67 |
| Judge | $0.10 |
| Sonnet, 20 cases, only if money is left | $0.76 |
| **All, limit $5** | **about $3.20** |

Sonnet would pass the $2 for development after a second pass. It then waits for the originator.

## Testing Strategy

Unit tests for P1, P3 and P4. P2 with a real worker and fake providers. The detector runs for real in
tests: a fake would hide what it misses. Evaluation: recall of names on development, and once on the test
texts by code that prints the share only. A person labels the 70 sentences of D-20.

## Acceptance Criteria

- **AC-P1** On the development texts the detector finds at least 98% of name words, and the whole
  reduction replaces at most 0.5% of the others. A set of at least 60 lines written by hand after the code
  (lower case, capitals, initials, names that are words, other countries' names) is reported apart, and so
  is the figure for the test texts, whatever they are.
- **AC-P2** All planted emails, phones, cards and IBANs in the tests are replaced, and no amount, date or
  ID of any served case is.
- **AC-P3** No request, span, log, error, outside answer or DBOS step has a planted name, in any arm, the
  baseline and the judge included, also for a name split by hidden characters. An old checkpoint and an old
  unsent span send nothing (D-23).
- **AC-P4** With a detector that raises, no attempt is written and a person gets the case.
- **AC-P5** Two people of a case never share a placeholder, and one person has one where D-5 applies.
- **AC-P6** An approver sees the original notes, and names in the explanation.
- **AC-P7** `MODEL_MODE=replay uv run recon demo --check` passes with the new recordings.
- **AC-P8** The report has p50, p95, p99, the slowest and the number of calls by model and purpose, and
  for cases, and says "too few" under the limits of D-15.
- **AC-P9** The report has hallucinations by kind for each arm with System 2, for first and final
  outputs, and the judge's audit as D-20 says.
- **AC-P10** The report compares right answers with and without the reduction, with its sample size.
- **AC-P11** All live calls of the project together stay under $5.

## Validation Commands

```bash
uv run --no-sync pytest tests/p1_privacy tests/p2_pipeline tests/p3_quality   # P1 to P6, P8, P9
MODEL_MODE=replay uv run recon demo --check                                    # P7
uv run recon eval report --split test                                          # P9
uv run recon eval quality                                                       # P8, P10
uv run recon cost --openrouter                                                 # P11
```

## Open questions

None. The grill settled them, below.

## Notes

New dependencies: `spacy`, and `en_core_web_lg` 3.8.0 as a pinned URL with its hash in `uv.lock`. CI
downloads it once and caches it. The prompts change, so every recording and every development result
before P2 is void. Tables `pseudonyms` and `call_times` are new; existing databases get them from `init_db`.

## Grill, 2026-12-27

The originator took every recommendation.

| # | Question | Answer | In |
|---|---|---|---|
| G-1 | Is a language model of about 400 MB acceptable? | Yes. The small one missed a name in 5 of 122 texts | D-2 |
| G-2 | Is the reduction kept if it costs right answers? | Yes, always, and the loss is reported | D-12 |
| G-3 | Who labels the 40 sentences? | The originator. Without the labels, only what code proves is reported. The judges made it 70; the originator was told, and may still decline | D-20 |
| G-4 | Does a hallucination stop a proposal? | No, it is only counted for now | D-21 |
| G-5 | Do people see real names in explanations? | Yes, when signed in. Other programs and Langfuse never do | D-9 |

## AC status

Not started.
