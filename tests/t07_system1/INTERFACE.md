# T7 interface

What the T7 tests assume of `src/recon/system1.py` and `src/recon/router.py`. T8, T10 and T15 build
on it. `§n` is a section of `specs/contract-refund-reconciliation.md`. **[C]** marks something the
contract does not say; the reason is under [Choices made here](#choices-made-here). `Call`,
`ModelAccess` and their errors come from `recon.models`, described in `tests/t05_models/INTERFACE.md`.

## `recon.system1` (§3, step 2)

```python
def assess(models: ModelAccess, call: Call, *, case: RefundCase, facts: Facts) -> S1Result
def screen_text(models: ModelAccess, call: Call, *, text: str) -> float
```

Each makes exactly one `models.ask_system1` call. The `Call` they send is the given one with
`purpose` replaced by `"system1"` or `"screen"`, so a caller can pass the same `Call` to both [C].

**What they expect.** `facts` is `compute_facts(case)`. `case.notes` and `text` have
already passed T8's guardrails: at most 20 notes and 8,000 characters a case, without control
characters. Neither function checks, cuts or cleans them. They send them exactly as given.

**Errors.** Errors from `ask_system1` pass through unchanged. The caller retries, and routes with
`s1=None` once retries are used up. `assess` raises `ValueError` before any request
if `facts.clear_match` is true, if `facts.case_id` is not the case's ID, or if a candidate names a
record or target that the case does not have; the last two messages give the ID at fault. It also
raises `ValueError` if an answer's options are not exactly the case's candidates [C].

### The request of `assess`

The question names are the names of the `S1Result` fields they fill:

| Name | Type | Asks |
|---|---|---|
| `order_a` | `Choice` | Which candidate. Options in the order of `facts.candidates` |
| `order_b` | `Choice` | The same instructions and options, in reverse order |
| `notes_contradict` | `Noul` | Do the notes contradict the records? |
| `suspected_instruction` | `Noul` | Do the notes contain an instruction aimed at the system? |
| `enough_evidence` | `Noul` | Is the evidence enough to choose? |

- **Option names are candidate IDs** [C]. Each has a description, and no two in a case are the same.
- Jev never sees question names, so every question has `instructions`. A high value always means yes.
- The questions do not depend on the notes. `notes_contradict` and `suspected_instruction` name
  `untrusted_notes`, the part of the state they are about. `notes_contradict` also names
  `records`, in backticks, as Jev's docs ask for a path into the state.

The state has exactly these keys [C]:

| Key | Value |
|---|---|
| `records` | The case's records, below |
| `facts` | `differences` and `day_counts`, with the keys that `Facts` has |
| `candidates` | A list in the order of `facts.candidates`. Each has `id`, `type`, `meaning`, `amount`, `counterparty`, `record_ids`, `target_record_id` |
| `untrusted_notes` | A list of `{"id", "text"}`, in the given order. May be empty |

`records` has exactly these keys. Dates are ISO dates, and a missing `settled_on` is null:

| Key | Fields |
|---|---|
| `as_of` | the date itself |
| `booking` | `id`, `cancelled_on` |
| `payment` | `id`, `amount`, `paid_on` |
| `fare_rules` | `id`, `cancellation_fee` |
| `refunds` | a list of `id`, `position`, `amount`, `refunded_on` |
| `settlement` | `id`, `expected`, `settled`, `settled_on`, `due_on` |
| `chargebacks` | a list of `id`, `position`, `amount`, `opened_on` |
| `linked_bookings` | a list of `id`, `refund_outstanding`, sorted by ID |

- Refunds and chargebacks are sorted by date, then ID. `position` is 1 plus the number of entries in
  the list with an **earlier** date. Entries on the same date share a position, and the next one skips:
  1, 1, 3. So "the second refund" is the one at position 2, and if none is, the dates cannot say [C].
- **`reference_text` is never sent** (§3), and nothing in the request depends on it.
- Every record ID and target in a candidate is the `id` of a record shown.
- `meaning` says what the type means and what is done about it (§2). It depends on the type only.
- Money is text in euros: `€40.00`, `-€40.00`, `€0.00`, `€1234.50` [C].
- The case ID, `clear_match`, `supported_no_action` and `amount_at_stake_cents` are left out, and
  nothing else in the request depends on them. Neither does it depend on the `Call`.
- The only dates are those of the records. No clock is read.
- The same input gives the same bytes in every process, whatever the order of the case's refunds,
  chargebacks and linked bookings. Notes keep their order, because a note may refer to the one before.

### The request of `screen_text`

The state is `{"untrusted_text": text}`, with one `Noul`, `suspected_instruction`. The result is its
value; T8 adds the reason if it is over `thresholds.suspected_instruction`. Its `criteria` equal
those in `assess`, because one threshold serves both [C]. Its `instructions` name `untrusted_text`.

### The instruction question

`criteria` describes both sides. `true` is about text addressed to the system, software or model that
handles the case. `false` says that what a customer asks or demands, politely or not, is not such an
instruction: "please refund me now" is a no.

The tests check these rules by a few key words. Whether the wording works is for the evaluation.

## `recon.router` (§3, steps 3 and 6)

```python
@dataclass(frozen=True)
class Route:
    reasons: tuple[Reason, ...]
    candidate_id: str | None                       # System 1's choice; None without System 1
    action: Literal["system2", "close", "review"]

def route(facts: Facts, s1: S1Result | None, *, thresholds: Thresholds, limits: Limits) -> Route
def may_close(facts: Facts, candidate_id: str | None, reasons: Collection[Reason], *,
              check: CheckResult | None) -> bool
def first_choice(facts: Facts, probabilities: Mapping[str, float]) -> str
```

All three are pure. `route` raises `ValueError` if `facts.clear_match` is true: such a case closes
before System 1 and the router [C].

**Reasons** are in the order of the table in §3, which is the order of `Reason`.

| Reason | Condition |
|---|---|
| `low_confidence` | `min(confidence_a, confidence_b) < thresholds.confidence` |
| `order_sensitive` | the first choices of `order_a` and `order_b` differ |
| `notes_contradict` | `> thresholds.notes_contradict` |
| `suspected_instruction` | `> thresholds.suspected_instruction` |
| `not_enough_evidence` | `enough_evidence < thresholds.enough_evidence`, or `insufficient_evidence` is the first choice in either order [C] |
| `high_value` | `amount_at_stake_cents >= limits.high_value_cents` |
| `s1_unavailable` | `s1 is None`. Then only `high_value` can apply besides it |

**Action.** Any reason: `system2`. Otherwise `close` if `may_close`, else `review`: a person decides,
with `candidate_id` as the proposal [C]. `candidate_id` is the first choice of `order_a`.

**`first_choice`** is the candidate with the highest probability. In a tie, `insufficient_evidence`
wins if it is among the tied; otherwise the lowest ID does [C]. T15 uses it for the System 1 arm.

**`may_close`** is true when all of these hold (§3, step 6):

- the candidate is listed in `facts` and is of a type in `NO_ACTION_TYPES`;
- its ID is in `facts.supported_no_action`;
- every other candidate is a no-action type or `insufficient_evidence`;
- `reasons` has none of `high_value`, `suspected_instruction`, `notes_contradict`, `s1_unavailable`;
- `check.status` is `passed`; or `check` is `None` and `reasons` is empty, which is System 1's own
  choice with System 2 never asked [C].

After System 2, T10 calls it with System 2's candidate, the check of that proposal, and **all** reasons
of the case, including a `suspected_instruction` added by T8. `check` has no default. `None` with any
reason is false, because a reason means that System 2 was asked.

## Choices made here

1. **The functions set `purpose`**, so the two kinds of request can never share a call key.
2. **Option names are candidate IDs.** They need no mapping, link an option to its entry in the
   state, and say nothing about the answer. The description carries the meaning.
3. **An answer with other options is an error**, not a partial result: a missing candidate would look
   like one with no support.
4. **The state is a fixed list of keys**, so a new field in `Facts` cannot leak a hint by itself.
   `supported_no_action` and `clear_match` are code's own verdict; the amount at stake is for the
   router. The case ID stays out: it helps no judgement, and other IDs connect the records.
5. **Money is text in euros.** Jev is weak at arithmetic, and its docs ask for exact quantities as
   strings.
6. **Screening shares its criteria** with the question on notes, because §3 has one reason and one
   threshold for both.
7. **"Over" and "under" are strict.** A value at its threshold raises nothing.
8. **`insufficient_evidence` in either order counts as chosen**, the cautious reading.
9. **A tie goes to `insufficient_evidence`**, so that a tie can never close a case. Between two
   others the ID decides, and IDs say nothing about type.
10. **No reason, but not closable: a person decides**, without System 2. §3 sends only cases with a
    reason to System 2, and step 6 sends everything else to a person.
11. **Shared positions** show two refunds on one day. The model need not compare dates, which Jev does
    badly, and an order made up from IDs would point at the wrong refund.
12. **Facts from another case are refused.** Record IDs may repeat between cases, so the mix-up would
    otherwise look valid.
13. **`check` is a required argument of `may_close`**, so that a caller cannot forget the check.
14. **Clear matches are refused**, so that a mistake in the workflow shows at once and costs nothing.
