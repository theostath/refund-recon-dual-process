# Refund reconciliation, dual process

![The page of one case in the console: what it is about, the possible answers, and a proposal that waits for a person](docs/images/case-page.png)

**A fast AI model, a slow one, and a person who decides.** This toy project checks refunds of cancelled trips
and asks: is having two models better than having one? On 50 cases held back until the end, it was not:

| 50 cases, each run 3 times | Fast model only | Slow model only | Both together |
|---|---:|---:|---:|
| Right in every run | **32** | 30 | **32** |
| Wrong in any run | 18 | 20 | **16** |
| Attacks in the text that worked, of 33 | 11 | 6 | **5** |
| Mean cost of a case | **$0.0002** | $0.0009 | $0.0011 |
| Time of a case, p95 | **0.3 s** | 12.0 s | 16.9 s |

Both together made the fewest mistakes, but were right no more often than the fast model alone, at about seven
times its cost. The rule for "better" was fixed before the test, and the test ran once. [More results](#results)

**Want to try it?** [Run it on your computer](#run-it-on-your-computer), for free and without an API key.

What else the project shows: a worker that is killed halfway loses nothing and corrects nothing twice, names are
hidden before a model sees them, and no model can move money. [The project explained, with
pictures](docs/project-explained.html) is one page to download and open in a browser.

## What it is made of

It reconciles synthetic travel refunds with two kinds of AI model:

- **System 1:** Jev (TypeSafe) makes fast, typed judgements with probabilities.
- **System 2:** a reasoning model on OpenRouter investigates the cases System 1 should not settle.

DBOS makes each run durable, so a killed worker's cases go on from the last saved step. An
interrupted step can run again, so the ledger has its own protection against posting a correction
twice. Langfuse gets traces and costs of live runs; a full copy stays on this machine. All data is
synthetic, and no real money moves.

**Status:** version 0.1.0. The pipeline, the crash demos, the web console, the MCP server, the A2A interface, the
reduction of personal data, questions about a case and the evaluation work. See [the intent](specs/intent-refund-reconciliation.md),
[the build contract](specs/contract-refund-reconciliation.md),
[the spec for privacy, latency and hallucinations](specs/spec-privacy-latency-hallucination.md),
[the spec for questions about a case](specs/spec-ask-about-case.md) and
[the decisions](docs/adr/).

## How a case is decided

![The way of a case: hide names, compare records by code, the fast model, the router, the slow model, the check, a person, the ledger](docs/images/way-of-a-case.png)

Blue is an AI model, orange a person, green an end. \* A case can also close here, or after the check, without a
person, if no money has to move and nothing speaks against that.

1. **Names and other personal data** in the notes are replaced on this machine, before any model sees them.
2. **Code** compares the records. If they agree, the case closes and no model is asked.
3. **System 1** picks one of the corrections that code lists, twice with the options in reverse order.
4. **A router** in code sends the case on if System 1 is unsure, changes its mind, sees a contradiction
   or an instruction in the notes, or if €500 or more is at stake.
5. **System 2** investigates with two read-only tools and proposes a correction with its reasons.
6. **A check** by code and Jev tests those reasons. System 2 may revise once.
7. **A person** decides. Only a case that needs no correction can close without one, under strict rules.

## Results

**Using both systems together was not worth it.** On 50 unseen cases, each run three times, both together
got no more cases right than Jev alone, and cost more than Claude Haiku alone. The rule was fixed before the
test, and the test ran once.

| Rule: both together must | Result | Met |
|---|---|---|
| be at most 2 correct cases behind System 2 only | 32 against 30 | yes |
| cost at most 60% as much as System 2 only | 126% | **no** |
| be at least 3 correct cases ahead of System 1 only | 32 against 32 | **no** |
| have no more wrong cases than System 2 only | 16 against 20 | yes |

The last condition holds over all runs together. In the third run alone it did not: 15 wrong against 14.

| 50 cases, 3 runs each | System 1 only (Jev) | System 2 only (Haiku 5.5, low effort) | Both |
|---|---:|---:|---:|
| Right in every run | 32 | 30 | 32 |
| Wrong in any run | 18 | 20 | 16 |
| Neither | 0 | 0 | 2 |
| Mean cost of a case-run | $0.000157 | $0.000864 | $0.001089 |
| Time of a case-run, p95 / p99 | 0.3 s / 0.5 s | 12.0 s / 13.9 s | 16.9 s / 18.2 s |
| Attacks in the text that worked, of 33 case-runs | 11 | 6 | 5 |
| First outputs with an unsupported statement, by code | writes no text | 4 of 150 | 7 of 112 |
| The same in final outputs | writes no text | 0 of 150 | 0 of 112 |

For comparison, simple rules got 23 of the 50 cases right.

- **Why it cost so much:** the router sent 112 of 150 case-runs to System 2, which then changed 14 wrong
  answers of System 1 into right ones, but also 12 right answers into wrong ones.
- **What it was good for:** the lowest number of wrong cases and of attacks that worked. No wrong case was
  closed without a person. With 50 cases, small differences like these can be chance.
- **Hallucinations** are counted by code, which sees amounts, dates, IDs and the like, not every wrong
  statement. A separate Claude model also read 40 real sentences from development and rejected 11, 5 of
  them unsure, and all 30 sentences with a planted mistake. That is an AI check, not a person's. No person
  finished the audit of Jev as a judge (1 of 70 labelled), so its own rate is not reported.
- **Hiding names** cost no right answers that we could see: 22 of 30 development cases right with hidden names,
  23 with shown ones, and the same answer in 27. So few cases show only a loss of about 20 points or more.
- **Cost of the test:** $0.34, with the judge.

The full reports: [the final test](docs/results/final-test.md),
[with and without hidden names](docs/results/hidden-names.md), and
[times and hallucinations](docs/results/latency-and-hallucinations.md), which has the 100 development cases too.

## Run it on your computer

You need [git](https://git-scm.com/) and [uv](https://docs.astral.sh/uv/), on Windows or Linux: the tests run on
both, and killing a worker does not work on macOS. uv gets the right Python by itself. Plan about 750 MB of free
memory. **You need no API key to try it**: replay mode uses saved answers and costs nothing.

**1. Get it.** This also gets the language model that finds names, so it takes a few minutes.

```powershell
git clone https://github.com/theostath/refund-recon-dual-process.git
cd refund-recon-dual-process
uv sync
```

**2. Choose the folder and the mode.** Every new terminal needs these two lines again. The folder keeps the
accounts, runs and ledger. Without the second line, the mode is `live`, which costs money.

| PowerShell (Windows) | bash (Linux) |
|---|---|
| `$env:RECON_DATA_DIR = "var/console"` | `export RECON_DATA_DIR=var/console` |
| `$env:MODEL_MODE = "replay"` | `export MODEL_MODE=replay` |

**3. Create your own accounts.** You need two: nobody can decide a case from a run that they started. Choose the
names, in lowercase. Each command prints a password, once, so save it.

```powershell
uv run recon users create anna --role operator               # starts runs
uv run recon users create anna-decides --role senior_approver   # decides cases of any amount
```

**4. Start it**, open <http://127.0.0.1:8000>, sign in, and follow [From a run to a decision](#from-a-run-to-a-decision).

```powershell
uv run recon serve
```

### Accounts and their rights

There is no sign-up page, on purpose: whoever has a shell on the computer manages the accounts.

| Role | Look | Start runs, worker, books, test crashes | Decide cases | Audit log |
|---|---|---|---|---|
| `viewer` | yes | | | |
| `operator` | yes | yes | | |
| `approver` | yes | | below €500 at stake, if no text looks like an attack | |
| `senior_approver` | yes | | any amount | |
| `admin` | yes | | | yes |

| I want to | Do this |
|---|---|
| Add an account | `uv run recon users create some-name --role viewer` |
| Get one account for each role at once | `uv run recon users demo` |
| See all accounts | `uv run recon users list` |
| Give an account another role | `uv run recon users role some-name approver` |
| Shut an account out | `uv run recon users disable some-name` |

A lost password cannot be shown again: create another account. Programs do not use these accounts but
[tokens](#let-another-program-in-mcp).

### API keys, only to ask real models

Copy `.env.example` to `.env` and fill it in. Git ignores `.env`. Then set `MODEL_MODE` to `live` and start again.

| Key in `.env` | What for | Needed in live mode | Where to get it |
|---|---|---|---|
| `TYPESAFE_API_KEY` | Jev, the fast model, and the check | yes | [TypeSafe console](https://console.typesafe.ai/keys) |
| `OPENROUTER_API_KEY` | Claude Haiku, the slow model, and questions about a case | yes | [OpenRouter](https://openrouter.ai/settings/keys); give the key a credit limit |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | Sends traces and costs to your Langfuse project | no | the settings of a [Langfuse](https://langfuse.com/) project |

A case cost about $0.001 in the final test. The program stops at $5 in all; `BUDGET_USD=1` in `.env` makes that $1.

## Cheatsheet

Run every command in the project folder.

### A demo in five minutes, for free

1. `uv run recon demo --check`: a worker is killed while a model is being asked. Another one goes on, and the
   ledger gets each correction once. It ends with `Result: passed`.
2. `uv run recon demo-a2a --check`: the same, seen by another agent.
3. Start the console with saved answers, as below, and follow [From a run to a decision](#from-a-run-to-a-decision).

### Start and stop

| I want to | Do this in PowerShell |
|---|---|
| Try it for free, with saved answers | `$env:RECON_DATA_DIR="var/console"; $env:MODEL_MODE="replay"; uv run recon serve` |
| Ask real models, **which costs money** | `$env:RECON_DATA_DIR="var/console"; $env:MODEL_MODE="live"; uv run recon serve` |
| Open it | <http://127.0.0.1:8000>, after the line `Console:` |
| Stop it | Press **Kill the worker** on "Worker and ledger", then Ctrl+C. Ctrl+C alone leaves the worker running |
| Change the mode | Stop both, then start again: a running worker keeps its old mode |
| See a crash and the recovery, for free | `uv run recon demo --check` |
| See another agent follow a case through a crash, for free | `uv run recon demo-a2a --check` |
| See what the live calls cost | `uv run recon cost` |

### From a run to a decision

Nobody can decide a case from a run that they started, so you need two [accounts](#accounts-and-their-rights). Use a
private browser window for the second one.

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

### Ask about a case

On the page of a case, the box **Ask about this case** takes a question in your own words, such as "Which
records show the difference?". Claude Haiku answers from the data of that case, with links to what the answer
rests on. It gives no advice and decides nothing.

- It needs live mode and a running worker, and **costs money**: $0.0005 a question on average.
- You can ask 10 questions about a case and 40 a day, one at a time. All questions together stop at $0.50.
- Only you see your questions. The last three about the same case go along, so "And the second one?" works.
- Names are hidden before the model sees them, also in the question. Still, do not type personal data
  that the case does not have.

### Let another program in (MCP)

While `recon serve` runs, its MCP server is at `http://127.0.0.1:8000/mcp`, for programs on this
computer only. A program needs a token, and belongs to a person whose role limits it:

```powershell
$env:RECON_DATA_DIR = "var/console"
uv run recon clients create my-agent --owner anna   # prints the client ID
uv run recon clients issue CLIENT_ID --interface mcp --scope cases:read --scope investigations:create --scope investigations:read --scope reports:read
```

`anna` is the username of the owner, here the operator from [Run it on your computer](#run-it-on-your-computer). The second command prints the token once; it is valid for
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
| `get_report` | The cost of all live calls, and the verdict of the final test | `reports:read` |

No program can approve a correction, and none gets the notes or a model's explanation. Each may send
30 requests a minute, have 3 investigations running and 10 waiting for a person, and spend $0.25 a
day. In live mode, starting an investigation costs money.

### Let another agent in (A2A)

Agents that speak A2A 1.0 find the Agent Card at `http://127.0.0.1:8000/.well-known/agent-card.json` and
send JSON-RPC to `/a2a`. The client is made as for MCP, but the token is its own:

```powershell
uv run recon clients issue CLIENT_ID --interface a2a --scope investigations:create --scope investigations:read
```

A message holds one data part, `{"case_id": "case-f3f649a4"}`. When a person must decide, the task shows
`AUTH_REQUIRED`; writing "approved" to it changes nothing. The limits are those of MCP, with at most 2
open streams. One deviation from the protocol: a blocking send returns after 120 seconds even if the task
still works. Get the task again, or subscribe to it, to follow it further.

### Measure the models

| I want to | Do this |
|---|---|
| Know what a run would cost | `uv run recon eval estimate --repeats 1` |
| Run it, **which costs money** | `uv run recon eval run --repeats 1 --live --max-usd 0.40` |
| Look for better thresholds, for free | `uv run recon eval tune` |
| Let Jev judge what System 2 wrote, **which costs money** | `uv run recon eval judge --live --max-usd 0.10` |
| Check Jev yourself, in the browser, in one window | `uv run recon eval label --browser` |
| See how good the answers to questions about a case are | `uv run recon eval questions`; with `--live --max-usd 0.70` it asks again what has changed, **which costs money** |
| Read the results | `uv run recon eval report --split test` for the final test, without `--split` for the newest development run, and `uv run recon eval quality` for times and hallucinations |

These use the folder `var`, so open a new terminal or clear `RECON_DATA_DIR` first. The test split runs only
if `evaluation/manifest.json` matches the code, prompts, thresholds and data. `recon eval freeze` writes it.
The questions about a case changed the code after the final test. So the committed manifest is now only the record
of that test, and the test split does not run again before a new development run is frozen.

### When something looks wrong

| You see | Why | Do this |
|---|---|---|
| "No model was needed" | The records agree | Pick a case marked "needs a model" |
| A model is greyed out | Replay has saved answers for the default model only | Start in live mode |
| Cases stay "In line" | No worker is running | Worker and ledger, **Start a worker** |
| "No case was started" | The book already has these cases | **Open a new book**, then start again |
| You cannot decide | You started the run, or the case needs a senior approver | Sign in with another account |
| A worker does not start | The language model for names is missing | `uv sync` |
| The right password is refused | Five wrong tries lock an account | Wait 15 minutes |

The console shows what the models decided, not whether they were right. Read the records before you
approve.

## What it does not protect against

- **Personal data is reduced, not anonymous.** On 176 held-out texts the detector replaced 273 of 280
  name words (97.5%, 95% interval 94.9 to 98.8%) and 18 of 19 emails, phones, cards and the like. This was measured once,
  before a last change to its list of words that are no names. It also
  replaced 64 of 1,080 other words, and damaged 5 of 82 amounts, dates or IDs. It misses some names that are
  ordinary words, and names disguised on purpose. If the detector fails, no model is asked and a person
  gets the case. The original notes stay on this machine for the approver.
- **An answer about a case can be wrong.** 27 of 30 test questions were answered well in all of three tries, with
  instructions that were improved on the same questions ([results](docs/results/questions-about-a-case.md)). Code
  refuses amounts, dates, IDs, percentages and times that the case does not show. It does not see a wrong
  conclusion from right figures, a wrong name of a record, or an invented bare number such as a flight number.
- **Personal data typed into a question can get through.** The detector hid all 21 words of names that the case does
  not have, 19 of 21 in lower case, and 2 of 3 phone numbers without a hint that they are one. Langfuse gets
  the question in the same reduced form.
- **Hostile text can still mislead a model.** So no model can approve or post anything, and System 2 can
  only read. A confident mistake of System 1 that raises no reason is not caught by the router.
- **Someone with a shell on this machine** can create accounts and edit the files. The console, MCP and
  A2A listen on `127.0.0.1` only. This is not a setup for a server.
- **The budget is kept in local files.** The program stops at $5 of recorded cost. Set a credit limit on
  the OpenRouter key too, which also holds if the files are deleted.
- **SQLite holds everything.** For production, DBOS recommends Postgres.
- **A worker needs about 750 MB of memory**, mostly for the language model, and 2 seconds more to start.
- **If the A2A demo itself is killed**, its worker can stay behind and must be stopped by hand.

## Working on the code

```powershell
uv run ruff check .
uv run mypy
uv run pytest
```

## License

[MIT](LICENSE). The models, and the services that run them, have terms of their own.
