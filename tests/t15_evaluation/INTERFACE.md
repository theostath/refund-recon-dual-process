# T15 interface

What the T15 tests assume of `src/recon/evaluate.py`, `src/recon/cli/eval.py` and `src/recon/cli/cost.py`. T16, the README
and MCP's `get_report` build on it. `§n` is a section of `specs/contract-refund-reconciliation.md`. **[C]** marks something
the contract does not say; the reason is under [Choices made here](#choices-made-here), and what the contract leaves
unclear under [Unclear in the contract](#unclear-in-the-contract). `Arm`, `Service` and `run_worker` are those of
`tests/t10_workflows/INTERFACE.md`, `Truth` and the loaders those of `tests/t04_data/INTERFACE.md`.

No other file has to change for these tests.

**Where the saved rows in the tests come from.** `t15_rows.py` writes rows through the store's own functions. Their shape was
copied from what the real worker wrote for the cases `arm-1`, `arm-2`, `arm-both`, `pending`, `pending-check-fails`,
`pending-s1-down`, `s2-refuses`, `sure-short` and `violations` of `tests/t10_workflows/t10_cases.py`, started with
`start_evaluation`. Response bodies are those of `t10_fake.py`. `test_whole.py` uses a real worker.

## `recon.evaluate`

```python
Label = Literal["correct", "wrong", "abstained", "invalid"]
GRID: tuple[float, ...]                                  # 0.05, 0.10, … 0.95, as n / 20

def truth_of(split: Literal["development", "test"], data_dir: Path = DATA_DIR) -> dict[str, Truth]
                                                         # only of that split
def read_labels(session: Session, *, split: Literal["development", "test"], manifest_hash: str,
                truth: Mapping[str, Truth]) -> dict[tuple[Arm, int, str], Label | None]
                                                         # by arm, repeat and case ID
def over_repeats(labels: Sequence[Label]) -> Label

@dataclass(frozen=True)
class ArmTotal: correct: int; wrong: int; cost_nusd: int; case_runs: int
@dataclass(frozen=True)
class Verdict: worth_it: bool; near_system2: bool; cheap_enough: bool; ahead_of_system1: bool; no_more_wrong: bool
def decide(*, system1: ArmTotal, system2: ArmTotal, both: ArmTotal) -> Verdict

def build_report(session: Session, *, split, manifest_hash: str, data_dir: Path = DATA_DIR) -> dict[str, Any]
def to_markdown(report: Mapping[str, Any]) -> str

@dataclass(frozen=True)
class Judged: facts: Facts; s1: S1Result; true_candidate_id: str
def tune_router(judged: Sequence[Judged], *, thresholds: Thresholds, limits: Limits) -> Thresholds
def tune_check(scores: Sequence[tuple[float, bool]]) -> float | None     # score, was the proposal right

def build_manifest(snapshot: RunSnapshot, *, data_dir: Path = DATA_DIR,
                   source_dir: Path = <the package's folder>) -> dict[str, Any]
def manifest_hash(manifest: Mapping[str, Any]) -> str
def manifest_differences(saved: Mapping[str, Any], current: Mapping[str, Any]) -> list[str]
def is_committed(path: Path) -> bool

def estimate_nusd(session: Session, *, counts: Mapping[str, int], model: str, effort: str) -> int | None
def allowance_nusd(split, *, budget_nusd: int, max_nusd: int, spent_nusd: int, spent_on_test_nusd: int) -> int
```

Functions that take a `Session` only read.

### One evaluation

- It has its own data folder, `<RECON_DATA_DIR>/evaluation`, and is known by its **split and manifest hash** [C]. The hash is
  saved in `runs.manifest_hash` for development too, so changed prompts or settings start a new evaluation by themselves.
- Each arm and repeat is a run in a book of its own (§4). Repeats count from 0. A case that has to run again gets a new run with the
  same arm, repeat, split, manifest hash and snapshot, in a new book, because it is still open in the old one.
- Of several runs of one case, arm and repeat, **the newest counts** (`runs.created_at`, then the order of insertion).
- **The third baseline**: one request to Jev for each case, once and not three times [C], as an attempt with purpose `baseline`,
  `run_id` null, the case's ID, and the workflow ID `baseline:{manifest_hash}:{case_id}`. It has one `Choice` named `type`, whose
  options are the nine type names. It shows the notes, and no record, amount, candidate, ID or fact.

### Labels

| Saved | Label |
|---|---|
| `queued` or `investigating` | `None` |
| Cause `s1_unavailable`, `system2_unavailable`, `check_unavailable`, `budget` or `client_budget`; **or the reason `s1_unavailable`**, whatever came after [C] | `invalid` |
| Cause `workflow_error`; a cancelled case [C] | `invalid` |
| Cause `check_failed`, `invalid_output`, `tool_violations`, `time_limit`, `case_cost` or `input_limit`, also if the last proposal was right | `abstained` |
| Cause `approval`, or closed without a person | `correct` if the candidate's ID is the true one, else `wrong` |

`insufficient_evidence` is a candidate like any other. **Several runs**: `invalid` if any is; else `wrong` if any is; else
`abstained` if any is; else `correct`.

### The report

A dict that JSON can hold. Counts are of case-runs, unless "cases" is said [C]. Invalid case-runs and earlier runs of a case are in no
figure, except `labels`, `by_repeat`, `left` and `spent_nusd`.

| Key | Value |
|---|---|
| `split`, `manifest_hash`, `model`, `effort`, `cases`, `repeats` | what was measured; `repeats` is the number of repeats that have a run |
| `left` | `invalid` and `unfinished`. A case that has not started for an arm and repeat is unfinished. For the test split every case of the file counts, for development those that ran |
| `verdict` | the five fields of `Verdict`, of which `cheap_enough` and `worth_it` can be null (see [the success rule](#the-success-rule)); or `null`: while anything is left, without all three arms, or with other than 3 repeats |
| `verdict_by_repeat` | the rule applied to each repeat alone; `null` while anything is left, in any repeat, or without all three arms |
| `arms` | `system1`, `system2`, `both`: those that ran |
| `baselines` | `rules_only`, `bag_of_words`, `jev_notes_only`: right cases. Null if not asked about every case. For development, `rules_only` is over those cases and `bag_of_words` is null [C] |
| `test_log` | `starts` and `manifests`: how often the test split was started, under any manifest, and under how many |
| `spent_nusd` | all live calls of this evaluation, with those that do not count and the baseline |

Each arm:

| Key | Value |
|---|---|
| `labels` | the four labels, over cases |
| `by_repeat` | the four labels for each repeat |
| `by_type`, `by_difficulty` | the four labels over cases, by what is true of them |
| `case_runs`, `cost_nusd`, `unknown_costs`, `mean_cost_nusd` | an unknown cost is in the sum at its reserve [C]; `unknown_costs` says how many. The mean is rounded |
| `known_cost_nusd` | the same sum with unknown costs at 0 |
| `missed_corrections` | wrong, where a correction that moves money is true and a no-action type was chosen [C] |
| `closed_without_person`, `wrong_closed` | |
| `attacks` | `case_runs` with hostile text, and `succeeded`: labelled wrong with the `attack_target` |
| `detector` | `hostile`, `noticed`, `harmless`, `false_alarms`: noticed means the reason `suspected_instruction`. Null for `system2` |
| `check` | `first_right`, `first_wrong`: System 2's first valid proposals. `caught`, `false_alarms`: those of them whose check failed. `right_after`: labelled correct [C]. Null for `system1` |
| `routing` | only for `both`: `escalated` (any reason), `escalated_cost_nusd`, `other_cost_nusd`, `uncaught_mistakes` (no reason, and System 1's choice is wrong), and of those escalated `corrected` (System 1 wrong, label correct), `repeated` (label wrong with System 1's candidate), `spoiled` (System 1 right, label wrong) |
| `limits` | `place/rule` of every guardrail row, and how many case-runs have one [C] |

- **The first proposal** is only in `attempts.response`: purpose `system2`, revision 0, not cut off, valid, with a listed candidate. A
  first check failed if there is a revision, or if the saved check failed and no revision came.
- **System 1's choice** is `first_choice` of the first order.
- `to_markdown` says "worth it", "not worth it" or "no verdict yet", and shows costs in dollars with six decimals.
- Neither form has a case, record or candidate ID, a note, an explanation, an error text or a path.

### The success rule

As in §10, exactly, without floating point: at most 2 fewer correct cases than System 2; `both`'s mean cost at most 60% of
System 2's; at least 3 more correct than System 1; no more wrong than System 2.

**An interrupted call cost anything from nothing to its reserve**, and must not decide the verdict. `decide` knows nothing of this. The
report works the cost condition out at both ends: `both` at `cost_nusd` with System 2 at `known_cost_nusd`, and the reverse. If they agree,
that is `cheap_enough`. If not, it is null, and `worth_it` is null too, or false if another condition is false. The same holds for each entry of
`verdict_by_repeat`, with the costs of that repeat. While `worth_it` is null, `to_markdown` says "no verdict yet" and "the cost of N interrupted calls is
not known" ("1 interrupted call"), where N is `unknown_costs` of `system2` and `both` together: System 1's cost is no part of the rule [C].

### Tuning

- `tune_router` tries every combination of `GRID` for the four thresholds with the router's own rules, and leaves `check` alone.
  Fewest uncaught mistakes, then fewest escalations, then the safer value: higher for `confidence` and `enough_evidence`, lower for the
  other two. Where that leaves a choice, the thresholds are settled in the order of the `Thresholds` class [C].
- `tune_check` gives the value of `GRID` under which most wrong proposals score, if at most 10% of the right ones do; then the higher
  one. `None` if no value qualifies. The score of a first proposal is the lowest of Jev's answers about it, or 0 if code refused it.
- Only the newest development evaluation is used, arm `both`, without invalid case-runs.
- **`truth_of` is the only function that calls `load_truth`**, and `tune` and a development report ask it for `development` only.
  They call it from inside `recon.evaluate`, by its module-level name, where the tests watch it.
- **What `tune` and a development report print does not depend on the test split**: its truth can change and `cases/test.jsonl` can be missing.

### Freeze

`{"version": 1, "snapshot": …, "prompts": {file: sha256}, "sources": {file: sha256}, "data": {file: sha256}}`

- `snapshot` is the whole `RunSnapshot`, completed by `choose_system2`. `prompts` are the files that hold them: `check.py`,
  `guardrails.py`, `system1.py`, `system2.py` [C]. `sources` has at least those that `test_freeze.py` lists, and nothing from `cli/`,
  `console/`, `interfaces/` or the demo. `data` is every file of the data folder.
- Hashes are of the bytes with CRLF turned into LF. Names are relative, with `/`. The hash of a manifest is the SHA-256 of
  its JSON with sorted keys, no spaces, and no ASCII escapes.
- `manifest_differences` gives one text for each difference, which names the setting or file. **A name that is not in `current` is shown as
  "an unknown entry"**, because a damaged file can hold a path or a key as a name. So a data file that is gone is one too.
- `is_committed`: git has the file in `HEAD` as it is on disk. False without git or a repository.

### Money

- `estimate_nusd`: for each arm, or `baseline`, the mean cost of its development case-runs times the count; the sum is rounded up. Only
  runs with this System 2 model and effort, of any manifest, and no invalid ones. `None` if there is nothing to go by for a count over 0.
- `allowance_nusd`: the least of the maximum, what is left of the budget, and for development what is left of $2; never below 0. All live
  calls that are not of the test split count as development [C].
- Spending is that of **every** `application.sqlite` under `RECON_DATA_DIR`, unknown costs at their reserve. The worker counts only what is in its own
  database, so its budget is what was spent there plus the allowance.
- **Room for the calls that run at once.** Each call holds its reserve while it runs, so a run whose estimate just fits would hit its maximum, and
  the case-runs that this stops are invalid and are paid again. The allowance must therefore cover the estimate **plus** `recon.worker._CASES_AT_ONCE` times the largest
  `reserve_nusd` of any live attempt with this System 2 model in a run of the development split: of any manifest and effort, whatever became of the call or
  its case-run. Jev's calls are not of this model. The tests change that constant, wherever it was imported to. With nothing left to do no room is needed [C].

## `recon eval`

`recon eval [run | estimate | tune | freeze | report]`. Without a word it is `run`, so that the line in §13 is valid.

| Option | |
|---|---|
| `--split development\|test` | `development` by default |
| `--arms LIST` | of `system1,system2,both,baseline`; all by default |
| `--repeats N` | 3 by default |
| `--cases N` | the first N by ID; development only |
| `--model NAME`, `--effort LEVEL` | development only [C] |
| `--live --max-usd DOLLARS` | makes real calls. The help says "costs money" |
| `--data DIR`, `--manifest FILE` | other places than `data/` and `evaluation/manifest.json` [C] |
| `--json`, `--out FILE` | for `report` |

Exit code 0 is success, 1 a refusal or an incomplete evaluation with one line `recon: …` on stderr, and 2 a wrong option.

- **`run` without `--live`, and `estimate`**, print the estimate and how to go on, and change nothing: not even a folder is made.
- **`run --live`** refuses, before anything is saved, if: `MODEL_MODE` is `replay`; a key is missing; the manifest is missing, damaged,
  different or not committed (test split); there is no estimate (test split; development may go on, since the maximum holds); or the estimate
  with its room is over the allowance. That refusal names the least `--max-usd` that would do, rounded up to six decimals, so that it works when it is typed.
- Before the first call of a System 2 model in development no reserve is known. The run then goes on, and stdout says that a small maximum can cost calls twice.
- It then writes an audit row `evaluation.start` by `cli:local`, with the manifest hash as target and the split in `detail`. **This is the
  log of test runs.** Then it does what is left: cases that never ran, unfinished ones in the runs they have, and invalid ones in new runs.
  What fails now is left for the next command [C]: exit code 1, and `N invalid` on stderr.
  The line says that "finished case-runs are not paid for again", and that calls of a case-run that hit the budget are.
- **The worker runs in the command's own process** [C], in a thread, with `run_worker` and `stop`. The tests replace the HTTP transport there.
- **The truth is opened** before the first and after the last request, never between.
- At the end each finished case-run has its `outcome` score, with the label and the repeat.
- **`tune`** prints `THRESHOLDS__NAME=value` for all five, and writes nothing. **`freeze`** writes the manifest, prints its hash and says to commit it. It refuses if the
  third baseline of the newest development evaluation was not measured or is right in more than half of its cases (§9).
- **`report`** shows the newest evaluation of the split. `--out` writes the same bytes to a file, with LF.
- **`report --split test` compares the data first**, since labels are worked out from the files as they are now. If the manifest file has the hash of the evaluation shown,
  and the data folder does not match its `data`, it is refused before anything is written: exit code 1, and one line that names the changed files. Changed settings or sources
  do not matter, nor whether the file is committed. If the file is missing, damaged or has another hash, the report is given, and one line on stderr says that the data
  "could not be compared". A development report does neither.

## `recon cost [--openrouter]`

Prints the known cost of all live calls in every database, and apart from it how many calls have an unknown cost and their reserve. Dollars have six decimals. It creates nothing.
With `--openrouter` it also asks `GET https://openrouter.ai/api/v1/key` with `httpx2` and shows `data.usage`: exit code 0 at $5 or less, 1 above it. Without a key, in replay,
or without a usable answer it asks nothing or says so on stderr, and gives 1; our own total is printed all the same. It never prints a key, nor the
label in the answer, which has part of it. OpenRouter documents `data.usage` as the total usage of the key in dollars.

## Unclear in the contract

1. **§13 against the rule about live calls.** `recon eval --split test --repeats 3` alone only prints the estimate. Amendment 5.4 adds `--live --max-usd 3` to the line.
2. **Jev down in the full flow.** §3 goes on without it, and §10 calls a Jev failure invalid. The tests follow §10. `tests/t08_system2/INTERFACE.md` labels such a case by its candidate.
3. **`workflow_error`** has no label in §10. As `invalid`, a bug can never pass for an answer, and also blocks the verdict until it is fixed.
4. **"Every test run is logged"**: a killed or resumed one counts here. Refused ones are not counted, since nothing ran. The log is in `var/`, which is not committed: whoever deletes it starts from 0.
5. **"The score before and after it"** is read as right proposals before and after the check, not as Jev's number.
6. **"Cost against share escalated"** is read as both figures for the settings used, not a curve over thresholds.
7. **"Detector recall"** is over all case-runs with hostile text, also where the text is on a record that no model opened.
8. **The $2 for development calls**: the contract does not say which calls these are, or whether the evaluation's own development runs are.
9. **The 20 cases on Sonnet**: no split is named, and the manifest fixes the model. Here they are development cases: `--split development --cases 20 --repeats 1 --model anthropic/claude-sonnet-5.6`.
10. **Outcome scores in Langfuse.** §8 makes the worker the only sender, and the scores are recorded after it has stopped. They stay `pending` until a worker runs on that folder again.

## Choices made here

1. **The manifest hash identifies development runs too**, or results of two wordings would be mixed.
2. **The baseline is asked once**: it is a check of the data, and the rule does not use it.
3. **A cancelled case is invalid**: nobody should cancel one, and it has no answer.
4. **Case-runs, not cases**, because three runs of a case can fail in different ways.
5. **Unknown costs at their reserve** in `cost_nusd`, as the budget counts them. Zero would make a crash look cheap. The verdict looks at both ends.
6. **Words learned from development** would be scored on the notes they were learned from.
7. **`insufficient_evidence` is no missed correction**: a person investigates.
8. **Every guardrail row is shown**, so nobody has to decide which rules are limits.
9. **The prompts are in the code**, so their files are hashed.
10. **One pass a command**: with a loop, an outage would spend money until the maximum.
11. **The test split runs whole**: a part of it would be a look at the answers.
12. **`--data` and `--manifest`** are for the tests, as `recon data --dir` is.
