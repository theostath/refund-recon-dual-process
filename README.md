# Refund reconciliation, dual process

A toy project that reconciles synthetic travel refunds with two kinds of AI model:

- **System 1:** Jev (TypeSafe) makes fast, typed judgements with probabilities.
- **System 2:** a reasoning model on OpenRouter investigates the cases System 1 should not settle.

DBOS makes each run durable, so a killed worker's cases go on from the last saved step. An
interrupted step can run again, so the ledger has its own protection against posting a correction
twice. Langfuse gets traces and costs of live runs; a full copy stays on this machine. All data is
synthetic, and no real money moves.

**Status:** the pipeline, the crash demo, the web console and the MCP server work. Still to come: the
"ask about this case" box, access for other agents over A2A, the evaluation, and the full
documentation. See [the intent](specs/intent-refund-reconciliation.md) and
[the build contract](specs/contract-refund-reconciliation.md).

## Cheatsheet

You need [uv](https://docs.astral.sh/uv/). Run every command in the project folder.

### Set up, once

```powershell
uv sync
$env:RECON_DATA_DIR = "var/console"   # where runs, accounts and the ledger are kept
uv run recon users demo               # one account per role; the passwords are shown once
```

Live mode also needs keys: copy `.env.example` to `.env` and fill it in. Git ignores `.env`.

### Start and stop

| I want to | Do this in PowerShell |
|---|---|
| Try it for free, with saved answers | `$env:RECON_DATA_DIR="var/console"; $env:MODEL_MODE="replay"; uv run recon serve` |
| Ask real models, **which costs money** | `$env:RECON_DATA_DIR="var/console"; $env:MODEL_MODE="live"; uv run recon serve` |
| Open it | <http://127.0.0.1:8000>, after the line `Console:` |
| Stop it | Press **Kill the worker** on "Worker and ledger", then Ctrl+C. Ctrl+C alone leaves the worker running |
| Change the mode | Stop both, then start again: a running worker keeps its old mode |
| See a crash and the recovery, for free | `uv run recon demo --check` |
| Add an account | `uv run recon users create some-name --role viewer`, with the name in lowercase |

### Who can do what

| Role | Look | Start runs, worker, books, test crashes | Decide cases | Audit log |
|---|---|---|---|---|
| `viewer` | yes | | | |
| `operator` | yes | yes | | |
| `approver` | yes | | below €500 at stake, if no text looks like an attack | |
| `senior_approver` | yes | | any amount | |
| `admin` | yes | | | yes |

Nobody can decide a case from a run that they started, so you need two accounts. Use a private
browser window for the second one.

### From a run to a decision

1. As the operator, open **Start a run**, choose **Only some** and tick `case-f3f649a4`. Cases marked
   "records agree" are closed by code, and no model is asked about them.
2. Press **Start**. If the case is left out, press **Open a new book** on "Worker and ledger" and
   start again: one ledger book takes one correction for each case.
3. As the senior approver, open **Waiting** and click the case.
4. Read the page from the top: what the case is about, what the notes say, the possible answers.
   Below that are the proposal and the buttons.
5. **Approve** carries it out, **Reject** closes the case without a correction, and **Choose another
   correction** lets you pick a different answer. None of them can be undone.

### The pages

| Page | What it answers |
|---|---|
| Results | What happened in the newest run, was money moved, what waits, what did it cost |
| Waiting | Which cases of all runs need a decision |
| A case | What it is about, what is proposed and why, the check, the timeline, every call to a model |
| All runs | Older runs, with their model and cost |
| Start a run | Which cases, which System 2 model, how much effort |
| Worker and ledger | The worker, test crashes, the ledger book, the budget, recorded steps |
| Audit log | Who did what (`admin` only) |

### Let another program in (MCP)

While `recon serve` runs, its MCP server is at `http://127.0.0.1:8000/mcp`, for programs on this
computer only. A program needs a token, and belongs to a person whose role limits it:

```powershell
$env:RECON_DATA_DIR = "var/console"
uv run recon clients create my-agent --owner demo-operator   # prints the client ID
uv run recon clients issue CLIENT_ID --interface mcp --scope cases:read --scope investigations:create --scope investigations:read --scope reports:read
```

`demo-operator` is the username of the owner, here the one that `recon users demo` made. The second command prints the token once; it is valid for
30 days. Programs that can only sign in with OAuth cannot connect. To connect Claude Code, for example,
and to take the access away again:

```powershell
claude mcp add --transport http refunds http://127.0.0.1:8000/mcp --header "Authorization: Bearer TOKEN"
uv run recon clients revoke CLIENT_ID
```

| Tool | What it does | Scope |
|---|---|---|
| `list_cases` | The cases, and whether each can be started | `cases:read` |
| `get_case` | What code found in the records of a case | `cases:read` |
| `start_investigation` | Starts a case and gives a handle at once | `investigations:create` |
| `get_investigation` | Where it stands, the proposal and the cost | `investigations:read` |
| `cancel_investigation` | Stops an investigation that this program started | `investigations:create` |
| `get_report` | The cost of all live calls | `reports:read` |

No program can approve a correction, and none gets the notes or a model's explanation. Each may send
30 requests a minute, have 3 investigations running and 10 waiting for a person, and spend $0.25 a
day. In live mode, starting an investigation costs money.

### When something looks wrong

| You see | Why | Do this |
|---|---|---|
| "No model was needed" | The records agree | Pick a case marked "needs a model" |
| A model is greyed out | Replay has saved answers for the default model only | Start in live mode |
| Cases stay "In line" | No worker is running | Worker and ledger, **Start a worker** |
| "No case was started" | The book already has these cases | **Open a new book**, then start again |
| You cannot decide | You started the run, or the case needs a senior approver | Sign in with another account |
| The right password is refused | Five wrong tries lock an account | Wait 15 minutes |

The console shows what the models decided, not whether they were right. Read the records before you
approve.

### Working on the code

```powershell
uv run ruff check .
uv run mypy
uv run pytest
```
