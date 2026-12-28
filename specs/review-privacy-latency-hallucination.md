# Review: personal data, latency and hallucinations

Three independent judges read `specs/spec-privacy-latency-hallucination.md` v2 on 2026-12-27.
J1: privacy and security. J2: measurement. J3: architecture and buildability.

| # | Severity | Judge | Finding | Done |
|---|---|---|---|---|
| 1 | Blocker | J1 | Cleaning after the reduction joins split names again | D-1: clean first, both kinds of text |
| 2 | Blocker | J1 | Unfinished work from before still sends names | D-23 |
| 3 | Blocker | J1 | Replacing everywhere destroys evidence, and an attacker can use it | D-2, D-5; measured again |
| 4 | Blocker | J2 | The judge can pass its audit and find nothing | D-20: planted mistakes, two rates with intervals |
| 5 | Blocker | J2 | The paid runs do not fit the $2 for development | D-16, table in P5 |
| 6 | Major | J1 | Patterns overlap, and placeholders are taken for names | D-3: one pass, the longest wins |
| 7 | Major | J1 | Initials split a person | D-5 |
| 8 | Major | J1 | Baseline and judge go around the reduction | D-24 |
| 9 | Major | J1 | A detector's error can carry text | D-8 |
| 10 | Major | J1 | The console puts back too little, and `PERSON_12` goes wrong | D-9 |
| 11 | Major | J1 | The miss rate is known for the generator's names only | AC-P1: a set written by hand |
| 12 | Major | J1, J2 | A step before `_examine` leaves names in DBOS | D-1: inside `_examine` |
| 13 | Major | J2 | Leaving timeouts out flatters p99 | D-13 |
| 14 | Major | J2 | Saved times include the wait for the database | D-13: `call_times` |
| 15 | Major | J2 | 20 and 100 calls are few for p95 and p99 | D-15: kept as minimum, with an upper bound from 59 and 299 |
| 16 | Major | J2 | One report cannot show runs of other manifests | D-26 |
| 17 | Major | J2 | Judge calls would enter the cost of an arm | D-19 |
| 18 | Major | J2 | Comparing arms by Jev is circular | D-19 |
| 19 | Minor | J1 | Placeholders can push notes over the limit | D-1 |
| 20 | Minor | J1 | Where the mapping is saved | D-9 |
| 21 | Minor | J1 | The switch must come from the snapshot | D-11 |
| 22 | Minor | J1 | Hashes of replay depend on spaCy's output on each system | AC-P7 runs in CI on both |
| 23 | Minor | J1 | D-14 contradicts itself | D-14 |
| 24 | Minor | J2 | Forms of dates and amounts, sums of three | D-18 |
| 25 | Minor | J2 | 30 pairs show only a large loss | D-12 |
| 26 | Minor | J2 | AC-P1 could not fail | AC-P1 |
| 27 | Minor | J2 | The manifest lacks the language model | D-25 |
| 28 | Blocker | J3 | Names stay in the checkpoint, and a new step breaks workflows in flight | D-1: inside the existing transaction; D-23 |
| 29 | Blocker | J3 | AC-P1 has no labels in the repo | P1 commits them for development. The figure for the test texts is dropped |
| 30 | Major | J3 | Order of clean, reduce and count | D-1. It counts before the reduction, not after as J3 proposed, so that placeholders cannot push a case over a limit |
| 31 | Major | J3 | Tokens with digits, IDs and form letters are taken for names | D-2, and the list under P1 |
| 32 | Major | J3 | The wheel's URL does not build | P1 |
| 33 | Major | J3 | Loading after the lock reports a start that then fails | D-8 |
| 34 | Major | J3 | Console and demo restore too little | D-9 |
| 35 | Major | J3 | Judge calls enter the costs | D-19 |
| 36 | Major | J3 | The report cannot know what was shown | D-9, D-18: table `reductions` |
| 37 | Major | J3 | `tune` and `freeze` would take the run of D-12 | D-12 after the test split; D-26 |
| 38 | Major | J3 | Tasks overlap | P4 after P2 and P3; recordings in P5 |
| 39 | Minor | J3 | The manifest lacks `uv.lock` | D-25 |
| 40 | Minor | J3 | The new field should default to on | Overridden: missing means off, as J1 asked, since an old run was not reduced |
| 41 | Minor | J3 | Wrong line for `_ask_baseline` | Corrected |
| 42 | Minor | J3 | `finished_at` includes the wait for the database | D-13 |
| 43 | Minor | J3 | Does the baseline save a mapping? | D-9: no |
| 44 | Note | J3 | The judge, GPT and Sonnet could be cut | Overridden: the originator asked for both checks. Sonnet runs only if money is left |

Stage 3 closed on 2026-12-27: every finding is fixed in the spec or overridden above. Not proven by
experiment: the cancelling of old workflows (D-23), and spaCy's output on Linux. P2 and CI test them.
