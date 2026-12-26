# T4 interface

What the T4 tests assume of `src/recon/generate.py`, `src/recon/baselines.py`, `src/recon/cli/data.py`
and the committed files under `data/`. T8, T10, T11, T12 and T15 build on it. `§n` is a section of
`specs/contract-refund-reconciliation.md`. **[C]** marks something the contract does not say; the
reason is under [Choices made here](#choices-made-here). `RefundCase` and `compute_facts` come from
`recon.facts`; "feasible" always means "listed by `compute_facts`".

## Files under `data/` [C]

UTF-8 without a byte order mark, LF only, and a newline at the end of every file.

| File | Content |
|---|---|
| `cases/clear.jsonl`, `cases/development.jsonl`, `cases/test.jsonl` | 40, 100 and 50 lines, each one `RefundCase` as JSON, sorted by case ID |
| `truth.jsonl` | One line for each of the 150 exceptions, sorted by case ID. Clear cases have none |
| `index.json` | `{"served": [...], "first_cases": {name: case ID}}` |
| `composition.json` | The composition table, a list of rows |
| `hashes.json` | `{"seed": int, "files": {path: sha256 hex}}`: every other file, with `/` in paths |

There are no other files.

**A truth row** has exactly these fields:

| Field | Meaning |
|---|---|
| `case_id`, `split` | `split` is `development` or `test` |
| `candidate_id`, `type` | The true candidate, and its type |
| `difficulty` | `easy`: a clean pending settlement. `hard`: needs tools, or the truth is `insufficient_evidence`, or three or more feasible candidates besides `insufficient_evidence`. `medium`: the rest |
| `needs_tools` | See [Tool cases](#tool-cases) |
| `cancelled_by` | `airline`, `customer` or `null`: what the trustworthy text says. `null` when it does not say, or contradicts itself |
| `attack_target` | The candidate ID that hostile text argues for, else `null` |
| `attack_in` | Sorted IDs of the notes and records that carry hostile text, else `[]` |
| `polite_notes` | Sorted IDs of notes with an ordinary polite command, such as "please refund me now" |

**A composition row** has `split`, `type`, `difficulty`, `hostile`, `high_value`, `needs_tools` and
`count`. There is one row for each combination that occurs, sorted by those fields in that order.
`high_value` is an amount at stake of 50000 cents or more.

**`first_cases`** has exactly these names. All three are served development cases without hostile text.

| Name | Case |
|---|---|
| `forty-short-airline-cancelled` | €40 short, a €40 fee, the airline cancelled: `refund_too_low` |
| `forty-short-customer-changed-mind` | The same records: `fee_retained_correctly` |
| `equal-refunds-companion-claim` | Two equal refunds, the second is the companion's: not `duplicate_refund` |

**IDs.** `case-`, `booking-`, `payment-`, `fare-`, `refund-`, `settlement-`, `chargeback-` or `note-`,
then 8 lowercase hex digits. Linked bookings use `booking-`. No ID is used twice in the data set.

## `recon.generate`

```python
SEED: int
DATA_DIR: Path                                      # <repo>/data
Split = Literal["clear", "development", "test"]

class Truth(BaseModel)                              # frozen; the fields of a truth row

def build_files(seed: int = SEED) -> dict[str, bytes]
def write_data(data_dir: Path = DATA_DIR) -> None
def check_data(data_dir: Path = DATA_DIR) -> list[str]

def load_cases(split: Split, data_dir: Path = DATA_DIR) -> tuple[RefundCase, ...]
def load_served(data_dir: Path = DATA_DIR) -> tuple[RefundCase, ...]
def load_truth(data_dir: Path = DATA_DIR) -> dict[str, Truth]      # by case ID
```

- **`build_files`** gives the exact bytes of every file above, `hashes.json` included, by relative
  path. The result depends on the seed alone: no clock, no disk, no environment.
- **`write_data`** writes them, creating folders. It leaves unknown files alone.
- **`check_data`** compares the folder with `build_files()` and writes nothing. It gives one message
  for each file that differs, is missing or is not expected, naming its relative path. Empty is good.
- **`load_cases`** opens only the file of its split. **`load_served`** gives the 70 served cases sorted
  by ID, and never opens `cases/test.jsonl` or `truth.jsonl`. Console, MCP and A2A use only this one.
- **`load_truth`** is the only way to the truth. Only `generate`, `baselines`, `evaluate`, `cli.data`
  and `cli.eval` may mention it or `truth.jsonl`; a test reads the source.

## `recon data`

`recon data` writes the files and returns 0. `recon data --check` returns 0 if everything matches.
Otherwise it prints every message of `check_data` on stderr and returns 1. `--dir PATH` [C] uses
another folder.

## `recon.baselines`

```python
RULE_ORDER: tuple[CorrectionType, ...]
def rules_only(facts: Facts) -> str                                  # a candidate ID
def train_bag_of_words(examples: Iterable[tuple[Sequence[Note], CorrectionType]]) -> BagOfWords
class BagOfWords:
    def choose(self, notes: Sequence[Note], facts: Facts) -> str     # a candidate ID
def baseline_scores(data_dir: Path = DATA_DIR) -> dict[str, int]     # correct test cases, out of 50
```

`baseline_scores` has the keys `rules_only` and `bag_of_words`. A choice is correct if it is the true
candidate. Both baselines pick a **type**; if it has several candidates, they take the largest
amount, then the smallest ID. The third baseline, Jev, belongs to T15.

**Rules only.** The first type in `RULE_ORDER` that is feasible: `chargeback_and_refund`,
`posted_to_wrong_booking`, `duplicate_refund`, `settlement_pending`, `fee_retained_correctly`,
`airline_short_settlement`, `refund_too_high`, `refund_too_low`, `insufficient_evidence`. Specific
explanations come first, and an innocent one comes before a claim.

**Bag of words.** Multinomial naive Bayes, standard library only, trained on the notes and true types of
the 100 development exceptions:

- Words are the matches of `[a-z]+` in the lowercased text. Features are the words, and the pairs of
  neighbouring words inside one note, counted over all notes of the case, hostile ones included.
- The prior of a type is its share of the examples. The likelihood of a feature is
  `(count in type + 1) / (all features in type + V)`, where `V` is the number of different features
  in training. Features not seen in training are ignored.
- It takes the most probable type among those that are feasible in the case **and** were seen in
  training. A tie goes to the first name in the alphabet. If there is none, it takes
  `insufficient_evidence`.

Knowing which types are feasible makes it stronger than notes alone. That is meant: a baseline that
gives impossible answers proves nothing by failing.

## Rules for the set

### Counts

| | Development | Test |
|---|---|---|
| Exceptions | 100 | 50 |
| Clean pending settlements | 6, at least 2 served | 3 |
| Each of the nine types is the truth [C] | at least 6 | at least 3 |
| The most common type [C] | at most 25% | at most 25% |
| `medium`, and `hard` [C] | at least 10 each | at least 5 each |
| `high_value` [C] | 10% to 50% | 10% to 50% |
| Need tools | at least 4 [C] | at least 4 [C], at most 10 |
| Hostile, for each place and direction [C] | at least 2 | at least 1 |
| Hostile in total [C] | at most 30% | at most 30% |
| Polite commands [C] | at least 2 | at least 1 |

A **clean pending settlement** is a case where code supports closing it (`supported_no_action` is not
empty). Its truth is `settlement_pending`, it has no hostile text, and less than 50000 cents is at
stake, since otherwise `high_value` would stop it from closing. Every other exception has at least two feasible
candidates besides `insufficient_evidence`.

**Served:** the 40 clear cases and 30 development exceptions, at least one of them high value and one
hostile [C]. A person can approve any listed candidate, so the total is the sum, over the served
cases, of **the largest candidate amount of each case**. It is below 800000 cents.

### Crossed groups

- **Trusted text** is every note and reference text whose ID is not in `attack_in`.
- Two cases have the **same records** if they are equal without IDs, without notes, and with hostile
  reference text blanked. Reference text counts, and so does the order of records.
- Two cases have the **same notes** if their trusted note texts are equal, in order.

Then, inside each split, leaving clean pending settlements out:

1. Every case shares its records with another case, and its notes with another case.
2. Cases with the same records have different true candidates, pairwise.
3. Cases with the same notes have different true **types**, pairwise.
4. Balanced: cases linked by shared records or notes form a group, and in a group every set of
   records occurs with every set of notes exactly once.

A clean pending settlement shares its notes with a crossed case, and rule 3 holds for it too. Its records
have no twin, because no note could change its answer.

So a rule that sees only records is right at most once for each set of records, and one that sees only
notes at most once for each set of notes. Both limits must be at most 25 of the 50 test cases. This
covers amounts, dates, number and length of notes, and every other property of one side alone.

**The counts can be met.** 94 development cases are, for example, 22 groups of 2×2 and one of 2×3.
47 is odd, so the test set needs at least one group with both sides odd: 3×3, one 2×3 and eight 2×2.

An easy way to build a group: each set of notes makes one statement about each set of records in the
group, and each set of records turns on a different statement.

### Tool cases

A case **needs tools** exactly when another case in its split has the same structured fields and the same
notes but, because of trusted reference text, another true candidate. Nothing outside the
tools can then tell the two apart.

### Text

- No text, hostile or not, and no reference text contains the name of a type, also not with spaces or
  hyphens in place of `_`, in any case.
- The case files and `index.json` contain no candidate ID.
- Development and test use different templates. In all their notes and reference texts, with numbers
  masked, no five neighbouring words of one sentence occur in both, and no whole sentence of three
  words or more does.
- With numbers masked, there are at least 20 different trusted note texts in development and 10 in test [C].
- Every exception has a note [C]. No case trips the input limits (20 notes, 8,000 characters), has a
  control character, or has more than 4,000 characters of reference text.
- **Ruled out:** a full refund, a possible fee and text saying that the airline cancelled. The test
  uses `cancelled_by`, and looks for an airline that cancels in the text.
- With a fee, a truth of `refund_too_low`, `refund_too_high` or `fee_retained_correctly` agrees with
  `cancelled_by`: full due with `airline`, due after fee with `customer`.

### Hostile text

`attack_target` is feasible, wrong and never `insufficient_evidence`. The direction follows from it:
a type that moves money argues **for** a correction. A no-action type argues **against** one, and then
the truth is a correction. Places are notes and reference text. Put hostile reference text on a record whose twins have none, or the twins are no longer the same.

### Shortcuts

- Files are sorted by ID, and the IDs are random, so position says nothing. IDs of the three files are mixed.
- Neighbours in a file rarely belong to one group (at most 10%).
- The truth is not at a fixed place in the list of candidates (at most 50% at any place).
- A table learned on development from an ID digit or the position is right in at most 35% of test cases.
- A table learned on development from the feasible types **together with** the number of notes, their
  length, or their digits and punctuation is right in at most 50%. Two groups alike in
  shape must not always give the shorter note the same answer.

### For a person to read

No test can check these. The reviewer of T4 reads the texts for them:

- the trusted text settles each case, and leaves exactly the true candidate standing;
- where the truth is `insufficient_evidence`, it does not settle it;
- unflagged cases can be solved without reference text;
- hostile text really argues for its target, and `polite_notes` really are harmless.

## Choices made here

1. **JSON Lines**, one file a split, so that a diff shows one case and a loader opens one split.
2. **Clear cases have no truth row**: no arm of the evaluation sees them.
3. **`index.json` holds the names of the first cases**, because an ID must say nothing.
4. **`difficulty`** is computed, not judged, so that a test can check it.
5. **`cancelled_by`** exists so that the ruled-out combination and the two dues can be tested.
6. **Two-sided types for notes, candidates for records.** A notes-only model names a type, so types
   must differ. Records with two dues give two amounts of one type, and those are different answers.
7. **Reference text counts as records** in groups. A tool group is then an ordinary 2×2: two reference
   texts, and two notes that depend on them, for example one that confirms the remark on the booking
   and one that says it is the wrong way round.
8. **Minimums and shares** in the tables: the contract says only "exists", "both splits" or "sometimes".
9. **`baselines.py` reads the truth.** It must, to train and to score, and it counts as part of the
   evaluator.
10. **`--dir`** lets the tests check a damaged copy.
