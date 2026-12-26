# Review: refund reconciliation spec

Panel of three independent judges on spec v2 (commit `3114efd`), 2026-12-26. All three judged it
not ready to build. J1 concentrated on durability and money, J2 on the AI design and evaluation,
J3 on telemetry, the console and buildability. "Fixed" points to *Build contract v3* in the spec.

| # | Severity | Judges | Finding | What was done |
|---|---|---|---|---|
| R-1 | Blocker | J1 J2 J3 | AC-5 forbids repeating a call that one crash point must repeat | Fixed: V-1, crash table, AC-5 |
| R-2 | Blocker | J2, J1 (Major) | "Wrong", "handed over", cost and the three arms are undefined | Fixed: scoring, arms. Definitions put to the originator |
| R-3 | Blocker | J2, J1 (Major) | System 1 returns no record IDs, so some amounts cannot be calculated | Fixed: V-2, candidates listed by code |
| R-4 | Blocker | J2 | Code alone may solve the data; note wording or IDs may leak the answer | Fixed: V-3, data rules, two baselines |
| R-5 | Blocker | J1, J2 J3 (Major) | A second or orphaned worker repeats paid steps (reproduced by J1) | Fixed: V-4, AC-20 |
| R-6 | Blocker | J1 | Editing settings between kill and restart silently changes the route (reproduced) | Fixed: V-5, AC-21 |
| R-7 | Blocker | J1 J3, J2 (Major) | A second decision is swallowed; cases without a proposal cannot be decided (reproduced) | Fixed: V-6, AC-7 |
| R-8 | Major | J1 | Automatic closing trusts a model that hostile notes can steer | Fixed: V-7, AC-17 |
| R-9 | Major | J2 | The check can undo System 2's good corrections, and approves on no claims | Fixed: V-8 |
| R-10 | Major | J2 | Numeric claims are sent to the model that is poor with numbers | Fixed: V-8 |
| R-11 | Major | J1 J2 | `high_value` misses a wrong "no correction" | Fixed: V-9 |
| R-12 | Major | J1 J2 | Nothing is defined for System 1 being down | Fixed: failure table |
| R-13 | Major | J1 J2 J3 | Parallel calls can pass the spend guard together; the reserve is undefined; replay uses up the budget | Fixed: V-10 |
| R-14 | Major | J1, J2 (Minor) | "Up to 4 attempts" becomes 7 across a crash (reproduced) | Fixed: V-11 |
| R-15 | Major | J1 | The ledger crash test can pass for the wrong reason | Fixed: crash table, T8 |
| R-16 | Major | J1 | Starting a run twice, or half starting it, is not handled | Fixed: V-12 |
| R-17 | Major | J2 | The case mix can decide the cost result | Fixed: composition table committed first; cost shown against share escalated |
| R-18 | Major | J2 | Thirty cases are too few to tune the thresholds | Fixed: 100 development exceptions, stated objective |
| R-19 | Major | J2 | Prompt injection results cannot be measured | Fixed: `attack_target`, AC-22 |
| R-20 | Major | J2 | The test set is not protected from prompt work | Fixed: freeze manifest, AC-23 |
| R-21 | Major | J2 | Running out of budget mid-evaluation would count as poor quality | Fixed: `invalid` runs, resumable evaluation |
| R-22 | Major | J2 | System 2's effort, token limit and provider are not fixed | Fixed: V-13, live smoke call in T4 |
| R-23 | Major | J1 J3 | Reasoning blocks must survive a restart between turns | Fixed: V-13, T7 |
| R-24 | Major | J3 | With no Langfuse keys, its SDK drops spans, so the local store would be empty | Fixed: V-14 |
| R-25 | Major | J2 J3 | A kill loses finished spans that Langfuse had not received | Fixed: V-15, F-15 |
| R-26 | Major | J1 J3 | AC-9 cannot hold for a crashed case | Fixed: AC-9 |
| R-27 | Major | J3 | Case and run IDs do not reach every span | Fixed: telemetry rules |
| R-28 | Major | J3 | Langfuse's default filter drops our spans | No longer applies: V-14 removes its SDK |
| R-29 | Major | J1 J3 | The posting step lands on a different trace | Fixed: telemetry rules, AC-10 |
| R-30 | Major | J1 J2 J3 | Replay gives one answer for repeated identical requests, and other gaps | Fixed: V-16 |
| R-31 | Major | J3 | Scores are never defined | Fixed: scores table |
| R-32 | Major | J3 | Tasks share files, lack owners and have no order | Fixed: new task table |
| R-33 | Minor | J3 | Grill answers contradict the body | Fixed: v3 replaces those sections in full |
| R-34 | Minor | J1 J3 | Reads do not check Host; missing Origin is undefined | Fixed: V-18 |
| R-35 | Minor | J1 J2 J3 | Several SQLite writers can lose spans without notice | Fixed: V-17, AC-11 |
| R-36 | Minor | J1 | Windows line endings change file hashes | Fixed: files are written with LF |
| R-37 | Minor | J1 J3 | Spend read from a local file can be reset | Fixed: AC-15 reads the key's usage from OpenRouter |
| R-38 | Minor | J1 | A Langfuse score is replaced only if ID, name and date match | Fixed: the original time is stored and resent |
| R-39 | Minor | J2 | First-option bias has no mitigation | Fixed: V-2, `order_sensitive` |
| R-40 | Minor | J2 | What System 2's tools add is undefined | Fixed: tools section |
| R-41 | Minor | J2 | One case can flip the verdict | Rule kept as agreed; the report also shows the verdict per run |
| R-42 | Minor | J3 | The CI command succeeds on a failed run | Fixed: validation commands |

No finding was overridden. The identity, permission and guardrail sections were added after this
review, so the panel has not seen them. They go back to the panel once the originator has
answered the second round of questions.

## Second round, 2026-12-26

The same judges reviewed draft v4 (commit `32fe1bb`), including identity, permissions, guardrails,
MCP and A2A. All three judged it not ready to build, and none asked for a redesign. "Fixed" points
to `contract-refund-reconciliation.md` (C, with its section). The originator confirmed S-3 and S-9,
which change how the app behaves. The panel has not reviewed the contract itself.

| # | Severity | Judges | Finding | What was done |
|---|---|---|---|---|
| S-1 | Blocker | J2 | Replacing *Design* removed the model contracts | Fixed: C2, C3 |
| S-2 | Blocker | J2 J3 | Tasks need files owned by other or later tasks | Fixed: C11, checked for double owners |
| S-3 | Blocker | J1 J2, J3 (Major) | One case can be posted several times across runs | Fixed: books, one open case, C4, AC-39 |
| S-4 | Blocker | J1, J2 J3 (Major) | A case returned to review can never be decided again (reproduced) | Fixed: void decisions, C4, AC-40 |
| S-5 | Blocker | J1, J3 (Major) | Cancel and decide have no common arbiter; a crash between two writes leaves a stuck case (reproduced) | Fixed: application database decides, C4, AC-38, AC-41 |
| S-6 | Blocker | J3 | Loopback MCP responses are corrupted on the author's machine (reproduced) | Fixed: F-21, C7, AC-30 over a real socket |
| S-7 | Major | J2 | The two-candidate rule can be met without proving anything | Fixed: crossed groups, third baseline, C9 |
| S-8 | Major | J2 | `conflicts_with_facts` can no longer occur | Fixed: removed; uncaught confident mistakes reported, C3 |
| S-9 | Major | J2 | Automatic closing can still hide a loss; text from tools is not screened | Fixed: C3 step 6, C5, AC-17 |
| S-10 | Major | J2 | The tuning objective may have no solution | Fixed: ordered objective, C10 |
| S-11 | Major | J2 | Limits treat the arms differently; `abstained` overlaps `invalid` | Fixed: C5, C10 |
| S-12 | Major | J2 | Tool limits punish harmless calls | Fixed: only real violations count, C5 |
| S-13 | Major | J2 | The case limit breaks the Sonnet comparison | Fixed: limit for each model, C5 |
| S-14 | Major | J2 | Test cases can be seen before the freeze | Fixed: C9, C10 |
| S-15 | Major | J1 J2 | The time limit runs while the worker is down (reproduced) | Fixed: active time only, C5, AC-26 |
| S-16 | Major | J1 J2 J3 | A client can have more power than its owner | Fixed: C7, AC-31 |
| S-17 | Major | J1 J2 J3 | A2A blocking sends and waiting streams do not follow the protocol | Fixed, with one stated deviation: C7 |
| S-18 | Major | J1 J2 | Notes can reach clients through explanations | Fixed: no free text leaves, C7, AC-42 |
| S-19 | Major | J1 | A retry can be answered with the same invalid output | Fixed: call key, C4 |
| S-20 | Major | J1 J3 | Client limits are ambiguous; refusals are stored for ever | Fixed: C7, AC-35 |
| S-21 | Major | J3 | SDK spans fill the stores; callers can control our tracing | Fixed: F-22, C8, AC-42 |
| S-22 | Major | J3, J1 (Minor) | The outbox has no named sender or failure rules | Fixed: C8 |
| S-23 | Major | J1 J2 J3 | The €10,000 limit has no way out and can be raced | Fixed: C4, AC-40 |
| S-24 | Minor | J1 | "Four attempts" can be five after a crash (reproduced) | Fixed: stated, F-24 |
| S-25 | Minor | J1 | A reused attempt may report its cost twice or never | Fixed: C8 |
| S-26 | Minor | J1 J3 | The command line bypasses the permission table | Accepted and stated: C6 |
| S-27 | Minor | J1 J3 | Open streams outlive a revoked token | Fixed: C7, AC-31 |
| S-28 | Minor | J1 J3 | MCP settings and authentication wiring are missing | Fixed: C7 |
| S-29 | Minor | J3 | AC-28 contradicts the public Agent Card | Fixed: C6, AC-28 |
| S-30 | Minor | J3 | `tests/mcp` can hide the `mcp` package (reproduced) | Fixed: C11 |
| S-31 | Minor | J3 | Follow-up A2A messages are undefined | Fixed: C7 |
| S-32 | Minor | J2 | Input reserve, evaluation run IDs, tool-only cases and development spending are open | Fixed: C4, C9, C10 |
| S-33 | Minor | J2 | A client can withdraw a suspicious case | Fixed: stays visible, C4 |

No finding was overridden.
