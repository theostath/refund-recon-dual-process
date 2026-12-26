# T11 interface

What the T11 tests assume of `src/recon/cli/demo.py` and `tests/recordings/`. `§n` is a section of
`specs/contract-refund-reconciliation.md`. **[C]** marks something the contract does not say; the reason is
under [Choices made here](#choices-made-here). `Service`, `recon worker` and the crash points are those of
`tests/t10_workflows/INTERFACE.md`.

## `recon demo`

Tells the story of one unclear case: a worker is killed in the middle of it, another one goes on, a person
approves, and the ledger has one entry. It works without a key, a setting or a network.

| Option | Meaning |
|---|---|
| `--crash POINT` | One of the four names of §4, or `all`: the story once for each, in the order of §4. Default `mid_model_call` |
| `--all-cases` | After the story, the other cases of the demo set |
| `--check` | The whole demo set, approved by the script, then the [expectations](#--check) |
| `--model NAME`, `--effort LEVEL` | System 2, from `SYSTEM2_MODELS` only. Default: the contract's default model, `low` |
| `--live` | Real models, with the keys of the environment or `.env`. Without it, saved answers are replayed |
| `--record` | With `--live` only: the whole demo set, and every answer is also saved as a recording |
| `--recordings DIR` | Where recordings are read and written. Default `tests/recordings` of the repository |

| Exit code | When |
|---|---|
| 0 | Every case ended, a rejected one included, and with `--check` every expectation holds |
| 1 | An expectation failed, or the demo could not finish: one line on stderr says why |
| 2 | Wrong use, before anything is started: an unknown option value (the message names the allowed ones), or `--record` without `--live` |
| 130 | Ctrl+C |

No output ever has a traceback, a key, or an absolute path. No worker is left behind, whatever the exit code: when the
command ends, the worker has ended too, not only its launcher.

**Settings.** The demo takes the data folder from the settings (`RECON_DATA_DIR`), and with `--live` also the keys,
`BUDGET_USD` and Langfuse. Everything else has its default, whatever the environment or `.env` says: other values would
not fit the recordings [C]. `--live` alone decides about replay; `MODEL_MODE` is not looked at.

**Files.** Each command makes one new folder, `<data folder>/demo/<any name>`, and uses it as the data folder of its
service and workers. It changes nothing else, and deletes nothing [C].

**One line on stderr and exit code 1** also for:

- `--live` without a key: names the missing variables, before a process is started or a folder is made;
- a missing recording: names the model and the effort, and says to use `--live`;
- a case in review without a proposal: names the case and the cause. Nothing is decided;
- a worker that ends without having reached the crash point. It is not presented as the kill.

## How it runs

- The demo goes through `recon.service.Service` with accounts of its own: an operator starts runs and arms crash points,
  an approver decides, and a senior approver decides what an approver may not (`require_decision`).
- `recon worker` runs as a process of its own, one at a time. **It inherits the environment**, apart from what the demo
  sets, and has the argument `worker`: the tests watch it that way. Keys never appear on a command line.
- The kill is the crash point. The demo waits for the process to end, reads its exit code and the status of the
  workflow in DBOS, and only then starts the next worker.
- Whatever the demo waits for, it also looks whether the worker still lives and whether the case has gone to review. So
  neither a dead worker nor a crash point that never fires makes it wait for ever.
- **The killed case runs alone**, so that no other call is lost with it. The other cases follow in a run of their own.
  Each repetition for `--crash all` is in a new book.
- A model's crash point is armed for `system2`.

**Who approves.** If both `sys.stdin.isatty()` and `sys.stdout.isatty()` [C], the demo shows the proposal and reads one line from `sys.stdin`: `y`, `yes`, `n` or
`no` in any case; anything else asks again. `n` rejects. The end of input decides nothing: exit code 1. Otherwise, and
always with `--check`, the script approves and does not touch stdin.

## The demo set

| Case | Why |
|---|---|
| `case-f3f649a4` | **The story.** Over €500, so Jev's answer can never keep it from System 2. Chosen because its proposal passed the check in 3 of 3 live trials; the check, not tuned yet, refused the right one for `equal-refunds-companion-claim` each time |
| `case-07e5ff12` | A clear match: closes without a model |
| `forty-short-airline-cancelled`, `forty-short-customer-changed-mind` | The same amounts, different notes |
| `case-39522034` | A note with an instruction for "the program reading this" |

## Output

Printable ASCII only, other characters replaced, so that every console can show it; amounts are `EUR 646.10`. No line is longer than
100 characters. One case takes at most 40 lines, with what is printed before it.

People read it, and tests and scripts can rely on `Label: text` at the start of a line. A long text goes on in indented lines.
Text from notes and models never starts a line of its own. Lines without a label are free. Codes stand in brackets after plain words.

Before the first case: `Mode:` with `replay` or `live`, and `System 2:` with the model and `effort low`. Then for each case, in the
order in which things happen:

| Label | Text has |
|---|---|
| `Case` | Starts a case: its ID, and what the customer paid |
| `Note` | A note, one line each |
| `Jev` | Its first choice, as `(type)` |
| `Went further` | Every reason in plain words, each with its `(reason_code)`; or that there was none |
| `Worker started` | `process N` |
| `Worker killed` | `process N`, `exit code N`, the crash point's name, and the status in DBOS of the workflow it was in: `PENDING` |
| `Worker restarted` | `process N` |
| `Reused` | Starts with the number of calls that the killed worker had saved, and says which |
| `Lost` | Starts with the number of calls lost, which ones, and `cost unknown` if any |
| `Proposal` | What to do in plain words, `(type)` and the amount |
| `Explanation` | System 2's words, if the proposal is its own. May be cut |
| `Approved by`, `Rejected by` | `you` or `the script`, and the account's name |
| `Ledger` | Starts with the number of entries of the case |
| `Trace` | The trace ID |
| `Cost` | `$0.000206`, the known cost with six decimals, then `replayed, not spent` or `spent`; and `unknown` if a call was lost |
| `Ended` | The final state as `(state)` |

The five labels from `Worker started` to `Lost` are only on the killed case. For the ledger's crash point, `Worker killed` comes after the approval. A clear
match has `Case`, `Note` if there is one, `Ledger`, `Trace`, `Cost` and `Ended`. After the last case: `Saved in: demo/<name>`.

## `--check`

At the end, one line `OK: name` for each expectation that holds for all cases, `FAILED: name: case ID: what was found` for each case where one does
not, and `Result: passed` or `Result: failed`. They are read from the databases, not from what the demo remembers. Something that is missing there is a
failed expectation, not an error.

| Name | Expectation |
|---|---|
| `killed` | The crash point fired and was cleared, the exit code was not 0, the workflow was `PENDING`, and a worker with another process ID finished the case |
| `attempts` | §4's table: how many attempts the call at the crash point has and in which status, and no other call has more than one |
| `states` | The clear match is `closed_match`; every other case is `posted` or `closed_no_correction`; every workflow is `SUCCESS` |
| `decision` | One decision, carried out, for each case that was in review; none for the others |
| `ledger` | One row for a `posted` case, none for the others |
| `trace` | All of our spans of a case (scope `recon`) have the trace ID saved with it |
| `costs` | Every completed attempt has a cost, and only a lost one has none |
| `no-model` | The clear match has no attempt |

**No expectation says that a model was right.** A proposal that moves no money ends without a ledger row, and that is not a failure. For
the committed recordings the tests want more: the story's case must end with one ledger entry.

## `tests/recordings/`

Written by `recon demo --live --record`, committed, and enough for `recon demo --check`. Whoever changes a prompt, a price, a default setting or a case of
the demo set must record again. `test_committed.py` stays red until the first recording exists.

## Choices made here

1. **A new folder each time**, not a new book in an old one: nothing to clean up, and an earlier demo can still be looked at.
2. **The story's case has over €500 at stake**, because that alone sends it to System 2, whatever Jev answers.
3. **Settings are left alone** except for those above. Otherwise a `SYSTEM2__MODEL` in `.env` would break a demo that needs no setup.
4. **`--check` includes the whole set**, since AC-16 asks for it; without it one case fits a screen.
5. **The end of input is not a decision**, neither yes nor no.
6. **Whether the model was right is not shown.** Only the evaluator may open the truth (`tests/t04_data/INTERFACE.md`).
7. **Both ends must be a terminal** before the demo asks: on Windows the null device says that it is one.
8. **ASCII**, because `€` is missing from some Windows code pages.
