# Refund reconciliation, dual process

A toy project that reconciles synthetic travel refunds with two kinds of AI model:

- **System 1:** Jev (TypeSafe) makes fast, typed judgements with probabilities.
- **System 2:** a reasoning model on OpenRouter investigates the cases System 1 should not settle.

DBOS will make each run durable, so a killed process resumes from its last completed step. An
interrupted step can run again, so the ledger also needs its own protection against posting a
correction twice. Langfuse will record traces, cost and evaluation results. All data is synthetic.

**Status:** definition only. There is no application code yet. See
[the intent](specs/intent-refund-reconciliation.md).
