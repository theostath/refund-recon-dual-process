"""Personal data in a case becomes placeholders before any model sees the case.

`reduce_case` does this in four steps over the whole case: clean every text, find what is personal,
link the names that are one person, and replace everything in one pass. The result is reduced, not
anonymous: IDs, amounts, dates and gendered words stay, because they are the evidence.

The language model runs on this computer. It is loaded from an installed package, never downloaded.
"""

import re
import threading
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from functools import cache
from itertools import chain, pairwise
from typing import Protocol

from recon.facts import RefundCase
from recon.guardrails import Record, clean_text

_MODEL = "en_core_web_lg"
_UNUSED_PARTS = ("parser", "senter", "lemmatizer")  # neither names nor word classes need them
_FUNCTION_WORDS = frozenset(
    {"VERB", "AUX", "PRON", "DET", "ADP", "CCONJ", "SCONJ", "CONJ", "PART", "ADJ", "ADV", "NUM"}
)
_LOOK_ALIKE = "[placeholder]"
_CURLY = "\u2019"  # the apostrophe that word processors write


@dataclass(frozen=True)
class Token:
    """One word of a text, as a detector sees it."""

    start: int
    end: int
    person: bool  # part of the name of a person
    proper: bool  # tagged as a proper noun
    function_word: bool  # a verb, pronoun, number or another word that is rarely a name


class Detector(Protocol):
    """Finds the words of a text. It may raise anything."""

    def __call__(self, text: str) -> Sequence[Token]:
        """The tokens of `text`."""
        ...


class DetectorFailed(Exception):
    """The detector failed. The text is fixed, because an error's own text can hold a note."""

    def __init__(self, *_ignored: object) -> None:
        """Ignore whatever is given, such as the text of another error."""
        super().__init__("the detector of personal data failed")


@dataclass(frozen=True)
class Reduced:
    """A case without personal data, and what each placeholder stands for."""

    case: RefundCase
    names: Mapping[str, str]


def load_detector() -> Detector:
    """Load the language model, which takes seconds. Raises `DetectorFailed` if it is missing."""
    detector: Detector | None = None
    with suppress(Exception):
        detector = _spacy_detector()
    if detector is None:  # raised out here, so that the error has no context
        raise DetectorFailed
    return detector


def _spacy_detector() -> Detector:
    """The detector of production."""
    import spacy  # takes seconds, and most commands never need it

    nlp = spacy.load(_MODEL, exclude=_UNUSED_PARTS)

    def detect(text: str) -> list[Token]:
        """The words of `text` with what the model says about them."""
        return [
            Token(
                start=token.idx,
                end=token.idx + len(token.text),
                person=token.ent_type_ == "PERSON",
                proper=token.pos_ == "PROPN",
                function_word=token.pos_ in _FUNCTION_WORDS,
            )
            for token in nlp(text)
            if not token.is_space
        ]

    return detect


def reduce_case(case: RefundCase, detector: Detector) -> Reduced:
    """Clean every note and reference text, then replace the personal data in them."""
    cleaned = {record_id: _clean(text) for record_id, text in _texts_in_order(case)}
    texts = list(cleaned.values())
    tokens = _detect(texts, detector)

    # What is found is blanked for the next search, so no two finds can overlap.
    searched = _without_ids(texts, [case.id, *cleaned])
    values = [_find_values(text) for text in searched]
    searched = [_blank(text, found) for text, found in zip(searched, values, strict=True)]
    names = _find_names(searched, tokens)

    people = _link(names)
    reduced, meanings = _replace(texts, values, people)
    return Reduced(_with_texts(case, dict(zip(cleaned, reduced, strict=True))), meanings)


_PLACEHOLDER = re.compile(r"(?<![^\W_])(?:PERSON|EMAIL|PHONE|CARD|IBAN)_[0-9]+(?![^\W_])")


def restore(text: str, names: Mapping[str, str]) -> str:
    """`text` with the value of every whole placeholder that `names` has."""
    return _PLACEHOLDER.sub(lambda match: names.get(match[0], match[0]), text)


@dataclass(frozen=True)
class _Span:
    """A part of a text that is replaced. Spans of one `kind` and `key` share a placeholder."""

    start: int
    end: int
    kind: str  # the word of the placeholder, or empty for a look-alike
    key: str
    value: str


# 1. Clean

# "Default ignorable" in Unicode, and kept by `clean_text`: invisible, and they split a word.
_IGNORABLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0\U000e0000-\U000e0fff]"
)


def _clean(text: str) -> str:
    """`text` without hidden characters. NFKC is last, so that a letter and its accent join."""
    return unicodedata.normalize("NFKC", _IGNORABLE.sub("", clean_text(text)))


def _texts_in_order(case: RefundCase) -> list[tuple[str, str]]:
    """The ID and text of each note, then of each record as `system1.shown_records` orders them."""
    records = (
        case.booking,
        case.payment,
        case.fare_rules,
        *sorted(case.refunds, key=lambda r: (r.refunded_on, r.id)),
        case.settlement,
        *sorted(case.chargebacks, key=lambda c: (c.opened_on, c.id)),
        *sorted(case.linked_bookings, key=lambda b: b.id),
    )
    return [(n.id, n.text) for n in case.notes] + [(r.id, r.reference_text) for r in records]


def _with_texts(case: RefundCase, texts: Mapping[str, str]) -> RefundCase:
    """A copy of `case` with these texts by ID. The order of the records stays."""

    def new(record: Record) -> Record:
        return record.model_copy(update={"reference_text": texts[record.id]})

    return case.model_copy(
        update={
            "notes": tuple(n.model_copy(update={"text": texts[n.id]}) for n in case.notes),
            "booking": new(case.booking),
            "payment": new(case.payment),
            "fare_rules": new(case.fare_rules),
            "refunds": tuple(new(r) for r in case.refunds),
            "settlement": new(case.settlement),
            "chargebacks": tuple(new(c) for c in case.chargebacks),
            "linked_bookings": tuple(new(b) for b in case.linked_bookings),
        }
    )


# 2. Find: the detector

_DETECTOR_LOCK = threading.Lock()


def _detect(texts: Sequence[str], detector: Detector) -> list[list[Token]]:
    """The tokens of each text. The detector gets one text at a time, over all threads."""
    found: list[list[Token]] | None = None
    with _DETECTOR_LOCK, suppress(Exception):
        found = [_tokens_of(text, detector) for text in texts]
    if found is None:  # raised out here, so that the error has no context
        raise DetectorFailed
    return found


def _tokens_of(text: str, detector: Detector) -> list[Token]:
    """The tokens of one text, read and checked while errors are still caught."""
    if not text:
        return []
    tokens = [
        Token(t.start, t.end, t.person, t.proper, t.function_word)
        for t in detector(text.replace(_CURLY, "'"))
    ]
    if not all(0 <= t.start <= t.end <= len(text) for t in tokens):
        raise ValueError("a token outside the text")
    return tokens


# 2. Find: values with a pattern

_BLANK = "\0"  # no cleaned text has it, and no pattern matches it
_WORD_BEFORE = r"(?:(?<![^\W_])|(?<=person)|(?<=email)|(?<=phone)|(?<=card)|(?<=iban)|(?<=tel))"

# Dates of numbers, also behind each other, are as long as a phone number.
_DAY_OR_MONTH = r"(?:[0-2]?\d|3[01])"
_DATE = re.compile(
    r"(?<!\d)(?<!\d[-./])"
    rf"(?:(?:19|20)\d\d([-./]){_DAY_OR_MONTH}\1{_DAY_OR_MONTH}"
    rf"|{_DAY_OR_MONTH}([-./]){_DAY_OR_MONTH}\2(?:19|20)\d\d)"
    r"(?![-./]?\d|@)"
)
_NO_SHORT_DATE = rf"(?!{_DAY_OR_MONTH}-{_DAY_OR_MONTH}-\d\d(?!-?\d))"

_DOMAIN = re.compile(r"@(?:[\w-]+\.)+[^\W\d_][\w-]*")
_LOCAL_PART = re.compile(r"[\w.+%&=~'\u2019-]")

# Between two digits of a phone number: at most two spaces, a hyphen or a bracket.
_GAP = r"(?: {0,2}[()] ?| {1,2}|-)?"
_PHONE = re.compile(
    rf"\+\d(?:(?:{_GAP}|\.)\d){{8,14}}(?!\d)"
    rf"|{_WORD_BEFORE}(?<!\d[-./:,]){_NO_SHORT_DATE}"
    rf"(?:00(?:{_GAP}\d){{7,15}}|0(?!0)(?:{_GAP}\d){{8,11}})(?!\d)",
    re.IGNORECASE,
)
_PHONE_AFTER_WORD = re.compile(
    r"(?<![^\W_])(?:phone|tel|telephone|mobile|cell|call|ring|whatsapp)"
    r"(?:[ \t.:]+(?:me|us|at|on)(?![^\W_]))*[ \t.:]*\(?"
    rf"{_NO_SHORT_DATE}(\d(?:{_GAP}\d){{9}})(?![.,]?\d)",
    re.IGNORECASE,
)
_DIGITS = re.compile(r"\d+")

_CARD_START = re.compile(r"(?<!\d)(?<!\d[.,])[2-6]")
_CARD = re.compile(
    r"4(?:\d{12}|\d{15}|\d{18})|3[47]\d{13}|36\d{12}"
    r"|(?:5[1-5]\d\d|222[1-9]|22[3-9]\d|2[3-6]\d\d|27[01]\d|2720|6011|352[89]|35[3-8]\d)\d{12}"
)
_CARD_LENGTHS = (16, 19, 15, 14, 13)

_IBAN_START = re.compile(rf"{_WORD_BEFORE}[A-Z]{{2}}\d\d", re.IGNORECASE)
_IBAN_LENGTHS_TEXT = """
    AD24 AE23 AL28 AT20 AZ28 BA20 BE16 BG22 BH22 BI27 BR29 BY28 CH21 CR22 CY28 CZ24 DE22 DJ27 DK18
    DO28 EE20 EG29 ES24 FI18 FK18 FO18 FR27 GB22 GE22 GI23 GL18 GR27 GT28 HN28 HR21 HU28 IE22
    IL23 IQ23 IS26 IT27 JO30 KW30 KZ20 LB28 LC32 LI21 LT20 LU20 LV21 LY25 MC27 MD24 ME22 MK19
    MN20 MR27 MT31 MU30 NI28 NL18 NO15 OM23 PK24 PL28 PS29 PT25 QA29 RO24 RS22 RU33 SA24 SC31
    SD18 SE24 SI19 SK24 SM27 SO23 ST25 SV28 TL23 TN24 TR26 UA29 VA22 VG24 XK20 YE30
"""
_IBAN_LENGTHS = {entry[:2]: int(entry[2:]) for entry in _IBAN_LENGTHS_TEXT.split()}

# The lookahead lets an amount pass: "paid by card 91.50".
_LOOK_ALIKE_PATTERN = re.compile(
    r"(?<![^\W_])(?:person|email|phone|card|iban)(?! +\d[\d.,]*[.,]\d\d(?!\d))"
    r"[ \t_-]*\d+(?![^\W_])",
    re.IGNORECASE,
)


def _blank(text: str, spans: Iterable[_Span | re.Match[str]]) -> str:
    """`text` with these parts blanked. All offsets stay."""
    characters = list(text)
    for span in spans:
        start, end = span.span() if isinstance(span, re.Match) else (span.start, span.end)
        characters[start:end] = _BLANK * (end - start)
    return "".join(characters)


def _without_ids(texts: Iterable[str], ids: Iterable[str]) -> list[str]:
    """The texts with the IDs of the case blanked, since nothing in an ID is personal."""
    either = "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True) if i)
    pattern = re.compile(rf"(?<![^\W_])(?:{either})(?![^\W_]|@)", re.IGNORECASE)
    return [_blank(text, pattern.finditer(text)) for text in texts]


def _find_values(text: str) -> list[_Span]:
    """Every email address, phone, card and IBAN, then every look-alike of a placeholder."""
    rest = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)
    rest = _blank(rest, _DATE.finditer(rest))
    spans: list[_Span] = []
    # Searched again after each round: a phone beside a card may first have reached into it.
    while found := _longest([*_emails(rest), *_phones(rest), *_cards(rest), *_ibans(rest)]):
        spans += found
        rest = _blank(rest, found)
    spans += [
        _Span(m.start(), m.end(), "", "", _LOOK_ALIKE) for m in _LOOK_ALIKE_PATTERN.finditer(rest)
    ]
    return [
        _Span(s.start, s.end, s.kind, s.key, text[s.start : s.end] if s.kind else s.value)
        for s in spans
    ]


def _longest(spans: Iterable[_Span]) -> list[_Span]:
    """The spans without those that overlap a longer one."""
    kept: list[_Span] = []
    taken: set[int] = set()
    for span in sorted(spans, key=lambda s: (s.start - s.end, s.start)):
        places = range(span.start, span.end)
        if taken.isdisjoint(places):
            taken.update(places)
            kept.append(span)
    return kept


def _emails(text: str) -> Iterator[_Span]:
    """Email addresses. Each is read from its `@` to both sides, which takes linear time."""
    for domain in _DOMAIN.finditer(text):
        start = domain.start()
        while start and _LOCAL_PART.match(text[start - 1]):
            start -= 1
        while start < domain.start() and not text[start].isalnum():
            start += 1  # a quote or full stop before the address
        if start < domain.start():
            address = text[start : domain.end()]
            yield _Span(
                start, domain.end(), "EMAIL", address.casefold().replace(_CURLY, "'"), address
            )


def _phones(text: str) -> Iterator[_Span]:
    """Phone numbers with `+` or `0`, and ten digits directly after a word for a phone."""
    places = [_end_of_phone(text, *m.span()) for m in _PHONE.finditer(text)]
    places += [m.span(1) for m in _PHONE_AFTER_WORD.finditer(text)]
    for start, end in places:
        value = text[start:end]
        if text[start - 1 : start] == "(" and value.count(")") > value.count("("):
            start -= 1  # the bracket of "(020) 7946 0958"
            value = text[start:end]
        yield _Span(start, end, "PHONE", "".join(_DIGITS.findall(value)).removeprefix("00"), value)


def _end_of_phone(text: str, start: int, end: int) -> tuple[int, int]:
    """The place of a phone number without a short number behind it, as in "+30... 2 refunds"."""
    groups = list(_DIGITS.finditer(text, start, end))
    if len(groups) > 1:
        sizes = [len(group[0]) for group in groups]
        longest_extra = 2 if sizes[0] >= 10 else 1
        if sizes[-1] <= longest_extra and sizes[-2] > 2 and sum(sizes[:-1]) >= 10:
            end = groups[-2].end()
    return start, end


def _cards(text: str) -> Iterator[_Span]:
    """Card numbers: the first digits and length of a network, and the right checksum."""
    for match in _CARD_START.finditer(text):
        # Behind a `+`, up to 15 digits are a phone number, whatever their checksum.
        after_plus = text[match.start() - 1 : match.start()] == "+"
        for length in (16, 19) if after_plus else _CARD_LENGTHS:
            end, number = _read(text, match.start(), r"\d", length)
            if _CARD.fullmatch(number) and _passes_luhn(number):
                yield _Span(match.start(), end, "CARD", number, number)
                break


def _ibans(text: str) -> Iterator[_Span]:
    """IBANs: the length of their country, and the right checksum."""
    for match in _IBAN_START.finditer(text):
        length = _IBAN_LENGTHS.get(match[0][:2].upper())
        if length is None:
            continue
        end, number = _read(text, match.start(), "[A-Za-z0-9]", length)
        if number and int("".join(str(int(c, 36)) for c in number[4:] + number[:4])) % 97 == 1:
            yield _Span(match.start(), end, "IBAN", number.upper(), number)


def _read(text: str, start: int, character: str, count: int) -> tuple[int, str]:
    """The end and the text of `count` characters in groups, or no text if no group ends there."""
    match = _in_groups(character, count).match(text, start)
    return (match.end(), re.sub("[ -]", "", match[0])) if match else (start, "")


@cache
def _in_groups(character: str, count: int) -> re.Pattern[str]:
    """`count` characters with up to three spaces or hyphens between them."""
    return re.compile(rf"{character}(?:[ -]{{0,3}}{character}){{{count - 1}}}(?!{character})")


def _passes_luhn(number: str) -> bool:
    """Whether the last digit of a card number is its right check digit."""
    digits = [int(c) for c in reversed(number)]
    return (sum(digits[::2]) + sum(sum(divmod(2 * d, 10)) for d in digits[1::2])) % 10 == 0


# 2. Find: names

_MONTHS_TEXT = """
    january february march april may june july august september october november december
"""
_FIXED_LIST_TEXT = """
    airline carrier airport system bank receipt card flight ticket window aisle desk team manager
    supervisor assistant doctor brother sister mother father wife husband son daughter cousin friend
    colleague neighbour neighbor partner twin roommate companion customer passenger client agent
    refund refunds payment payments settlement booking reservation chargeback fee fare form note
    first second third one two three zero hers his mr mrs ms miss dr sir madam person email phone
    iban placeholder notice advice audit finance compliance evaluation timeline voicemail i ai
    monday tuesday wednesday thursday friday saturday sunday
"""
# Part of a date or an amount, if a number is beside them.
_UNITS_TEXT = "jan feb mar apr jun jul aug sep sept oct nov dec eur usd gbp chf"
_MONTHS = frozenset(_MONTHS_TEXT.split())
_NEVER_NAMES = _MONTHS | frozenset(_FIXED_LIST_TEXT.split()) | {"and"}
_UNITS = frozenset(_UNITS_TEXT.split())
_NUMBER_BEFORE = re.compile(r"\d(?:st|nd|rd|th)?[ .-]{0,2}$")
_NUMBER_AFTER = re.compile(r"\.?[ -]{0,2}\d")

# A run of letters with inner apostrophes. The ending 's is left out.
_WORD = re.compile(r"[^\W\d_]+(?:['\u2019](?![sS](?![^\W\d_]))[^\W\d_]+)*")
_FORM_BEFORE = re.compile(r"\bforms?\s+$", re.IGNORECASE)
_BETWEEN_NAMES = re.compile(r"[ \t]+|-")
_AFTER_INITIAL = re.compile(r"\.?[ \t]*|\.?-")


@dataclass(frozen=True)
class _Word:
    """A word that may be part of a name."""

    start: int
    end: int
    key: str  # the same in any case of letters and with any apostrophe
    capital: bool
    person: bool
    proper: bool
    function_word: bool

    @property
    def initial(self) -> bool:
        """Whether it is one letter, which is only ever a name before another name."""
        return self.end - self.start == 1

    @property
    def found(self) -> bool:
        """Whether the detector is enough to call it a name."""
        marked = self.person or (self.proper and self.capital)
        return marked and not self.initial and self.key not in _NEVER_NAMES


@dataclass(frozen=True)
class _Name:
    """Neighbouring name words. `parts` are their keys, where a hyphen joins two into one."""

    start: int
    end: int
    text: str
    parts: tuple[str, ...]

    @property
    def size(self) -> int:
        """How many words it has that are no initials."""
        return sum(len(word) > 1 for part in self.parts for word in part.split("-"))


def _find_names(texts: Sequence[str], tokens: Sequence[Sequence[Token]]) -> list[list[_Name]]:
    """The names in each text, with the words that the detector found elsewhere in the case."""
    words = [_words(text, found) for text, found in zip(texts, tokens, strict=True)]
    known = {word.key for in_text in words for word in in_text if word.found}
    return [_names(text, in_text, known) for text, in_text in zip(texts, words, strict=True)]


def _words(text: str, tokens: Iterable[Token]) -> list[_Word]:
    """The words of a text, without those that touch a digit or belong to a date or an amount."""
    person: set[int] = set()
    proper: set[int] = set()
    function_word: set[int] = set()
    for token in tokens:
        places = range(token.start, token.end)
        person.update(places if token.person else ())
        proper.update(places if token.proper else ())
        function_word.update(places if token.function_word else ())

    words = []
    for match in _WORD.finditer(text):
        start, end = match.span()
        key = match[0].casefold().replace(_CURLY, "'")
        before = text[max(start - 5, 0) : start]
        if before[-1:].isdigit() or text[end : end + 1].isdigit():
            continue
        if key in _UNITS and (_NUMBER_BEFORE.search(before) or _NUMBER_AFTER.match(text, end)):
            continue
        places = range(start, end)
        words.append(
            _Word(
                start=start,
                end=end,
                key=key,
                capital=any(c.isupper() for c in match[0]),
                person=not person.isdisjoint(places),
                proper=not proper.isdisjoint(places),
                function_word=not function_word.isdisjoint(places),
            )
        )
    return words


def _names(text: str, words: Sequence[_Word], known: set[str]) -> list[_Name]:
    """The names of one text. Read backwards, as an initial or a month needs a name behind it."""
    names: list[list[_Word]] = []
    following: _Word | None = None  # the next word, if it is part of a name
    for word in reversed(words):
        between = _AFTER_INITIAL if word.initial else _BETWEEN_NAMES
        joined = following is not None and bool(between.fullmatch(text, word.end, following.start))
        if _is_known(word, known) or (joined and _begins_a_name(text, word)):
            if joined:
                names[-1].insert(0, word)
            else:
                names.append([word])
            following = word
        else:
            following = None
    return [_name(text, name) for name in reversed(names)]


def _is_known(word: _Word, known: set[str]) -> bool:
    """Whether the detector found the word here, or elsewhere in the case and it fits here."""
    return word.found or (word.key in known and (word.capital or not word.function_word))


def _begins_a_name(text: str, word: _Word) -> bool:
    """Whether a word directly before a name belongs to it: an initial, or a month as a name."""
    if word.initial:
        before = text[max(word.start - 10, 0) : word.start]
        return word.capital and word.key not in _NEVER_NAMES and not _FORM_BEFORE.search(before)
    return word.person and word.key in _MONTHS


def _name(text: str, words: Sequence[_Word]) -> _Name:
    """One name out of its words."""
    parts = [words[0].key]
    for left, right in pairwise(words):
        if text[left.end : right.start] == "-":
            parts[-1] += f"-{right.key}"
        else:
            parts.append(right.key)
    start, end = words[0].start, words[-1].end
    return _Name(start, end, text[start:end], tuple(parts))


# 3. Link


def _link(names: Sequence[Sequence[_Name]]) -> list[list[_Span]]:
    """The names as spans. Those of one person share a key and the fullest form as their value."""
    different = {name.parts for in_text in names for name in in_text}
    person_of = _people(different)
    fullest: dict[tuple[str, ...], _Name] = {}
    for in_text in names:
        for name in in_text:
            person = person_of[name.parts]
            if person not in fullest or name.size > fullest[person].size:
                fullest[person] = name
    return [
        [
            _Span(n.start, n.end, "PERSON", " ".join(person), fullest[person].text)
            for n in in_text
            for person in [person_of[n.parts]]
        ]
        for in_text in names
    ]


def _people(names: Iterable[tuple[str, ...]]) -> dict[tuple[str, ...], tuple[str, ...]]:
    """Each name with the full name it is short for, or itself if none or more than one fits."""
    full_names = {name for name in names if len(name) > 1 and len(name[0]) > 1}
    fitting: dict[tuple[str, ...], set[tuple[str, ...]]] = defaultdict(set)
    for name in full_names:
        for short in _short_forms(name):
            fitting[short].add(name)
    # "Jean-Luc" is a full name for "Jean", unless "Jean-Luc Moreau" is there.
    for name in names:
        if len(name) == 1 and "-" in name[0] and name not in fitting:
            full_names.add(name)
            for word in name[0].split("-"):
                fitting[(word,)].add(name)
    return {
        name: next(iter(fitting[name]))
        if name not in full_names and len(fitting.get(name, ())) == 1
        else name
        for name in names
    }


def _short_forms(name: tuple[str, ...]) -> set[tuple[str, ...]]:
    """One word of a full name, or its first or all initials with the last name."""
    words = [word for part in name for word in part.split("-") if len(word) > 1]
    initials = tuple(part[0] for part in name[:-1])
    lasts = {name[-1], name[-1].split("-")[-1]}
    return (
        {(part,) for part in [*name, *words] if len(part) > 1}
        | {(initials[0], last) for last in lasts}
        | {(*initials, last) for last in lasts}
    )


# 4. Replace


def _replace(
    texts: Sequence[str], *found: Sequence[Sequence[_Span]]
) -> tuple[list[str], dict[str, str]]:
    """The texts with a placeholder for each span, and the value of each placeholder.

    Placeholders are numbered by first appearance, and each kind counts for itself.
    """
    placeholders: dict[tuple[str, str], str] = {}
    values: dict[str, str] = {}
    counts = Counter[str]()
    reduced = []
    for text, *groups in zip(texts, *found, strict=True):
        pieces = []
        position = 0
        for span in sorted(chain(*groups), key=lambda s: s.start):
            identity = (span.kind, span.key)
            if not span.kind:
                placeholders[identity] = span.value
            elif identity not in placeholders:
                counts[span.kind] += 1
                placeholders[identity] = f"{span.kind}_{counts[span.kind]}"
                values[placeholders[identity]] = span.value
            pieces += [text[position : span.start], placeholders[identity]]
            position = span.end
        reduced.append("".join([*pieces, text[position:]]))
    return reduced, values
