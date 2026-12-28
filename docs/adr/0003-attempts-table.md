# ADR 3: Every model call is saved before it is made

## Status

Accepted

## Context

A call that is lost in a crash was still paid for. Checkpoints and traces do not show it, and a budget that
misses it is wrong.

## Decision

A row in `attempts` is committed before each call, with a reserve for its cost, and completed afterwards. The
retries of the SDKs are off. Our workflow retries, with a DBOS checkpoint for each attempt. A lost call shows as "cost unknown" and keeps its reserve.

## Rationale

Reading costs from checkpoints or traces was rejected, because both miss lost calls or count others twice.

## Consequences

The budget holds with parallel callers and through crashes. The reserve is higher than the real cost, so the
program can stop a little before the limit.
