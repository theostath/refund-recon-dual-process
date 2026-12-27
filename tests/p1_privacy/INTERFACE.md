# P1 interface

What the P1 tests assume of `src/recon/privacy.py`. `D-n` and `AC-Pn` are in
`specs/spec-privacy-latency-hallucination.md`. **[C]** marks a choice made here because the spec leaves
it open. Where the spec could be read in two ways, the reading that leaks least was taken.

The names, fields and signatures are those of P1 in the spec: `Token`, `Detector`, `DetectorFailed`,
`Reduced`, `load_detector`, `reduce_case`, `restore`. The tests build `Token` with keywords.

## Cleaning (D-1)

Every note and every `reference_text` goes through `clean_text`, loses the characters that Unicode calls
"default ignorable" (A-2, in `privacy.py`: U+034F, U+115F, U+1160, U+17B4-17B5, U+180B-180F, U+3164,
U+FE00-FE0F, U+FFA0, U+E0000-E0FFF) and those of A-14 (U+2800 and all for private use), and then goes
through NFKC. NFKC is last, so that a letter and its accent join after a hidden character between them
is gone. An emoji loses its selector and stays.

Patterns, IDs, look-alikes and the detector all work on that text. The detector gets it **before** any
replacement (D-3: one pass), with each `’` as `'` (A-3), so offsets are the same. The output and `names`
keep the `’`, and "D’Angelo" and "D'Angelo" are one person **[C]**. A text
without personal data changes by the cleaning only. An empty text need not reach the detector.

## Order of the numbers (D-4)

Notes in the order of `case.notes`, then the records in the order of `recon.system1.shown_records`:
booking, payment, fare rules, refunds by date and ID, settlement, chargebacks by date and ID, linked
bookings by ID. This is not always the order of the tuples, which must not change. Each kind counts for
itself.

## What is a name (D-2)

- A **word** is a run of letters, with inner apostrophes (`O'Brien`, straight or curly). The ending `'s`
  is never part of it, whether the detector marks it or not, in any case of letters.
- A word is a name if a token on it has `person`, in any case of letters, or `proper` and the word has a
  capital. A token may hold one word (`Jean`), a hyphenated one (`Jean-Luc`) or an initial with its full
  stop (`J.`); spaCy does all three.
- **Particles** (A-14), in any case of letters, belong to the name if a name word stands before and
  after them, with a space or hyphen between; several may follow each other ("Maria de la Cruz"). With a
  name on one side only they stay. They never spread, even where the detector marks them **[C]**.
- **Airline names** (A-8) in capitals: see below.
- Never a name: a word with a digit (but see A-9 below), a word of the fixed list (in any case of
  letters), any part of an ID of the case.
- The exception (A-1): a month in full that has `person` (`proper` is not enough), directly before a
  name word, with a space between, belongs to the name: "May Okoro", "Linnea May Farrow". It never
  spreads: "May" alone stays, marked or not, also where "May Okoro" is in the case. Weekdays have no
  exception.
- **[C]** `and` is never a name, even inside an entity: "Olga and Stefan Brennick" are two people
  (AC-P5). Other function words inside an entity count as the detector says, because spaCy calls the
  "Will" of "Will Mark" an auxiliary.
- **[C]** A month in short beside a number ("15 Feb", "Feb 15", "3 Sept 2026") is a date, and `EUR` or
  `USD` beside an amount belongs to the amount. The fixed list has neither, and AC-P2 needs both.
- A capital letter alone is an **initial** if it stands directly before a name, or before another
  initial that does **[C]**, with or without a full stop. It counts even where the detector missed it
  **[C]**. The letter after "form" is never one **[C]**: in "form R. Kirsten rang" the R is evidence. `I`
  is on the fixed list.

### Airline names (A-8)

`SURNAME/GIVEN` counts without the detector if a title follows (MR, MRS, MS, MISS, MSTR, CHD, INF, after
a space or joined to the given name) or a digit stands directly before it. Digit and title stay:
"NM1 PERSON_1", "1 PERSON_1 MR" (A-15). The person is "GIVEN SURNAME" for all links, and `names` has what was
written.

**[C]** Only in capitals, since "items/forms" ends in "ms". Not if a side is a word of the fixed list, a
month, `EUR` and its like, or "AND/OR": "MR/MRS", "REFUND AND/OR MR QUIST", "50EUR/NIGHT". Not if both
sides have three letters, a digit stands before and no title follows: "2ATH/LHR 14 May" is a route. So
"1LEE/KIM" needs the detector or a title. All of this is about A-8 alone: a detector that marks `ATH` as
a proper noun still has it replaced (A-7).

### Digits (A-9)

A run of at least four letters that touches a digit is a name if its token has `person` (`proper` is not
enough), or if the case has the word as a name elsewhere, under the rules for missed words. The token
may be "PETRAKIS2" or "PETRAKIS". The fixed list, months and IDs of the case stay.

Digits stay. **A placeholder of any kind never touches a letter or digit: a space goes between them**
(A-15). "PETRAKIS2" becomes "PERSON_1 2", because "PERSON_12" is another person, and `restore` finds
whole tokens only. This is the only character that is ever added.

## One name, one person (D-5)

- Name words with spaces, a hyphen, or the full stop of an initial between them are one name. Any other
  sign ends it: a full stop, `?`, `!`, `,`, `:`, `)` or a new line.
- A **full name** has two words or more, and the first is not an initial. Names are compared without
  regard to the case of letters **[C]**.
- One word of a full name, or an initial with the last name, gets the number of that full name if exactly
  one fits, wherever in the case the full name stands. If two fit, all mentions of the short form share
  one number of their own. "K. Petrakis" does not fit Jonas Petrakis.
- **Missed words**: a word of any name found in the case is replaced where the detector missed it, as a
  whole word. With a capital always; in lower case only if its token has no `function_word`. A single
  name spreads too (A-5). To lower case only words spread that have `person` somewhere in the case, in
  any case of letters, or are part of an airline name (A-13). Words of the fixed list never spread.
- `names` has an entry for every placeholder of every kind, and none for `[placeholder]`. The value is
  the cleaned text. For a person it is the form with the most words that are no initials; the first one
  wins between equals **[C]**.

## Patterns (D-3)

| Kind | Found | Stays |
|---|---|---|
| `EMAIL` | The whole address, with `.`, `+`, `-`, `_` and `'` before the `@`, in any script | |
| `PHONE` | `+` or `00` and at least 9 digits in all; or `0` and at least 9 digits. Brackets and the separators below may stand between them | Dates, also with a time or a second date behind them; IDs; "order 0012345" |
| `CARD` | Luhn, in groups or not, by network **[C]**: 4 (13, 16 or 19 digits), 51-55 and 2221-2720 (16), 34 and 37 (15), 36 (14), 6011 and 3528-3589 (16) | 13 digits that begin with anything but 4: airline tickets begin with 390, 220, 618 and so on, and one in ten passes Luhn |
| `IBAN` | Checksum, in groups of four or not, in any case of letters **[C]** | A wrong checksum |

- **Separators** (A-11) between digits of a phone, card or IBAN: one dash of any kind (U+2212 too
  **[C]**), a full stop, a slash, or up to four spaces. `+(30)` begins a phone.
- **What stays with them**: dates with a year of four or two digits, alone, in a row or as a range;
  times such as "09.30–10.45"; amounts with two decimals, in a row too, even if their digits pass Luhn;
  "order 0012345/2026" (five to eight digits, a slash and a year **[C]**); 13 digits together, which are
  never the beginning of a longer card **[C]**.
- **More cards** (A-12): 30, 36, 38, 39 (14 digits), 644-649 and 65 (16), 62 (16 to 19), and 50, 56-58,
  63, 67 (14 to 19). None has 13.
- **Behind a phone** (A-10) stay an amount (with decimals, or with €, EUR, USD, GBP or CHF beside it), a
  date, and a count before a word such as days or refunds **[C]**. "+33 6 12 34 56 78" is replaced
  whole.
- **Ten digits** (A-4), together or in groups with spaces or hyphens, are a `PHONE` directly after
  phone, tel, telephone, mobile, cell, call, ring, whatsapp, "phone number", mob, ph or fax (A-12), as
  whole words in any case of letters. Full stops, colons, "me", "us", "him", "her", "them", "at" and
  "on" may stand between, also several of them ("call me on", "tel.:") **[C]**. The ten end at the end
  of a group, so "mobile 6912345678 2 refunds" keeps its 2 **[C]**. Dates, amounts, and nine, eleven or
  thirteen digits stay there, and ten digits stay anywhere else.
- A value ends where its checksum fits: "GB82 … 32 PAID TODAY", two cards in a row, or a card with its
  three-digit code behind it are all found.
- Where matches overlap, the longest wins, also over names.
- **[C]** One value in two spellings (spaces, hyphens, case of letters) has one placeholder, and `names`
  has the first spelling.

**Not pinned**: a ticket number that begins with `00`, which can be taken for a phone (the known limit
of the spec); numbers in groups with a leading 0 and slashes, such as "0417/0418/0419", which look like
a phone; separators with spaces around them; airline names with a hyphen, an apostrophe or two given
names; "TERMS/CLAIMS" in capitals, which ends like a title; a second ten-digit number after "or"; a
number behind a new line.

## Look-alikes (D-6)

The words person, email, phone, card and iban, in any case of letters, then any number of spaces, tabs,
`_` or `-`, or none, then a number in any digits of Unicode, become `[placeholder]`. No letter or digit
may stand directly before or after it, but `_` and `*` may. If the number is the start of a card or
phone number, the word stays and the number gets its placeholder. **[C]** No digit of a card or phone
number may be left over, whichever of the words is before it. Not covered: letters with spaces between
them ("P E R S O N 1"), a new line inside, and letters of other scripts that look Latin.

## `restore` (D-9)

Exact, case-sensitive, in one pass. A placeholder is whole if no letter or digit is directly beside it;
`_PERSON_1_` and `**PERSON_1**` are whole **[C]**. Without an entry it stays. Values are put in as they are.

## Failure and locks (D-8)

- Any `Exception` of the detector, a result that cannot be read as tokens, an error while the result is
  read, a token outside the text **[C]**, or a field that is not `int` or `bool` (A-14) becomes
  `DetectorFailed`, always with the same text, also when the detector raised a `DetectorFailed` of its
  own. `__cause__` **and** `__context__` are None, so `raise … from None` inside the `except` block is
  not enough.
- `reduce_case` itself holds the lock, so that any detector gets one text at a time, over all threads.
- `load_detector` raises the same error, without cause or context, if `en_core_web_lg` cannot be
  imported.

## Figures of AC-P1

A word is a run of letters in the cleaned text. A name word is one in `p1_labels.py`.

- **Found by the detector**: over the 122 distinct development texts, the share of the 173 name words
  that lie in a token with `person`, or `proper` with a capital. At least 98%.
- **Reduction**: over the 100 cases, texts repeated. Found is the share of the 357 name words that lie in
  a replaced range, at least 98%. The other words that lie in one are at most 0.5%.
- An initial directly before a name word is part of a name but no label. It counts on neither side. The
  spec counted it as an other word, which is where its 4 of 4,758 come from.

The tests print the figures. The hand-written set of AC-P1 is not here: it is written after the code.

## Known weakness that the spec accepts

A month as a last name ("Theresa May") stays, because A-1 covers only a month before a name word. So does
any other word of the fixed list in a full name ("Will Bank" becomes "PERSON_1 Bank"). An airline ticket
with its check digit has 14 digits; if it begins with 390 or 38, it can pass as a card of Diners.

## Words of the trade (A-17)

The fixed list also has the words in `TRADE_WORDS` of `test_amendments_2.py`. Other currency codes are
treated like `EUR`. The letter after "form", also with a colon, "no.", "#", a hyphen or another form letter
between, is no initial.
