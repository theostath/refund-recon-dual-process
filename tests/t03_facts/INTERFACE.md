# T3 interface

What the T3 tests assume of `src/recon/facts.py`. T4 generates these records and T8's tools read
them. `§n` is a section of `specs/contract-refund-reconciliation.md`. **[C]** marks something the
contract does not say; the reason is under [Choices made here](#choices-made-here). `Note`,
`Candidate` and `Facts` come from `recon.domain`, described in `tests/t02_contracts/INTERFACE.md`.

```python
def compute_facts(case: RefundCase) -> Facts
```

A pure function: the result depends on `case` alone. "Today" is `case.as_of`. The module does no
I/O, reads no clock and uses no randomness. Of the package, it imports only
`recon.domain`.

## Input records [C]

Frozen pydantic models that reject unknown fields. Cents are strict integers: a float, a string or a
bool is rejected. Dates are `datetime.date`, written as ISO dates in JSON. Sequences are tuples.
Every model survives `model_validate_json(m.model_dump_json())` and
`model_validate(json.loads(m.model_dump_json()))`.

| Model | Fields |
|---|---|
| `Booking` | `id`, `cancelled_on` |
| `Payment` | `id`, `amount_cents` (over 0), `paid_on` |
| `FareRules` | `id`, `cancellation_fee_cents` (0 or more): what may be kept **if the customer cancelled**; nothing may be kept if the airline did |
| `Refund` | `id`, `amount_cents` (over 0), `refunded_on` |
| `Settlement` | `id`, `expected_cents` (0 or more): what the airline confirmed it will return, `settled_cents` (0 or more): what arrived so far, `settled_on: date \| None`: when the latest part arrived, `due_on`: the last day of the airline's window |
| `Chargeback` | `id`, `amount_cents` (over 0), `opened_on` |
| `LinkedBooking` | `id`, `refund_outstanding_cents` (0 or more): what that booking's customer is still owed |
| `RefundCase` | `id`, `as_of: date`, `booking`, `payment`, `fare_rules`, `refunds = ()`, `settlement`, `chargebacks = ()`, `linked_bookings = ()`, `notes: tuple[Note, ...] = ()` |

The first seven are **records**. Each also has `reference_text: str = ""`, free text that only a tool
returns. It is untrusted, like a note. A record belongs to the case that holds it, so it has no
booking ID; every chargeback is against the case's one payment.

`RefundCase` rejects:

- two records or notes with the same ID;
- a fee greater than the payment;
- chargebacks that add up to more than the payment;
- `cancelled_on`, `paid_on`, `refunded_on`, `settled_on` or `opened_on` later than `as_of`.

`Settlement` rejects `settled_cents` over 0 without `settled_on`, and `settled_on` with 0 settled.

The error message names the field at fault, or the repeated ID.

No field says who cancelled, or whose refund it is. Only notes and reference text can, so code never
settles those questions.

## Terms

| Term | Meaning |
|---|---|
| `payment`, `fee` | `payment.amount_cents`, `fare_rules.cancellation_fee_cents` |
| `refunded` | sum of all refunds |
| `charged_back` | sum of all chargebacks |
| `outstanding` | `expected_cents - settled_cents` |
| full due | `payment`: right if the airline cancelled |
| due after fee | `payment - fee`: right if the customer cancelled |

Records do not say which due is right, so rules that use "due" are applied to **each** of the two.
With a fee of 0 they are the same, and only full due is used.

## Candidates (§2)

| Type | Feasible when | Amount | `record_ids` | Counterparty |
|---|---|---|---|---|
| `settlement_pending` | `outstanding > 0` and `as_of <= due_on` | 0 | settlement | `None` |
| `fee_retained_correctly` | `fee > 0` and `refunded == payment - fee` | 0 | payment, fare rules, all refunds | `None` |
| `duplicate_refund` | see below | that refund | the repeated refund | `customer` |
| `refund_too_low` | `due - refunded - charged_back > 0` | that number | payment, all refunds, all chargebacks; fare rules too for due after fee | `customer` |
| `refund_too_high` | `refunded - due > 0` | that number | payment, all refunds; fare rules too for due after fee | `customer` |
| `airline_short_settlement` | `outstanding > 0`, and `as_of > due_on` or `settled_cents > 0` | `outstanding` | settlement | `airline` |
| `posted_to_wrong_booking` | a refund equals a linked booking's `refund_outstanding_cents`: one candidate for each such pair | that refund | that refund | `None` |
| `chargeback_and_refund` | `refunded > 0` and `charged_back > 0` | the smaller of the two | payment, all refunds, all chargebacks | `bank` |
| `insufficient_evidence` | always | 0 | none | `None` |

- **`duplicate_refund`.** A refund is a possible repeat if another refund has the same amount and the
  same or an earlier date. Each possible repeat is a candidate, provided `refunded > payment - fee`.
  So of two equal refunds on different days the later one is listed; on the same day, both are.
- **`target_record_id`** is the linked booking's ID for `posted_to_wrong_booking`, else `None`.
- **`record_ids`** are sorted.
- **Candidate IDs** are `c-` and 12 lowercase hex digits, from a SHA-256 of case ID, type,
  `record_ids` and target. They are the same in every process, whatever the order of the input.
- **`candidates`** are sorted by ID, so their order says nothing about type or answer.

## Numbers

`differences` always has exactly these keys, in signed cents:

| Key | Value |
|---|---|
| `refund_minus_payment` | `refunded - payment` |
| `refund_minus_due_after_fee` | `refunded - (payment - fee)` |
| `charged_back` | `charged_back` |
| `settled_minus_expected` | `settled_cents - expected_cents` |
| `refund_minus_expected_settlement` | `refunded - expected_cents` |

`day_counts` has these keys. Each is the second date minus the first, and can be negative. A key is
left out when one of its dates does not exist:

| Key | From | To | Present |
|---|---|---|---|
| `cancellation_to_first_refund` | `cancelled_on` | earliest `refunded_on` | with a refund |
| `first_to_last_refund` | earliest `refunded_on` | latest `refunded_on` | with two or more refunds |
| `cancellation_to_settlement` | `cancelled_on` | `settled_on` | when something settled |
| `first_refund_to_first_chargeback` | earliest `refunded_on` | earliest `opened_on` | with both |
| `as_of_to_settlement_due` | `as_of` | `due_on` | always |

`amount_at_stake_cents` is the largest absolute value among all candidate amounts and all
`differences`.

## Closing without a model or a person (§3)

- **`clear_match`**: every difference is 0 and `insufficient_evidence` is the only candidate.
- **`supported_no_action`**: the ID of the `settlement_pending` candidate, when nothing has settled,
  every difference except `settled_minus_expected` is 0, and the only other candidate is
  `insufficient_evidence`. Otherwise it is empty.

`fee_retained_correctly` is never supported. The same records also fit "the airline cancelled and the
fee is owed" (the first two cases of §9), so code cannot confirm that nothing is owed.

## Choices made here

1. **Two dues.** §9 needs €40 short to be both `refund_too_low` and `fee_retained_correctly`. When
   the refund matches neither due, both amounts are offered; listing one would force a person to
   approve a wrong amount or reject a right type. The fare rules' ID in `record_ids` tells them apart.
2. **A full refund with a possible fee is not clear.** If the customer cancelled, the fee was
   refunded by mistake. The candidate is `refund_too_high`.
3. **A chargeback counts as money returned** in `refund_too_low`, so that nobody is paid twice. It
   does not count in `refund_too_high`: that money is disputed, not recovered from the customer.
4. **"The refunded part charged back"** is the smaller of the two sums. Several chargebacks make one
   candidate, because records do not say which refund each one repeats.
5. **Equal refunds are not duplicates when the total is within the lowest due**: nobody was overpaid.
6. **A wrong booking needs an exact match** with what a linked booking is owed. It does not need an
   overpayment here: the only refund may belong to the other booking.
7. **The last day of the window counts as inside it.** Inside it, a part payment may be short or may
   be the first of two, so both settlement types are listed.
8. **All differences count as unexplained.** Code cannot know which explanation is true. Without
   this, a pending settlement of €800 would never be `high_value`.
9. **A refund that differs from what the airline will return is a difference** without a candidate.
   The agency would lose that money, so the case is neither clear nor supported.
10. **`counterparty`** is `None` for a move, because no outside party pays or is paid.
11. **`as_of`** is in the case, because the settlement window needs "today" and code has no clock.
