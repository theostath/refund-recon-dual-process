# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

`README.md` says what the project is, how to operate it and what it does not protect against. This file has
what you need to change it.

## Commands

```bash
uv sync                                                   # also installs the spaCy model that finds names
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run pytest tests/t03_facts                             # one folder
uv run pytest tests/t12_console/test_words.py -k problem  # some tests
uv run recon demo --check                                 # kill and recover a worker, from saved answers
```

- The whole suite takes more than 15 minutes. Run the four parts of `.github/workflows/ci.yml` side by side,
  at most two at a time: many tests start real worker processes, and each loads about 750 MB.
- On Windows set `PYTHONUTF8=1`.
- Work on a data folder of your own: set `RECON_DATA_DIR`. The default `var/` holds the real accounts, the
  spending record and the paid evaluation, which cannot be made again for free.

## What costs money

`recon serve` or `recon worker` with `MODEL_MODE=live`, and any `recon eval … --live`, call paid providers.
Get the user's approval of a maximum first; without `--live`, `recon eval` prints an estimate. Tests, `recon demo` and
`MODEL_MODE=replay` are free. `recon.models` is the only module that calls a provider: it reserves the most
that a call can cost before it sends it, so keep every call behind it.

## Architecture

Two processes share a data folder of SQLite files, and neither calls the other:

- **The console** (`console/`, with MCP and A2A from `interfaces/` in the same process) writes what people
  and programs ask for to `application.sqlite`. It never asks a model.
- **The worker** (`worker.py`, one for a data folder) queues those rows as DBOS workflows and is the only
  one that asks models about cases. DBOS keeps its checkpoints in a second database.

A case goes through pure modules that `workflows.py` puts together as steps: `privacy` (names become
placeholders) → `facts` (code compares the records) → `system1` → `router` → `system2` → `check` → a person →
the ledger in `store.py`. The rules live in the pure modules, the order in `workflows.py`, and each change to a
case in `store.py`.

What holds this together, over several files:

- **A step can run twice.** A crash repeats the last open step. So a finished model call is looked up by
  workflow, purpose and request hash before it is made again, and the ledger refuses a second entry.
- **Models see reduced cases only.** The names behind the placeholders stay in `application.sqlite` and are
  put back for people. DBOS saves arguments, results and errors of steps, so names stay out of all three.
- **Models propose; code and people decide.** Text from notes and from models is untrusted: its keys start
  with `untrusted_`, and nothing in it can approve, post or widen a permission.
- **One service layer.** Starting, cancelling and deciding go through `service.py` for the console, MCP and
  A2A, with the rules of `permissions.py`.
- **`outbox.py` is the only way to Langfuse**, and it gets spans that `telemetry.py` has cleaned.

The console page is plain JavaScript modules without a build step. `about.js`, `asking.js`, `choice.js` and
`words.js` touch no document, so tests run them in Node; look at everything else in a browser, at 1100 and 390 px.

## Where the behaviour is written down

- `specs/contract-refund-reconciliation.md` is the contract that docstrings mean by "section 3". `D-15` and
  the like are decisions in the spec of that feature, in `specs/`.
- `tests/<folder>/INTERFACE.md` gives the exact names and behaviour that the tests of that folder check.
- `docs/adr/` has the architecture decisions.

## Before you change these

- **A prompt or request of System 1, System 2 or the check:** saved answers are found by the hash of the request,
  so a changed byte leaves `tests/recordings` and the demo without answers. Recording them again costs money.
- **Anything in the frozen evaluation:** `evaluation/manifest.json` describes the code that the final test ran
  on. The test split ran once and stays unseen: work with `data/cases/development.jsonl`.
- **The prompt of the questions about a case** (`questions.py`): measure it with `recon eval questions`.
- **A new test folder:** add it to a part in `ci.yml`, or `tests/t01_scaffold/test_ci_parts.py` fails. Pytest
  runs in `importlib` mode, so a folder's `conftest.py` puts its shared modules on the path.
- **Tests come first, in a commit of their own**, and the commit that implements them touches no test.
