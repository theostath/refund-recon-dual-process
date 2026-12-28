# Intent: personal data, latency and hallucinations

## Problem

- **Personal data.** Notes and reference texts go to outside models as people wrote them, with full
  names. Recorded prompts also go to Langfuse. Today's data is made up, but real notes would also
  have email addresses, phone numbers and card numbers.
- **Latency.** Nobody knows how slow the models are at their worst. An average hides the slow calls
  that a waiting person notices.
- **Hallucinations.** Code checks the IDs, amounts and dates that System 2 cites, and Jev checks what
  it says about notes. Nobody measures how often it makes something up, and nothing at all checks its
  explanation, which is what an approver reads.

## Proposed outcome

- Personal data is reduced before any prompt leaves this computer, for System 1 and System 2 alike,
  and for each screen and check. A case can still be solved: two people stay two people.
- The evaluation reports the p95 and p99 latency of each model, with the number of calls behind them.
- The evaluation reports how often each agent states something that the evidence does not support, in
  its claims and in its explanation, and how much of that the checks caught.

## Affected users and systems

Approvers, who read notes and explanations. Model access, both systems, the screen, the check,
Langfuse and the local telemetry, saved recordings and the replay demo, and the evaluation (T15).

## Constraints

- The reduction happens on this computer. Asking a model to find the names would send them out.
- It comes before the paid evaluation: it changes the prompts, so earlier results would describe
  another system. The test cases stay unread until everything is frozen.
- If the reduction fails, nothing is sent.
- Approvers still see the original notes: they work with the case.
- What is saved for replay changes with the prompts, so the demo's recordings must be made again.
- The $5 budget holds, for everything.
- Made-up facts in the evaluation are counted by code where code can decide. Where a model judges, its
  judgement is compared with a person's on a sample before its number is used.

## Open questions

- No detector finds every name. Which share must it find, and what happens to a name that it misses?
- Ordinary words are also names. What does it cost in right answers when too much is replaced?
- Do placeholders help an attacker who writes one into a note?
- The committed cases have names only, and no email address, phone or card number. Where do test texts
  for those come from without changing the data that is already fixed?
- Are IDs of bookings and payments, dates and amounts personal data here? A case cannot be solved
  without them.
- Does an explanation that says `PERSON_1` show the name again in the console?
- Which latency counts: one call, all calls of a case, or the wait that a person notices? Do retries
  and waiting in line count?
- A p99 from fewer than 100 calls is only the slowest call. Which models are worth paying for that many?
- Is an unsupported sentence in a right explanation a hallucination, and does it only get counted, or
  should it also stop the proposal?

## Origin

New idea from the originator, 2026-12-27, before the first paid evaluation.
