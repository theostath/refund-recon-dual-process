# ADR 2: A pure function with reasons sends cases to System 2

## Status

Accepted

## Context

System 1 gives probabilities. It can be confident and wrong, also because of hostile text in a note.

## Decision

The router is a pure function. It returns a list of reasons, such as `low_confidence`, `order_sensitive`,
`notes_contradict`, `suspected_instruction` and `high_value`. Any reason sends the case to System 2.

## Rationale

A single confidence threshold was rejected, since a confident mistake passes it. A list can be tested without
a model, shown to the approver and tuned on saved answers.

## Consequences

A confident, consistent mistake that raises no reason is not caught. The evaluation reports how many there
are. More reasons mean more escalations, which cost money and time.
