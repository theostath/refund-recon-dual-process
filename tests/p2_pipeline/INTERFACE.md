# P2 interface

What the P2 tests assume. `D-n`, `A-n` and `AC-Pn` are in
`specs/spec-privacy-latency-hallucination.md`. **[C]** marks a choice made here because the spec leaves it
open. Where the spec could be read in two ways, the reading that leaks least was taken.

## Snapshot (`recon.config`)

`RunSnapshot.reduce_personal_data: bool = False`. `Settings.snapshot()` gives `True`, and no setting or
variable of the environment changes that.

## Table `reductions` (`recon.store`)

`store.reductions`, made by `init_db`, one row for each run and case that `examine` has seen, also for a
clear match and a case over a limit **[C]**:

| Column | |
| --- | --- |
| `run_id`, `case_id` | the primary key |
| `reduced_case` | JSON: `RefundCase.model_dump(mode="json")` of the reduced case |
| `names` | JSON: `Reduced.names`, each placeholder to what it stands for |
| `created_at` | milliseconds, as in the other tables |

`names` is the only column of the three databases that has a name of a new case.

## Worker (`recon.worker`)

`run_worker(settings, *, detector: Detector | None = None, ...)`. `None` loads the real one with
`load_detector()` **[C]**, so scripts of workers that pass nothing go on working. It is loaded before the
lock and before any file is made. `DetectorFailed` passes through; `recon worker` prints
`recon: the detector of personal data failed` and ends with 1.

**A trap on Windows, seen here:** `demo.py` starts its worker with a thread that reads standard input.
If numpy is loaded while that thread waits, the process hangs for ever. `_WORKER_PROGRAM` must import
`spacy` before it starts the thread, as it does with `recon.worker`.

`_examine` does, in one transaction: `check_input` on the original, `reduce_case`, facts, the row in
`reductions`. A failing detector stops every case, clear matches too **[C]**: a `workflow_error`, no
attempt, no row in `reductions`, and `cases.error` is `DetectorFailed: the detector of personal data
failed`.

`system2.start` takes the case as it is. It still refuses a handoff that does not fit the case.

## Old work (D-23)

What DBOS 3.9.0 does by itself, seen with `old_state/` and the program that wrote it: at launch it puts
each `PENDING` workflow back in its queue and runs it from its last saved step, with the names in that
step; it runs the `ENQUEUED` ones too. All four open cases were sent to the models with names, and every
`pending` span to Langfuse. `sending` became `uncertain`. `DBOSClient.cancel_workflows` works before
`DBOS.launch`; a cancelled workflow stays `CANCELLED` and is never run again, also after another restart.
A start that DBOS does not know yet (`workflow_queued_at` is null) has nothing to cancel, but
`submit_forgotten` would queue it. The rows of the cancelled workflows stay in `dbos.sqlite` and
`datasource_outputs`, with names, on this disk.

A run is **old** if its snapshot has no `reduce_personal_data`, or has `false` and is anything but an
evaluation of the development split **[C]**. D-23 says "no true", but then the worker would stop the very
evaluation that D-11 allows. For old runs, before the sender recovers and before `DBOS.launch`:

- each `queued` or `investigating` case: its workflow is cancelled if DBOS has it, and a person gets it
  as `workflow_error`, without a proposal, with some fixed text in `cases.error`;
- each `pending` or `sending` span with the `run_id` of an old run becomes `failed`, whatever the state of
  its case **[C]**. Spans of DBOS itself have no `run_id` and no text;
- cases in review and decisions are left alone. A decision under way is posted once.

A second start changes nothing more.

`old_state/` has the databases as SQL. `p2_build_old_state.py` made them with the last program before P2.

## People (D-9)

`GET /api/runs/{run}/cases/{case}` has names in every text of `proposal` and `check`; placeholders without
a name stay. `refund_case` is the original, as before. Markup stays text in the JSON. MCP and A2A never
use `restore`. The demo's terminal has names in `Explanation`. A case of an old run is shown as saved.

## Prompts (D-10, A-7)

The questions of System 1, those of the check, and the instructions of System 2 name `PERSON_1`,
`EMAIL_1`, `PHONE_1`, `CARD_1` and `IBAN_1`, call them placeholders, say that each can also stand for a
place or a company, and have the words "no evidence" **[C]**.

## Evaluation

- `recon eval run --no-reduction` **[C]**, also with `estimate`; exit code 2 with the test split and with
  every other action. It sets `reduce_personal_data` to false in the snapshot.
- `evaluation_live.approve` raises `EvaluationError` with "personal data" in it for a test request whose
  snapshot is not true, before it looks at the manifest. `Service.start_evaluation` raises `ValueError`
  with "development" in it for such a snapshot with any other split, and saves nothing **[C]**.
- The real detector is loaded before the locks and before any call. Without it: exit code 1 and
  `recon: the detector of personal data failed`.
- `evaluation_live.ask_notes_only(models, call, *, reduced: Reduced)` asks the baseline about
  `reduced.case` **[C]**. The baseline gets a reduced case even with `--no-reduction` **[C]** (D-24).
- `tune` and `freeze` take the newest development evaluation whose snapshots are true.
- `build_manifest(snapshot, *, data_dir, source_dir, lock_file=<the repository's uv.lock>)`. D-25 adds to
  the group `sources` **[C]**, so the groups stay as they are: `uv.lock` (hashed as the other files are,
  so CRLF is LF), `spacy` and `en_core_web_lg` (the versions of the installed packages).

## The tests

The fake models are echoes: a name that gets out once is in their answers, the spans and the databases
too. `leaks()` looks at every value of the three databases (pickles, base64, escapes), every request, all
that Langfuse got and all that was printed. The first worker in `test_pipeline.py` has the real language
model; the second one finds nobody, so a case that is reduced again after the kill gives itself away.
