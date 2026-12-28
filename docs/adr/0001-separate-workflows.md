# ADR 1: Investigating and posting are separate workflows

## Status

Accepted

## Context

A case can wait hours or days for a person. DBOS makes each workflow durable, but a workflow that waits
takes a place in the queue.

## Decision

The first workflow ends when it has saved a proposal. The decision of a person starts a second one, with the
ID `decision:{review_item_id}`. The application database decides every race with a conditional update.

## Rationale

One workflow that waits for a message was rejected: waiting cases would block the queue. With a fixed ID, a
second click cannot start a second posting.

## Consequences

A decision must be queued after it is saved, so the worker looks every 30 seconds for saved decisions without
a workflow. Both workflows share one trace ID, which is saved with the case.
