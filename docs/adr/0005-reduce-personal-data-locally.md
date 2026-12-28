# ADR 5: Personal data is replaced on this machine before a model sees it

## Status

Accepted

## Context

Notes hold names, emails, phone and card numbers. Two outside companies run the models, and Langfuse stores
the traces.

## Decision

A local spaCy model and patterns replace names and numbers with placeholders such as `PERSON_1`, once for the
whole case and before the first call. The console puts the names back for the people who decide. If the
detector fails, no model is asked and a person gets the case.

## Rationale

An outside model for this was rejected, as it would see the data. Made-up names were rejected, since they could
be read as facts. One `[NAME]` for all was rejected, since some cases depend on who is who.

## Consequences

The result is reduced, not anonymous: 273 of 280 name words on held-out texts. A worker needs about 750 MB of
memory, mostly for the language model, and starts 2 seconds later. Some amounts, dates or IDs lose their prefix.
