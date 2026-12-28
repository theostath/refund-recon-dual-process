# P3 interface

What the P3 tests assume of latency: `src/recon/models.py`, `store.py`, `evaluation_quality.py` (new), `evaluation_base.py` and
`cli/eval.py`. `D-n` and `A-n` are in `specs/spec-privacy-latency-hallucination.md`. **[C]** marks something the spec does not say; the
reason is under [Choices made here](#choices-made-here). P4 adds its own sections to the same module, command and report.

## Saving the time of a call

```python
# recon.store
call_times = Table("call_times",
    attempt_id TEXT PRIMARY KEY,   # attempts.id
    elapsed_ms INTEGER NOT NULL,   # rounded, not cut off
    outcome    TEXT NOT NULL)
```

Any further column must be nullable. `init_db` adds the table to an existing database. Nothing is filled in for old calls.

- `ModelAccess` measures with the `monotonic` it is given: from handing the request to the SDK until its answer or error is there, body included.
  Waits for the database, the limits, the reserve, the crash points and saving the answer are not in it.
- **One row for each live request that ended**, so a retry has its own. No row: a replayed call, a saved answer that is used again, and a
  call whose process was killed at any time before its answer was saved.
- **The row is written in a transaction of its own, after the attempt's end is committed** [C]. Whatever goes wrong there is ignored: the answer or the
  error of the call, its attempt row, its cost and the pause of the provider are the same as without it. It waits 1 s at most for
  another writer, with `write_session(engine, wait_ms=...)`, which then sets the usual wait again.

| `outcome` [C] | When |
|---|---|
| `answered` | the attempt is `completed`, also if `InvalidOutput` follows |
| `timeout` | `CallTooSlow`, or any timeout of the HTTP library, whatever the clock says |
| `http_error` | a status that is not 2xx |
| `broken_answer` | a 2xx status, but no usable response, also if an error with its own code is inside. For such a body the TypeSafe SDK raises a `TypeSafeAPIError` too, with status 200 |
| `no_answer` | anything else: no connection, or it broke |

## `recon.evaluation_quality`

```python
def figures(answered_ms: Sequence[int], *, timeouts: int = 0, limit_ms: int = 60_000) -> dict[str, Figure | None]
def build_quality(session: Session) -> dict[str, Any]     # only reads; EvaluationError if there is nothing to show
def to_markdown(quality: Mapping[str, Any]) -> str
```

`Figure` is `{"ms": int, "or_more": bool}`. The module is not frozen: its name is in `_NOT_FROZEN` of `evaluation_base.py`, and no other
file leaves or enters the manifest because of P3 [C].

### `figures`

`answered_ms` is in any order. Each timeout ranks above every answered call, as `{"ms": limit_ms, "or_more": true}`. With `n` calls, timeouts included:

| Key | Value |
|---|---|
| `p50`, `p95`, `p99` | nearest rank: number ⌈n·p/100⌉ from the fastest. `p95` is null under 20 calls, `p99` under 100 |
| `p95_upper`, `p99_upper` | number k, the least for which P(Binomial(n, p/100) ≤ k − 1) ≥ 95%. Null if there is none: under 59 and 299 calls |
| `slowest` | the last one |

All are null for no calls.

### `build_quality`

A dict that JSON can hold. `latency` is a list with one entry for each **evaluation**: a split and a manifest hash, so that runs with
different prompts, models or settings are never pooled (D-26). Its arms and repeats are. The evaluation whose newest run is the newest comes first [C].
Other keys are P4's. Only runs of kind `evaluation` count, and only live calls. An evaluation without a live call is left out.

| Key of an entry | Value |
|---|---|
| `split`, `manifest_hash`, `model`, `effort` | which evaluation; System 2's model and effort |
| `runs` | how many runs are pooled |
| `limit_ms` | `call_timeout_seconds` of its snapshot |
| `calls` | one for each model and purpose, sorted by these |
| `cases` | one for each arm that ran, in the usual order |

Both kinds of row have the six keys of `figures`, and:

| Key | In `calls` | In `cases` |
|---|---|---|
| | `model`, `purpose` | `arm` |
| `calls` / `case_runs` | ranked calls: answered or timed out | ranked case-runs |
| `cases` | different cases among the ranked ones | the same |
| `at_once` | the most calls of the row that were in progress together, by `started_at` and `finished_at` of the attempts; one that ends when another starts is not with it [C]. Calls without an end are left out | the same for ranked case-runs, from the start of the first call to the end of the last |
| not ranked | `failures`: `http_error`, `broken_answer`, `no_answer`, zeros included; `interrupted`: `started`, without a time; `without_time`: ended, without a time | `invalid`, `unfinished`; `without_time`: ended and valid, but a call has no time, or nothing was asked |
| `timeouts` | how many of `calls` timed out | |

- **The time of a case-run** is the sum of `elapsed_ms` of all its calls, whatever their outcome. A timeout counts as long as it was waited for, so `or_more` is
  never true here [C].
- **Invalid case-runs are not ranked** [C], but counted, also if the case ran again. Their calls are in `calls` like all others. Invalid and unfinished are those of T15.
- **A question of the notes-only baseline** has no run. It belongs to the evaluation of its manifest in the split in which its case ran.
  If the arms of development ran other cases only, it is left out until an arm has run its case; if they ran none at all, it is development's.
- **Calls with purpose `judge`** are never part of a case-run's time, even with a run ID. P4 decides where they are shown; no other row may change because of them.
- A database without the table `call_times` is read as it is: every ended call has no time.

### `to_markdown`

Each evaluation has a `## ` heading that names the split. Before its tables come the manifest hash, the model, `<effort> effort` and `Runs pooled: N.`
Somewhere the text says "95% confidence", and what that takes for granted: independent calls. Then two tables, with these columns in any order:

- `Model and purpose` (`jev-1.16.0, system1`): `Calls`, `Cases`, `At once`, `p50`, `p95`, `p95 upper bound`, `p99`, `p99 upper bound`, `Slowest`, `Timed out`,
  `HTTP errors`, `Broken answers`, `No answer`, `Interrupted`, `No time saved`
- `Arm` (`ARM_NAMES`): `Case-runs`, `Cases`, `At once`, the six figures, `Invalid`, `Unfinished`, `No time saved`

A time is `1.234 s`, or `60 s or more` with the limit in seconds. A null is `too few` for p95 and p99, `no upper bound` for the bounds, and `-` for p50 and the slowest.

## `recon eval quality [--json] [--out FILE]`

- It shows every evaluation of both splits in `<RECON_DATA_DIR>/evaluation`. It needs no key, manifest or data folder, and works with `MODEL_MODE=replay`. It writes nothing to the
  database, not even a missing table. `--json` and `--out` work as for `report`; `--live` gives exit code 2.
- Without a database, or without a live call of an evaluation: exit code 1, nothing on stdout, and one line `recon: …` on stderr. No folder or file is made. A database that cannot be read, or a
  file that cannot be written, gives the same.
- No output has a key, note, explanation, error text, case, record or run ID, or path.

## `recon eval report` (A-6)

The JSON has `data_compared`: true or false for the test split, null for development [C]. If it is false, the Markdown says that the data "could not be compared"
before the heading `## Verdict`. `recon.evaluate.to_markdown` also takes a report without the key, and then says nothing. The line on stderr stays as T15 has it.

## Choices made here

1. **A transaction of its own**: a full disk makes SQLite roll back the whole transaction, and a paid answer must not go with it. A process that dies between the two leaves a call with "no time saved".
2. **The outcome is saved**, because an attempt has only the text of its error.
3. **One entry for each evaluation**: a manifest hash covers prompts, settings and sources, so nobody has to judge which runs are alike. Mistral, GPT and Sonnet are evaluations of their own by it.
4. **`at_once` is measured**, not read from a constant that can change between runs. The times of the attempts include our database, so it can be a little too high.
5. **A timeout in a case-run is no "or more"**: the case waited exactly that long, and no longer.
6. **Invalid case-runs have no latency**: they ended without an answer and run again. Leaving them out hides nothing, since their timeouts and failures are in `calls`, and their number is beside the percentiles.
7. **A case-run with an unknown call has no sum**: any number would be too low.
8. **The module is not frozen**: it only reads what was measured. If P4 puts the judge's wording there, that wording is not frozen either.
9. **`data_compared` is null for development**, where nothing is compared, so that false always means a warning.
10. **`--split` and the other options of `run` have no effect on `quality`**, as they have none on `report` today.
