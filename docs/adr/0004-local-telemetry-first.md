# ADR 4: Traces are stored on this machine first, then sent to Langfuse

## Status

Accepted

## Context

Traces, costs and scores must be there without a network and without a Langfuse account.

## Decision

One OpenTelemetry provider writes every span to `telemetry.sqlite`. A sender passes spans of live runs on to
Langfuse. If Langfuse is down or not set up, cases are not affected.

## Rationale

Fetching the data back from Langfuse was rejected: it depends on the service being up. Hosting Langfuse
ourselves was more than a toy project needs.

## Consequences

Spans of live runs are stored twice. `recon telemetry compare-langfuse` compares the two, and lists missing,
uncertain and doubled spans.
