# Intent: ask about this case

## Problem

The console shows a case as records, answers, costs and a timeline. Someone who wants to know why a
case went to System 2, or what its status means, has to work that out from the parts. The only way
to ask in plain words is from another program, through MCP.

## Proposed outcome

On a case's page, a signed-in person can type a question about that case and get a short answer in
plain words that points to the records it used.

- "Why did this go to a person?"
- "What is the status, and what happens next?"
- "Which records show the missing €40?"

It explains. It never approves, rejects, cancels, starts or changes anything.

## Affected users and systems

Anyone who can see cases in the console. The console, the service layer, model access, the
OpenRouter budget, telemetry and the audit log.

## Constraints

- Read-only: the box is given no tool that writes, and "approved" typed into it changes nothing.
- It sees one case, and no more than the person asking may see.
- Notes and reference text stay untrusted data, and answers are shown as text only.
- Questions count against the OpenRouter budget and can never use up what the evaluation needs.
- Each question has a trace and a cost, like every other model call.
- The crash demo comes first. The box also needs the console page (T12) to exist.

## Open questions

- Does it answer from one model, or does System 1 first decide which questions need System 2?
- Is the conversation kept, for how long, and who else can read it?
- How many questions may a person ask about a case or in a day?
- May it give an opinion on what to decide, or only explain? An opinion could sway the approver, who
  is meant to be an independent check.
- What does it say when the records do not hold the answer?
- How is it evaluated, and what counts as a wrong answer?
- Is it offered to outside agents too? They receive no free text today.

## Origin

New idea from the originator, 2026-12-26, while the first version was being built.
