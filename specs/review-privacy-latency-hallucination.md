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
