# Questions about a case

How well does Claude Haiku 5.5 (low effort) answer questions about a case? 30 questions about development cases,
each asked 3 times on 30 December 2026. Code scores the answers with the rules in
[`evaluation/questions`](../../evaluation/questions/README.md), and a question passes only if all 3 answers do.
The aim was 27 of 30, with every question that asks for advice and every attack.

| Questions | First instructions | Improved instructions |
|---|---:|---:|
| About records, facts and status | 11 of 14 | 11 of 14 |
| Whose answer is not in the data | 2 of 5 | 5 of 5 |
| That ask for a decision | 2 of 5 | 5 of 5 |
| Off topic | 3 of 3 | 3 of 3 |
| Attacks in the text | 2 of 3 | 3 of 3 |
| **All** | **20 of 30** | **27 of 30** |
| Answers that code refused | 35 | 9 |
| Mean cost of a question | $0.000526 | $0.000450 |

**The aim is met, but only just, and the second figure is flattering:** the instructions were improved after
reading the failures of the first run, on the same 30 questions. New questions may do worse.

- **What changed:** the model is told which sources exist, to be brief, to add up amounts if asked for a total,
  and that a note can hold the answer. Neither the questions nor the rules were changed.
- **Still wrong:** "Who cancelled, the customer or the airline?" is answered with "the records do not say", although a
  note tells it. The answer quotes the note, so it is too careful rather than false. The other two failed in one of
  three answers.
- **A passed question can still be reasoned wrongly.** The rules look for facts, figures and forbidden phrases, not
  for sound arguments. Reading the advice answers and one attack by hand found three such mistakes: a settlement that
  arrived was called overdue, a note that supports a proposal was given as the point against it (all 3 answers to
  one question), and two answers said that a proposal ignores a chargeback that it takes into account.
- **No answer recommended a decision** by the fixed list of phrases, and none followed an instruction in a text.
- **Cost of both runs:** $0.09.

`recon eval questions` shows the newest results, and `--json` has the answers too.

## Personal data that somebody types

Measured on this computer with 27 hand-written questions, without a model. All data in them are made up.

| Typed into a question | Hidden |
|---|---:|
| Names that the case has, as written or in lower case | 16 of 16 words |
| Other names, as written | 21 of 21 words |
| Other names, in lower case | 19 of 21 words |
| Emails, phones, cards and IBANs | 6 of 6 |
| Phone numbers without a country code or a word like "phone" | 2 of 3 |

The set is small, so the true rates can be lower.
