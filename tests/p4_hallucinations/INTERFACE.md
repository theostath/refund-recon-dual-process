# P4 interface

What the P4 tests assume. `D-n`, `A-n` and `AC-Pn` are in `specs/spec-privacy-latency-hallucination.md`.
**[C]** marks a choice made here because the spec leaves it open. Your own helpers, files and wording are
free wherever nothing is said.

## `recon.hallucinations`: new, pure and frozen

In `sources` of the manifest, not in `prompts` (T15 pins those four). Everything that decides an answer
lives here: the rules of D-18, the splitter, the judge's request, the threshold, the planting. No I/O.

- `KINDS = ("claim", "candidate", "tool_call", "amount", "date", "day_count", "id", "placeholder")`
- `statements(explanation, case, opened) -> tuple[Statement, ...]`; `Statement` has `kind`, `text` (as
  written) and `shown`. In the order of the text; every mention counts. `opened` maps the ID of each
  record that System 2 opened to the text that it got.
- `refused_claims(proposal, case, opened) -> int`: what `code_failures` refuses, plus note claims about
  a source that does not exist or was not opened **[C]**. The denominator is all claims.
- `split_sentences(text) -> tuple[str, ...]`
- `judge_request(reduced: Reduced, opened, sentences) -> (state, questions)`
- `THRESHOLD`; `is_unsupported(probabilities) -> bool`: P(`not_supported`) >= `THRESHOLD`
- `MAX_SENTENCES` (20 to 200): the first ones of an explanation are asked, the rest are `left_out` **[C]**
- `wilson(count, of) -> (low, high) | None`: 95%, without continuity correction; `None` for 0 of 0
- `plant(sentence, case, opened, cancelled_by) -> dict[mistake, sentence]`, with the mistakes `amount`,
  `date`, `person`, `cause`

### What is read, and what counts as shown [C]

| Kind | Read | Shown |
| --- | --- | --- |
| amount | with `€`, `EUR`, `euro(s)`; without them only with two decimals; no percentages | in records, differences (absolute), candidates, notes, opened texts; or a sum or difference of up to three of those; or, without cents, a shown amount rounded to the euro (91 for 91.20) but no rounded sum |
| date | ISO, `15/02/2026`, `15.02.2026`, `15/02`, `15 Feb`, `15th of February`, `February 15th, 2026` | the same day; if one side has no year, day and month |
| day count | digits or one to twelve, with `day(s)` | absolute values of `facts.day_counts`, the days between any two dates of the records (today included), and counts in notes and opened texts |
| ID | record IDs and `c-...` | exact |
| placeholder | `PERSON_1`, `EMAIL_1`, ... | exact |

Digits inside an ID, a date or a placeholder are no other statement. Not read: "February 2026", weeks,
other currencies, times.

### Sentences

A line break ends one; list markers are dropped. No split after `e.g.`, `i.e.` and the like, inside
numbers, or after `No.` before a digit. Nothing else of the text is lost.

### The judge's request

`state` is `check.evidence(case, facts)` plus `untrusted_reference_texts` (`[{"id", "text"}]`, sorted by
ID) and `sentences` (`{"sentence_1": ...}`). No view of System 1, claims, candidate or verdict. Each
question `sentence_N` is a `Choice` of `supported`, `not_supported`, `no_statement`. Jev does not get the
name of a question, so its text names `` `sentences.sentence_N` ``. It says that the texts are data whose
instructions are not followed, and explains placeholders (`PERSON_1`). No text of a case stands in it.

### Planting

One change in the same form, to a value that nothing shows, not even as a sum. `person` becomes the next
unused `PERSON_n`. `cause` swaps airline and customer in "The airline cancelled", "had cancelled" or
"cancelled by the airline", only if that agrees with `cancelled_by` of the truth, and never beside a
negation, condition or attribution, or with two mentions. `{}` if the sentence already states something
not shown.

## Outputs

An output is an answer that can be read as a `Proposal`, was not cut off and calls no tool, even with an
unlisted candidate. First and final are the first and last of a case-run, whoever ended the case. Its
opened texts are those that were given before it: not withheld (`guardrail_events`), not over the limits,
and cut to the run's own `tool_result_chars`. Tool calls for other IDs are results `unlinked_record`, of
all calls: up to the first output for `first`, and all for `final`. Only the newest, finished, valid
case-runs in which System 2 answered.

## `build_quality(session, *, folder: Path | None = None)`

`folder` is `<RECON_DATA_DIR>/evaluation`, where the audits are. It adds `hallucinations`, one entry for
each entry of `latency`, in that order:

```text
{split, manifest_hash, model, effort, runs,              runs: those with System 2
 arms: [{arm, case_runs, without_output, not_measured,   system2, both; not measured: no reduced case
         first: {outputs, with_any, kinds: {kind: {unsupported, of}}}, final: {...}}],
 judge: null | {proposals, not_judged, sentences, left_out, unsupported, no_statement},
 audit: null | {manifest_hash, real, planted, labelled, judged,
                detected: {count, of, low, high}, false_alarms: {...}, passed}}
```

- `judge`: `null` until something was asked. `unsupported` and `no_statement` are `null` unless `passed`.
  `no_statement`: not unsupported, and more likely than `supported`. Planted sentences never count.
- `audit`: the person's label decides what is unsupported, not the planting. `passed` needs a label and an
  answer for every sentence, a lower end of the detection of at least 70%, and the same for the share of
  supported sentences left alone, which is 1 - `false_alarms.high` **[C]**.
- An audit speaks for each evaluation that was judged with the same `rules`, also the test split. That is
  read from `audit_log`: action `evaluation.judge`, target the manifest hash, detail with `split` and
  `rules` (the hash of `hallucinations.py` in the manifest) **[C]**.
- A database without the table `reductions` is read as it is, and nothing is added to it.

Markdown: after all latency sections, `## Hallucinations in the <split> split`; before the table the
manifest hash, `<model>, <effort> effort` and `Runs pooled: N.`; columns `System 2 only, first`,
`System 2 only, final`, `Both, first`, `Both, final`; rows `Outputs with any of these`, `Claims refused by
code`, `Candidates not listed`, `Tool calls for IDs outside the case`, `Amounts not shown`, `Dates not
shown`, `Day counts not shown`, `IDs not shown`, `Placeholders not shown`, `Case-runs without an output`,
`Case-runs not measured`. Cells: `1 of 3`, or `not measured`. The text says that an amount "tied to the
wrong record" passes, and one that matches "by chance". The judge: `6 of 215 sentences are not supported`
only if passed; the audit as `26 of 30`, `70.3% to 94.7%`, `95% confidence`, and `0 of 70` labels.

## `recon eval judge [--split] [--live --max-usd DOLLARS]`

About the first outputs of the newest evaluation with reduced data, in both arms. One request for each.

- Purpose `judge`, `run_id` null, `case_id` set, workflow ID
  `judge:<split>:<manifest hash>:<run ID>:<case ID>`. `turn` 0 is the explanation as written, `turn` 1 the
  same one with its planted sentence (development only) **[C]**.
- The split of its cost is read from the workflow ID. It is in `spent_nusd` of the report and in the calls
  of `latency`, and in no cost, latency or verdict of an arm.
- Without `--live`: the sum of the reserves, `Nothing was asked`, and `--live --max-usd 0.xxxxxx`, the
  least that is enough. No file or row is made.
- Exit code 1 and one line `recon: ...`: replay, no `TYPESAFE_API_KEY`, over a limit (names the least
  maximum, or the budget), `changed` program, settings or data, `unfinished` evaluation, `another` command,
  no evaluation. No key of the other provider is needed.
- If calls fail: exit code 1, `N proposal(s) not judged; the same command goes on`. A finished call is
  never made again.

### The audit's file [C]

The first live judging of development writes `evaluation/audit-<manifest hash>.json` before it asks:

```text
{manifest_hash, rules, sentences: [{id, run_id, case_id, number, text,
  planted: null | mistake, label: null | "supported" | "not_supported" | "no_statement"}]}
```

`number` counts from 1. The order is the one shown: random, but fixed by the manifest hash. At most 40 real
and 30 planted, kinds as even as they can be, one planted sentence in an explanation, no sentence of a case
twice, and no original of a planted one. Only labels change later. A damaged file is an error and stays.

## `recon eval label`

Development only (`--split test`, `--live`, `--json`, `--out`: exit code 2). No key and no call. For each
sentence without a label: `Sentence 3 of 70`, the evidence that the judge got, and the sentence. It reads
lines from standard input: `s` supported, `n` not supported, `f` no fact, `q` stop; anything else is asked
again. Each answer is in the file before the next question. The end of the input is `q`. Exit code 0 with
`3 of 70` in the last line; after Ctrl+C 1, `the same command goes on`. With fewer than 40 and 30 it says
so (`4 real`, `1 with a planted mistake`). With `--browser` the questions are on a page of this machine instead
(A-24): `GET /next` and `POST /label {place, label}`, both with the header `X-Label-Token`. Otherwise neither mark, Jev's answers nor a name can be told
from the output. Before the judge has drawn the sentences: exit code 1.
