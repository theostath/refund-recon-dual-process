# Spec: personal data, latency and hallucinations

Intent: `specs/intent-privacy-latency-hallucination.md` · Status: v5, judged, amended by P1 · 2026-12-27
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
  (`src/recon/evaluation_live.py:357`, `_ask_baseline`).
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
| D-1 | One reduction for the whole case, inside the existing `examine` transaction and no new DBOS step, in this order: `check_input` on the original, so that placeholders never push a case over a limit; `clean_text` and NFKC on notes **and reference texts**; then the replacement. Nothing changes a text afterwards. `_examine` returns only the reduced case. `start` no longer compares with `check_input` | In each prompt builder or in `ModelAccess`; a step of its own | One place cannot be forgotten by a new prompt. Cleaning later would join a split name again. A new step would break the replay of workflows in flight |
| D-2 | Names: spaCy `en_core_web_lg`, words of `PERSON` entities and capitalised proper nouns. Never a name: a word with a digit, an ID of the case, a possessive `'s`, a word of the fixed list under P1, or a single letter, unless it is an initial directly before a name | Presidio, GLiNER, an outside model | The best measured. Presidio wraps the same spaCy model, GLiNER brings PyTorch, an outside model would get the names. "Form R" is evidence |
| D-3 | IBANs (checksum), cards (Luhn, a card's first digits), emails and phones by pattern. All matches are found on the one cleaned text, the longest wins where they overlap, and everything is replaced in one pass | Leave them; one pass for each kind | Real notes have them. Later passes would find names in `EMAIL_1`, and a phone inside a card |
| D-4 | Placeholders `PERSON_1`, `EMAIL_1`, `PHONE_1`, `CARD_1`, `IBAN_1`, numbered by first appearance in the case: notes in order, then records in the order they are shown | One `[NAME]` for all; made-up names | "The second refund is the companion's" needs two people to stay two. A made-up name could be read as fact |
| D-5 | Neighbouring name words are one name, not across the end of a sentence. A first name, a last name or an initial with a last name gets the number of the full name in the case if exactly one fits, else its own. Words of a full name are also replaced where the detector missed them, as whole words; in lower case only if the tagger does not see a verb, pronoun or other function word there | Match only what the detector marks; replace in any case of letters | "J. Petrakis" is Jonas Petrakis. "He will mark the form" is not Will Mark, and "the second refund" must survive a caller named Second Refund |
| D-6 | Text that looks like a placeholder, in any case, width or spacing, becomes `[placeholder]`, unless it is the start of a card or phone number | Leave it | A note could pose as another person of the case |
| D-7 | IDs, amounts, dates and gendered words stay | Remove them | A case cannot be solved without them. IDs are random and name nobody. The README says that the result is reduced, not anonymous |
| D-8 | Any failure of the detector becomes one error with a fixed text and no cause, then a `workflow_error` with a person and no model call. The worker loads the model **before it takes its lock**, and refuses to start without it; so does the evaluation before it asks anything. `run_worker` takes a detector as an argument. One text at a time is given to it, under a lock | Send the text as it is; keep the error's text; load after the lock | The constraint of the intent. An error's text can hold the note. The supervisor reports a start once the lock is held. Loading takes about 3.5 s and 680 MB |
| D-9 | A new table `reductions` keeps, for each run and case, the reduced case and what each placeholder stands for, written in the `examine` transaction. One function, `restore`, puts names back by whole token. The console uses it on every text of a proposal and its check (explanation, `statement`, claims, failed claims) for people who are signed in, and the demo does in its terminal. No span, log, outside answer or DBOS step has the mapping. The baseline has no run, and saves none | Compute it again in the console | The console would need the model. The reduced case is the evidence that D-18 and D-19 compare with. A new table needs no migration |
| D-10 | Both systems' prompts say what a placeholder is, and that it is no evidence | Say nothing | Models could take `PERSON_1` for a data error |
| D-11 | `reduce_personal_data` is in the run's snapshot: false where it is missing, true in every new run. Only a development evaluation can turn it off, by an option of its command | A setting of the environment; a default of true | A resumed case must not change its mind, and an old run was not reduced |
| D-12 | One comparison on development, **after the test split**: the same 30 exceptions, arm `both`, one repeat, with and without the reduction, case by case. The reduction stays on whatever it shows, and a loss is reported | Skip it; all cases three times; switch it off after a loss; run it before the freeze | Privacy goes first (G-2). 30 pairs show only a large loss, of about 20 points, and the report says so. `tune` and `freeze` take the newest development evaluation, and must not take this one |
| D-13 | Latency of a **call**: a monotonic clock around the request itself, saved in a new table `call_times`, by model and purpose. A call that ended at the 60 s limit ranks as 60 s or more in the same percentiles. Other failures are counted beside them | `finished_at - started_at`; leave timeouts out | The saved times include our own database. Without timeouts, p99 looks best when the provider is worst |
| D-14 | Latency of a **case**: the sum of its calls, retries included; no pauses between them, no waits in line or for a person | Wall time | Waits depend on the load that the evaluation makes itself |
| D-15 | Nearest rank. p95 needs 20 calls and p99 needs 100, else `null` and "too few". With 59 and 299 calls an upper bound at 95% confidence is given too (the order statistic), else "no upper bound". Always shown: p50, the slowest, the number of calls, of different cases, and how many ran at once | Always print a number | The slowest of 100 calls is below the true p99 in 37% of samples |
| D-16 | Calls: Jev and Haiku from the evaluation, Mistral to 100 calls, GPT about 30, and Sonnet from the 20 cases that section 10 of the contract already plans | 100 for each; a separate Sonnet run | Development has $2 |
| D-17 | A **hallucination** is a statement that the evidence shown to the agent does not support. It is not the same as a wrong choice, and a right choice can have one | Count wrong answers | They have different causes, and the labels already count wrong answers |
| D-18 | Counted by code, for the first and the final output of System 2: claims refused by code; candidates not listed; tool calls for IDs outside the case; and amounts, dates, day counts, IDs and placeholders in the explanation that were not shown. **Shown** are the notes, the facts and the records that System 2 opened, from `reductions` and the tool calls in its saved answers. Forms such as "15 Feb", "€91" and "€1,234.50" are read. An amount passes if it is shown, or is the sum or difference of up to three that are | Ask a model for these | Code can decide them, and free. Blind spot, said in the report: a shown amount tied to the wrong record passes |
| D-19 | Judged by Jev, after the runs and in the evaluation only: each sentence of the **first** explanations, "supported, not supported, or no factual statement", one request a proposal with purpose `judge`. It has no run ID and a call key of its own, `judge:<split>:<proposal>`. `_is_of_test` reads the split from that key, and `case_run_costs` and case latency leave the purpose out. Arms are compared by D-18 only | Judge final outputs and compare arms by it | About $0.0002 a case. Jev's check has already filtered the final outputs of `both`, so a comparison would be circular |
| D-20 | The judge's audit: 40 real development sentences, and 30 real ones with one planted mistake each, made by code (another amount, date, person or cause), shown mixed and unmarked to the originator, who labels them blind. Wording, threshold and sentence splitter are fixed before. The report gives the share of unsupported sentences that Jev finds and its false alarms, each with a 95% interval. The judge's rate is shown only if both lower ends are at least 70%; otherwise only D-18 stands | 90% agreement on 40 | With 5% bad sentences, a judge that always says "supported" agrees in 95% |
| D-21 | Hallucinations are counted, and stop nothing new | Fail the check on them | Its false alarms are unknown. A later change can add it, with these numbers |
| D-23 | Before `DBOS.launch`, the worker cancels the DBOS workflows of open cases whose snapshot has no true `reduce_personal_data`, queued ones included, hands these cases to a person as `workflow_error`, and marks their unsent spans `failed`, before the sender recovers. Decisions of people go on. `APPLICATION_VERSION` stays "1" | Reduce their saved steps; a new version, which would leave them open for ever | Their saved steps hold names, and this is rare |
| D-24 | The notes-only baseline and the judge take only a reduced case, by their types | Trust each caller | They ask Jev outside `_examine` |
| D-25 | The spaCy version, the model version and the hash of `uv.lock` are in the frozen manifest. `privacy.py` is already hashed with the other sources | Only our files | Another model changes the prompts |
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

Behaviour: D-2 to D-8, without the pipeline. In `recon.privacy`:

```python
class Detector(Protocol):
    def __call__(self, text: str) -> Sequence[Token]: ...   # raises anything

@dataclass(frozen=True)
class Token:            # one word of the text
    start: int; end: int
    person: bool        # part of a PERSON entity
    proper: bool        # tagged as a proper noun
    function_word: bool # verb, auxiliary, pronoun, determiner, preposition, conjunction, particle, adjective, adverb, number

class DetectorFailed(Exception): ...                      # fixed text, no cause, no context
@dataclass(frozen=True)
class Reduced:
    case: RefundCase; names: Mapping[str, str]            # placeholder -> fullest form as written

def load_detector() -> Detector: ...                      # DetectorFailed if the model is missing
def reduce_case(case: RefundCase, detector: Detector) -> Reduced: ...  # cleans, then replaces
def restore(text: str, names: Mapping[str, str]) -> str: ...
```

The fixed list, in any case of letters: airline carrier airport system bank receipt card flight ticket
window aisle desk team manager supervisor assistant doctor brother sister mother father wife husband son
daughter cousin friend colleague neighbour neighbor partner twin roommate companion customer passenger
client agent refund refunds payment payments settlement booking reservation chargeback fee fare form note
first second third one two three zero hers his mr mrs ms miss dr sir madam person email phone iban
placeholder notice advice audit finance compliance evaluation timeline voicemail i ai, the weekdays and
the months. A month that the detector marks as part of a `PERSON`, directly before a name word, belongs to
the name ("May Okoro"). A person called May by first name alone is missed, and this is said.

`pyproject.toml` pins the wheel of the language model by URL. Hatchling refuses a direct reference in
`dependencies` unless `[tool.hatch.metadata] allow-direct-references = true`; `[tool.uv.sources]` is the
other way. The labels of the development texts, a list of name words, are committed in `tests/p1_privacy/`.

Red first: tests on
a list of texts written for the tests, with names, emails, phones, cards, IBANs, near misses (amounts,
dates, record IDs, order numbers) and hostile placeholders. Files: `privacy.py`, `pyproject.toml`,
`uv.lock`, `tests/p1_privacy/`.

### P2 In the pipeline (after P1)

Behaviour: D-1, D-8 to D-11. Red first: with a fake provider that keeps every request, no request of any
arm, screen, check or baseline has a planted name; a failing detector sends nothing; the console shows
the names and no span has them; an old database with an open case sends nothing. Other worker tests pass a
stub detector; tests of real worker processes use the real one. `test_committed.py` stays red until the
recordings of P5, so P2 is not pushed before them.
Files: the pipeline and console files above, `tests/p2_pipeline/`.

### P3 Latency (after T15)

Behaviour: D-13 to D-15. Red first: small sets of rows with percentiles worked out by hand, at 19, 20,
99 and 100 calls. Files: `evaluation_quality.py`, the report, `tests/p3_quality/`.

### P4 Hallucinations (after P2 and P3)

Behaviour: D-17 to D-22. Red first: explanations with one invented amount, date, ID or placeholder each,
and right ones with sums and differences. `recon eval label` shows sentences one by one and saves a
person's answers outside git. Files: as P3, `cli/eval.py`.

### P5 Paid runs (no new code)

In order: recordings; one development pass; at most one tuning and a second pass if tuning changed a
prompt; labelling; freeze; test split; D-12; latency calls. The originator approves the estimate first.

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
tests of P1 and P2: a fake would hide what it misses. Evaluation: recall of names on development. A person labels the 70 sentences of D-20.

## Acceptance Criteria

- **AC-P1** On the development texts the detector finds at least 98% of name words, and the whole
  reduction replaces at most 0.5% of the others. A set of at least 60 lines written by hand after the code
  (lower case, capitals, initials, names that are words, other countries' names) is reported apart,
  whatever it is. Someone who did not write the code writes it. The test texts have no labels and get no figure.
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
before P2 is void. Tables `reductions` and `call_times` are new; existing databases get them from `init_db`.

## Grill, 2026-12-27

The originator took every recommendation.

| # | Question | Answer | In |
|---|---|---|---|
| G-1 | Is a language model of about 400 MB acceptable? | Yes. The small one missed a name in 5 of 122 texts | D-2 |
| G-2 | Is the reduction kept if it costs right answers? | Yes, always, and the loss is reported | D-12 |
| G-3 | Who labels the 40 sentences? | The originator. Without the labels, only what code proves is reported. The judges made it 70; the originator was told, and may still decline | D-20 |
| G-4 | Does a hallucination stop a proposal? | No, it is only counted for now | D-21 |
| G-5 | Do people see real names in explanations? | Yes, when signed in. Other programs and Langfuse never do | D-9 |

## Amendments

**2026-12-27, from the tests of P1.** All narrow what can leak; the panel's decisions stand.

- A-1: a month as a first name, see the list under P1.
- A-2: characters that Unicode calls "default ignorable" and `clean_text` keeps (U+034F, the Hangul
  fillers, variation selectors, Mongolian separators) are removed too, in `privacy.py`.
- A-3: the detector gets a curly apostrophe as a straight one. The text itself keeps its own.
- A-4: ten digits, together or in groups, are a phone directly after one of the words phone, tel,
  telephone, mobile, cell, call, ring or whatsapp, with an optional full stop, colon, "me", "us", "at" or
  "on" between. Elsewhere they stay, since ticket serials look the same.
- A-5: missed words spread from every name found, not only from full names. This was open in D-5.
- A-6, for P3, from the check of T15: a test report whose data could not be compared says so in the
  report itself, not only on stderr. Accepted as they are: the room for parallel calls comes from
  reserves already seen, so raising `SYSTEM2__MAX_TOKENS` between runs can cost calls twice (never more
  than `--max-usd`); and a new, committed freeze after a change of the truth is a new evaluation.
- A-7: cities, airlines and other proper nouns that are not on the list are replaced as people are
  ("flight to Athens" gives `PERSON_1`). Kept, since the model often takes a name for a place, and a case
  does not turn on them. The prompts (D-10) say that a placeholder can also be a place or a company.
- A-8 to A-14 come from the independent check of P1. **Its held-out set, 119 texts written before its
  author saw the code, run once: 183 of 199 name words replaced (92.0%), and 31 of 653 others (4.7%).**
  This is the figure to report for the code of `c636fc6`. A later figure needs a new set.
- A-8, airline names: `SURNAME/GIVEN`, letters only, is two parts of one name, whatever the detector says,
  if a title follows (MR, MRS, MS, MISS, MSTR, CHD, INF, also joined to the given name) or a digit stands
  directly before it (`1SELLERBY/ANTON MR`, `NM1HADDAD/SAMIR`). The digit and the title stay. "Anton
  Sellerby" elsewhere is the same person.
- A-9, digits: a run of at least four letters that touches a digit is replaced if the case has it as a name
  elsewhere, or if the detector marks it as `person`. This narrows D-2; IDs of the case still stay.
- A-10, numbers behind a phone: a phone never takes digits of an amount (`+30 697 555 0142 91.50 EUR`).
- A-11, separators: between the digits of a phone, card or IBAN, any Unicode dash, a full stop, a slash or
  up to four spaces count, as far as dates, amounts, IDs and ticket numbers still stay. `+(30)` begins a
  phone.
- A-12, more numbers: cards of Diners (30, 36, 38, 39), Discover (644 to 649, 65), UnionPay (62) and
  Maestro (50, 56 to 58, 63, 67) with the right checksum, all with 14 digits or more. The words of A-4 also
  are "phone number", mob, ph and fax, and "him", "her" and "them" may stand between.
- A-13, spreading: a word spreads to lower case only if the detector marked it as `person` somewhere, or
  A-8 found it. So "LESS PENALTY" no longer takes "the penalty" out of another note.
- A-14, particles: de, la, del, della, di, da, van, von, der, den, bin, al, el, dos and le between two name
  words belong to the name. U+2800 and private-use characters are removed like those of A-2. Any error of
  the detector's answer, also a wrong type, is `DetectorFailed`.
- A-15, from the tests of A-8 and A-9: a placeholder never touches a letter or a digit; a space is put
  between them. Else "PETRAKIS2" would become `PERSON_12`, another person, and `restore` would miss it.
- A-16, from the tests of P3, for P4: the judge's call key is `judge:<split>:<manifest hash>:<proposal>`,
  so that its calls belong to one evaluation (D-26). Its wording, threshold and sentence splitter live in
  a source file that the manifest freezes, not in `evaluation_quality.py`, which is not frozen.
- A-17, from the second check. **Its held-out set, 176 texts, run once on `cdf56de`: 273 of 280 name
  words replaced (97.5%, 95% interval 94.9 to 98.8%), 64 of 1,080 other words (5.9%), 18 of 19 values, and
  5 of 82 amounts, dates or IDs damaged (their currency or prefix, no digit).** This is the figure to
  report. Afterwards the fixed list got words of the trade (penalty, departure, approved, ref and
  others) and the usual currencies, and the letter after "form:", "form no." or "forms R and" stays.
  Left as limits: half a name that the model does not see ("yannis petridis"), an initial behind a name
  ("Maria K."), "(555) 012-3498" without a country code, user names.
- Known limits, said in the README: names that are ordinary words, such as Will or Summer, where the
  model does not see a name; names disguised on purpose (`J o n a s`, `J0nas`, small capitals, combining
  marks), since who writes a note has no reason to hide a name from us; user names in links; quoted local
  parts of email addresses; ten digits with a leading 0 that are a claim or batch number are replaced; a
  14-digit ticket number that begins like a Diners card and passes its checksum is replaced.
- Known limit: a month as a last name ("Theresa May") stays.
- Known limit: a ticket number that begins with 00 can be taken for a phone, and is then replaced.
- A-18, from the tests of P2: a run is old (D-23) if its snapshot says nothing about the reduction, or says
  false and is not an evaluation of the development split, which D-11 allows. All unsent spans of old runs
  become `failed`, also those of finished cases. The baseline is reduced even with `--no-reduction` (D-24).
- A-19: a tool's text is never cut inside a placeholder; `PERSON_12` would become `PERSON_1`.
- A-20, decided by the originator on 27 December 2026: Sonnet runs last, only if money is left, and not at
  all if the second development pass was needed.
- A-21, from the check of P4: the days between any two dates of the records count as shown. Before, 71 of 90
  cases had a right day count that was called a hallucination. The price: of all day counts up to 60, about
  18% pass by chance over the development cases (amounts to the cent: 0.04% or less). Sums rounded to the
  euro still count as not shown, and US dates and amounts in words are not read. The report says so.
- A-22, from the development run (100 cases, 28 December 2026): `recon eval tune` chose 0.65 for the
  confidence, 0.4 for contradicting notes, 0.15 for suspected instructions, 0.1 for enough evidence and
  0.2 for the check. They are now the defaults. Under the old ones, the full flow had 58 right, 8 wrong
  and 34 without an answer, since the check refused 26 of 62 right proposals. The saved answers replayed
  with the new ones give 81, 18 and 1; no prompt changed, so there is no second development pass. The full
  flow then still costs about 109% of System 2 alone, so the success rule probably fails on cost.
- A-23, asked for by the originator: requests to Claude mark the end of the system prompt with
  `cache_control` (5 minutes; Haiku 5.5 caches from 512 tokens, reads at 0.1 and writes at 1.25 of the
  price). Nothing about a case is before the marker. The demo is recorded again, as A-22 needs anyway: System 2
  is told why a case was sent on, and the thresholds decide that. The reserve stays a token for each byte, which leaves more room than a write needs.
  Rejected for System 2: compaction, which starts at 50,000 tokens or more, while the longest prompt of
  development had 8,159; and clearing tool results, which removes text that a claim must cite.
- A-24, asked for by the originator: `recon eval label --browser` shows the same blind questions on a page.
  It listens on 127.0.0.1 at a free port; its address has a token behind `#`, without which nothing can be
  read or answered. An answer counts only for the sentence that is shown, so a double click labels nothing
  unread, and it is chosen first and saved second, since a saved label stays. Terminal and page go on from
  each other. The code is in `console/`, which the manifest does not freeze.
- A-25, decided by the originator on 28 December 2026: no person labels the audit of D-20. A fresh Claude
  Opus agent, which saw only the sentences, their evidence and the three definitions, answered all 70
  instead. This is one AI checking another, so it does not count as the audit: its answers are not saved as
  labels, and Jev's own rate stays out of the report. What may be reported, named as an AI check: the agent
  rejected 30 of 30 planted sentences and 11 of 40 real ones (5 of these unsure); Jev rejected 28 of 30 and
  4 of 40. Of the 41 that the agent rejected, Jev found 31 (76%, 95% interval 61 to 86%), and of the 29
  others it rejected 1. The counts by code stay the main figure.
- A-26: D-12 ran after the test split, for $0.065: 22 of 30 right with the reduction, 23 without, 27 answers the
  same. The table is in `docs/results/hidden-names.md`, not in `recon eval quality`, which does not compare
  evaluations case by case.

## AC status

Checked on 28 December 2026 on `eff2530` by an agent that wrote none of the code, unless a row names another commit.

| Criterion | Status | Evidence |
|---|---|---|
| AC-P1 | ran and passed | p1 test_real_detector.py: 100.0% of 173 words; whole reduction 357 of 357, 0 of 4,754 others. Held-out set of 176 texts by another agent: 97.5%, reported apart, but measured on cdf56de and not on today's rules (A-17) |
| AC-P2 | ran and passed | p1 planted_values_are_replaced_in_the_development_cases, no_id_amount_or_date_of_a_served_case_is_replaced |
| AC-P3 | ran and passed | p2 test_pipeline, test_evaluation, test_old_state; p4 a_name_reaches_neither_the_judge_nor_a_database. Own scan of saved live data: 0 names in 13 reduced runs; the scan does find them in the run without reduction (90 spans) |
| AC-P4 | ran and passed | p2 test_failures.py a_person_gets_the_case_and_no_model_does |
| AC-P5 | ran and passed | p1 test_names.py: two_people..., a_full_name_is_one_placeholder..., a_part_of_two_full_names_is_a_third_person |
| AC-P6 | ran and passed | p2 people_see_names_in_the_proposal, people_see_the_original_notes_and_reference_texts (viewer, operator, approver) |
| AC-P7 | ran and passed | MODEL_MODE=replay `recon demo --check` in the clone: 8 OK lines, 'Result: passed', exit 0 |
| AC-P8 | ran and passed | partly: `recon eval quality` has all figures and 'too few' for Haiku, Jev and cases; p3 percentiles at 19, 20, 99, 100. Mistral, GPT and Sonnet (D-16) were never called |
| AC-P9 | not run | the audit half: 1 of 70 sentences has a person's label (A-25). The counts by kind, arm, first and final are in the report and pass (first 4 of 150 and 7 of 112, final 0 and 0) |
| AC-P10 | ran and passed | docs/results/hidden-names.md (A-26: not in the command). Recomputed from the saved runs: 22 and 23 of 30, 27 the same, 1 and 2 the other way |
| AC-P11 | ran and passed | Local records: $0.786546 known, and 3 lost calls of at most $0.010023 in all; about $0.15 earlier by this spec. OpenRouter's own figure for the key: $0.736004 |

### Amendments that were noted here

