# Intent: refund reconciliation with System 1 and System 2

## Problem

Bookings, payments, airline settlements and refunds should agree, but they live in
different systems. Fixed rules can match the clear cases. The exceptions need someone to
read notes, compare records and decide what went wrong.

Sending every exception to a large reasoning model is slow and expensive. Sending every
exception to a fast model risks confident mistakes. A long run can also die halfway, and a
careless restart pays for the same model calls again or posts the same correction twice.

There is no small, runnable example that shows all of these concerns handled together.

## Proposed outcome

A toy application, on synthetic data, where a viewer can:

- Watch cases move between fixed rules, System 1 (Jev), System 2 (a reasoning model through
  OpenRouter) and a person, and see why each case went where it did.
- See what System 1 passes to System 2, and what comes back.
- Approve or reject a proposed correction. Nothing is posted without that approval.
- Kill the process in the middle of a run, restart it, and see it resume: completed model
  calls are not repeated and no correction is posted twice.
- Open Langfuse and find the trace, latency and cost of each case, split by system.
- Read an evaluation against known answers that says whether the two-system design is
  better than using either system alone, on quality, cost and delay.

## Affected users and systems

- **Users:** the author, and people the author demonstrates it to. No real finance users.
- **Repository:** this one, new and private.
- **External services:** TypeSafe API (Jev), OpenRouter, Langfuse Cloud, GitHub.
- **Data:** synthetic bookings, payments, settlements, refunds and support notes, with a
  known correct answer for each case. No real customer or company data.

## Constraints

Decided by the originator:

- Jev is System 1. OpenRouter serves System 2.
- DBOS provides durable execution.
- Langfuse Cloud provides tracing, cost and evaluation.
- The interface is a small web console, including approval and a control that really kills
  the worker process.
- API keys stay in a local `.env` file and never enter git.

Found in the documentation on 2026-12-26:

- Jev is unreliable at arithmetic, counting and date comparison. TypeSafe advises keeping
  these in code.
- Jev can be steered by adversarial text in its input. Support notes are such text.
- A DBOS step interrupted partway runs again. Checkpointing alone therefore does not
  guarantee that an external side effect happens once.
- A DBOS workflow must be deterministic, so model calls belong in steps.
- The `jev-latest` alias moves between versions. Tuned thresholds need a pinned model ID.

## Open questions

1. What evidence, beyond a low confidence value, should send a case to System 2? A confident
   mistake by System 1 is the dangerous one.
2. Can System 1 check System 2's proposal, or does that give false comfort?
3. What happens when the two systems disagree?
4. Which OpenRouter model serves System 2, and what is the spending limit per run?
5. Which exception types are in the data, and how are the hard ones made hard without
   writing the answer into the notes?
6. How many cases are enough to choose thresholds and still keep an untouched test set?
7. What result would show that the two-system design is *not* worth it?
8. SQLite needs no setup and Postgres is the production choice for DBOS. Which one does the
   demo use?
9. If the process dies after a paid model call returns but before it is recorded, the call is
   paid for twice. How is that shown honestly in the cost figures?
10. How does a trace stay readable when one case spans two processes, before and after a kill?
11. Should the demo work without API keys, using recorded answers?

## Origin

New idea. It develops use case E2, "Finance reconciliation agent for bookings and refunds",
from the author's use-case report of 22 December 2026, together with the "neuro-architected
AI" trend in the trends report of the same date and the durable execution report of
15 December 2026.

## Amendment, 2026-12-26: local copy of the telemetry

The originator confirmed the intent and a limit of about $5 of OpenRouter spend for the whole
build, and added a requirement:

- All tracing, cost and evaluation data must also be kept locally and shown in the local
  console, so that the project does not depend on Langfuse's 30-day history on the free plan
  and can be operated without opening Langfuse.
- Sending the data to both places through OpenTelemetry is preferred to fetching it back from
  Langfuse.

## Amendment, 2026-12-26: guardrails, identity and permissions

The originator added: "we have to set guardrails, identification of the user and user permission
rules, tool call limits etc."

- The console identifies who is using it.
- What a user may do depends on permission rules.
- The models work inside explicit guardrails, including limits on tool calls.

## Amendment, 2026-12-26: open to other agents

The originator added: "I would like to expose the capabilities of my agent via an MCP server and
set up A2A communication capabilities."
