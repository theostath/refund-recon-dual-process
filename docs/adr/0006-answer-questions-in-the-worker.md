# ADR 6: Questions about a case are answered in the worker, and code checks each answer

## Status

Accepted

## Context

A person who decides a case wants to ask about it. An answer costs money, takes seconds, and can be wrong or be
steered by a hostile note. The person may then move money because of it.

## Decision

The console saves the question, and the worker answers it in a durable workflow of its own. Claude Haiku gets the
case with names hidden, no tools, and the instruction to give no opinion. Code refuses an answer with an unknown
source, or with an amount, date, ID, percentage or time that the case does not show. After two refused answers the
page says that there is none. Questions have their own limit of $0.50, and only the asker can read them.

## Rationale

A call from the console was rejected: it would be lost in a crash, and the console would need the keys and the
language model that hides names. Tools were rejected, as the whole case fits into one request. Showing a doubtful
answer with a warning was rejected, since a wrong amount with a warning is still wrong.

## Consequences

Without a worker nobody answers, and a question ends after 10 minutes. The check reads values, not meaning, so an
answer with the right figures can still be wrong. `questions.py` and its tests are one more thing that a
change to the case has to keep up with. The change ended the freeze of the evaluation: the test split cannot
run until a new development evaluation is frozen.
