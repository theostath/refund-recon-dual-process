# Review: ask about this case

Three independent judges read `specs/spec-ask-about-case.md` v2 on 2026-12-28 at `8fa0340`, each without the
others' results. A is the first judge (IDs J-), B the second (F-), C the third (M-, m-). All findings are fixed
in v3; none was overridden.

| # | Finding | Severity | Raised by | Done |
|---|---|---|---|---|
| 1 | A case over the input limits, which no model may get, would be sent | Blocker | A J-1, B F-3, C M-6 | D-12, Q5 |
| 2 | A phone number that is hidden today goes out after it is put back and reduced again | Blocker | B F-1 | D-11, Q2, AC-3 |
| 3 | Claims and earlier answers keep old placeholders, which can then mean somebody else | Major | A J-4, B F-2 | D-11, Q2 |
| 4 | Nothing keeps names out of DBOS steps and errors | Major | A J-2, B F-7 | D-21, AC-3 |
| 5 | An unexpected error or a stopped worker leaves a question open and locks the person out | Major | A J-3, B F-13, C M-6 | D-8, D-10, AC-11 |
| 6 | 1,000 tokens include the reasoning and are too few | Major | A J-6, B F-6, C M-3 | D-1 |
| 7 | Whether values of the question count as shown is open | Major | A J-8, B F-4, C M-2 | D-15 |
| 8 | Dollars, percentages, times and placeholders are not checked, and AC-7 promises too much | Major | A J-7, B F-4, C M-2 | D-15, AC-7 |
| 9 | "Has a source or concerns the status" cannot be decided by code | Major | A J-9, B F-5, C M-1 | D-14, D-15 |
| 10 | A changed state after a crash pays for an answer twice | Major | A J-5, B F-15 | D-17, AC-6 |
| 11 | The evaluation has no purpose, folder, inputs or repeats of its own | Major | A J-10, B F-9, C M-4, m-2 | Testing Strategy |
| 12 | The frozen manifest no longer fits, and `Limits` is in every snapshot | Major | A J-11, B F-17, C M-7 | D-8, D-22 |
| 13 | No shapes, codes or shared names for the console | Major | C M-5 | Relevant Files, Tasks |
| 14 | AC-3 promises more than the detector finds in typed text | Major | B F-8 | D-23, AC-3 |
| 15 | Texts of System 2 and earlier answers are not named as untrusted | Major | B F-10, A J-15 | D-16, evaluation |
| 16 | Failing questions pause the provider for cases | Minor | A J-13, B F-11 | D-10, Q4 |
| 17 | Whose mode and settings a call uses | Minor | A J-12, B F-12, C m-1 | D-13, D-18 |
| 18 | What counts towards the limits, and how many attempts | Minor | A J-16, B F-14 | D-8, D-10 |
| 19 | Questions reduce the evaluation's $2 | Minor | A J-14, B F-9, C m-2 | D-9, Q4 |
| 20 | Langfuse shows the reduced question to others | Minor | B F-16 | D-6 |
| 21 | Tests that list actions, routes and tables must change | Minor | A J-17, C m-3 | Tasks |
| 22 | Links have no target, the ID `ask` is taken, a failed read hides the case | Minor | C m-4, m-5, m-6 | Q7 |
| 23 | Two descriptions of the command | Minor | C m-7 | Relevant Files |
