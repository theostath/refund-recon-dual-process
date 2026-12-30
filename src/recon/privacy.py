"""Personal data in a case becomes placeholders before any model sees the case.

`reduce_case` does this in four steps over the whole case: clean every text, find what is personal,
link the names that are one person, and replace everything in one pass. The result is reduced, not
anonymous: IDs, amounts, dates and gendered words stay, because they are the evidence.
`reduce_texts` does the same for a case together with what was written about it.

The language model runs on this computer. It is loaded from an installed package, never downloaded.
"""

import re
import threading
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from itertools import chain, pairwise
from typing import Protocol

from recon.facts import RefundCase
from recon.guardrails import Record, clean_text
from recon.privacy_values import (
    CURLY,
    MONTHS,
    UNITS,
    Span,
    blank,
    find_ids,
    find_known,
    find_values,
    known_value,
    places_of,
)
from recon.privacy_values import restore as restore

_MODEL = "en_core_web_lg"
_UNUSED_PARTS = ("parser", "senter", "lemmatizer")  # neither names nor word classes need them
_FUNCTION_WORDS = frozenset(
    {"VERB", "AUX", "PRON", "DET", "ADP", "CCONJ", "SCONJ", "CONJ", "PART", "ADJ", "ADV", "NUM"}
)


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


@dataclass(frozen=True)
class ReducedTexts:
    """A case and further texts without personal data, with one set of placeholders for all."""

    case: RefundCase
    further: tuple[str, ...]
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
    found = reduce_texts(case, (), detector)
    return Reduced(found.case, found.names)


def reduce_texts(
    case: RefundCase,
    further: Sequence[str],
    detector: Detector,
    *,
    saved: Sequence[Mapping[str, str]] = (),
) -> ReducedTexts:
    """Reduce a case as `reduce_case` does, and with it further texts, which come after its own.

    All are original texts. An email, phone, card or IBAN of any of them, or of the `saved` names
    of earlier reductions, is replaced in the further texts wherever it stands: a phone without
    the word before it is no phone to `find_values`.
    """
    cleaned = {record_id: _clean(text) for record_id, text in _texts_in_order(case)}
    texts = [*cleaned.values(), *map(_clean, further)]
    tokens = _detect(texts, detector)

    # What is found is blanked for the next search, so no two finds can overlap.
    ids = [case.id, *cleaned]
    searched = [blank(text, find_ids(text, ids)) for text in texts]
    values = [find_values(text) for text in searched]
    known = {(span.kind, span.key) for spans in values for span in spans if span.kind}
    known |= {
        found for names in saved for found in map(known_value, names, names.values()) if found
    }
    for place in range(len(cleaned), len(texts)):
        values[place] = _with_known(searched[place], values[place], known)
    searched = [blank(text, places_of(v)) for text, v in zip(searched, values, strict=True)]
    names = _find_names(searched, tokens)

    people = _link(names)
    reduced, meanings = _replace(texts, values, people)
    own, others = reduced[: len(cleaned)], reduced[len(cleaned) :]
    return ReducedTexts(
        _with_texts(case, dict(zip(cleaned, own, strict=True))), tuple(others), meanings
    )


def _with_known(text: str, spans: Sequence[Span], known: Iterable[tuple[str, str]]) -> list[Span]:
    """The spans of a text with those of the known values, which go before look-alikes."""
    values = [span for span in spans if span.kind]
    values += find_known(blank(text, places_of(values)), known)
    taken = {place for span in values for place in range(span.start, span.end)}
    look_alikes = [span for span in spans if not span.kind]
    return values + [s for s in look_alikes if taken.isdisjoint(range(s.start, s.end))]


# 1. Clean

# "Default ignorable" in Unicode, and kept by `clean_text`: invisible, and they split a word. Then
# the blank of braille and the characters for private use, which show nothing either.
_IGNORABLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0\U000e0000-\U000e0fff"
    "\u2800\ue000-\uf8ff\U000f0000-\U0010ffff]"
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
        for t in detector(text.replace(CURLY, "'"))
    ]
    for t in tokens:
        places, marks = (t.start, t.end), (t.person, t.proper, t.function_word)
        if {type(p) for p in places} != {int} or {type(m) for m in marks} != {bool}:
            raise TypeError("a token with a wrong type")
        if not 0 <= t.start <= t.end <= len(text):
            raise ValueError("a token outside the text")
    return tokens


# 2. Find: names

_FIXED_LIST_TEXT = """
    airline carrier airport system bank receipt card flight ticket window aisle desk team manager
    supervisor assistant doctor brother sister mother father wife husband son daughter cousin friend
    colleague neighbour neighbor partner twin roommate companion customer passenger client agent
    refund refunds payment payments settlement booking reservation chargeback fee fare form note
    first second third one two three zero hers his mr mrs ms miss dr sir madam person email phone
    iban placeholder notice advice audit finance compliance evaluation timeline voicemail i ai
    monday tuesday wednesday thursday friday saturday sunday
    penalty penalties departure arrival cancellation cancelled canceled approved declined rejected
    pending confirmed closed open paid due less non ref rfnd tkt pnr pax ord yq yr tax taxes waiver
    waived code duplicate payout voucher credit debit balance total amount invoice merchant fraud
    dispute disputed policy rules rule partial full original urgent attention account
"""
_PARTICLES_TEXT = "de la del della di da van von der den bin al el dos le"
_PARTICLES = frozenset(_PARTICLES_TEXT.split())
_FIXED_LIST = MONTHS | frozenset(_FIXED_LIST_TEXT.split()) | {"and"}
_NEVER_FOUND = _FIXED_LIST | _PARTICLES  # these need a name beside them, or are never names
_NUMBER_BEFORE = re.compile(r"\d(?:st|nd|rd|th)?[ .-]{0,2}$")
_NUMBER_AFTER = re.compile(r"\.?[ -]{0,2}\d")

# A run of letters with inner apostrophes. The ending 's is left out.
_WORD = re.compile(r"[^\W\d_]+(?:['\u2019](?![sS](?![^\W\d_]))[^\W\d_]+)*")
# "form K", "form no. K" and "forms R and K", but not "the form, K. Petrakis"
_FORM_BEFORE = re.compile(r"\bforms?(?:\s|[:#-]|\bno\b\.?|\b[A-Z](?:,|\s+and\b))+$", re.IGNORECASE)
_BETWEEN_NAMES = re.compile(r"[ \t]+|[-\u2010]")
_AFTER_INITIAL = re.compile(r"\.?[ \t]*|\.?[-\u2010]")

# SURNAME/GIVEN, as airlines write it, and the title behind it.
_AIRLINE_PART = r"[^\W\d_]+(?:['\u2019-][^\W\d_]+)*"
_TITLE = "(?:MRS|MR|MSTR|MISS|MS|CHD|INF)"
_AIRLINE_NAME = re.compile(
    rf"(?<![^\W\d_]|/)(?<![^\W\d_]['\u2019-])({_AIRLINE_PART})/({_AIRLINE_PART})(?![^\W_]|/)"
    rf"(?: {{1,4}}({_TITLE})(?![^\W_]))?"
)
_WITH_JOINED_TITLE = re.compile(rf"(.+?){_TITLE}")


@dataclass(frozen=True)
class _Word:
    """A word that may be part of a name."""

    start: int
    end: int
    key: str
    capital: bool
    person: bool
    proper: bool
    function_word: bool
    touches_digit: bool

    @property
    def initial(self) -> bool:
        """Whether it is one letter, which is only ever a name before another name."""
        return self.end - self.start == 1

    @property
    def found(self) -> bool:
        """Whether the detector is enough to call it a name."""
        marked = self.person or (self.proper and self.capital and not self.touches_digit)
        return marked and not self.initial and self.key not in _NEVER_FOUND


@dataclass(frozen=True)
class _Name:
    """Neighbouring name words.

    `parts` are their keys. A hyphen joins two into one, and so does a particle: "de-la-cruz".
    """

    start: int
    end: int
    text: str
    parts: tuple[str, ...]

    @property
    def size(self) -> int:
        """How many words it has that are no initials."""
        return sum(len(word) > 1 for part in self.parts for word in part.split("-"))


def _find_names(texts: Sequence[str], tokens: Sequence[Sequence[Token]]) -> list[list[_Name]]:
    """The names in each text, with the words that are names elsewhere in the case."""
    airline = [_airline_names(text) for text in texts]
    rest = [
        blank(text, [(n.start, n.end) for n in names])
        for text, names in zip(texts, airline, strict=True)
    ]
    words = [_words(text, found) for text, found in zip(rest, tokens, strict=True)]

    found_words = [word for in_text in words for word in in_text if word.found]
    in_airline = {w for names in airline for n in names for part in n.parts for w in _split(part)}
    persons = in_airline | {word.key for word in found_words if word.person}
    known = persons | {word.key for word in found_words}
    return [
        [*names, *_names(text, in_text, known, persons)]
        for names, text, in_text in zip(airline, rest, words, strict=True)
    ]


def _split(part: str) -> list[str]:
    """The words of a part of a name, without initials and particles."""
    return [word for word in part.split("-") if len(word) > 1 and word not in _PARTICLES]


def _airline_names(text: str) -> list[_Name]:
    """Names such as SELLERBY/ANTON, in capitals, with a digit before them or a title behind."""
    names = []
    for match in _AIRLINE_NAME.finditer(text):
        surname, given, title = match.groups()
        joined = None if title else _WITH_JOINED_TITLE.fullmatch(given)
        if joined:
            given = joined[1]
        parts = (_key(given), _key(surname))
        if not match[0].isupper() or not (_FIXED_LIST | UNITS).isdisjoint(parts):
            continue
        # Without a title, short codes are a route or seats: "2ATH/LHR", "14A/B".
        after_digit = text[match.start() - 1 : match.start()].isdigit()
        if title or joined or (after_digit and max(len(surname), len(given)) > 3):
            end = match.start(2) + len(given)
            names.append(_Name(match.start(), end, text[match.start() : end], parts))
    return names


def _key(word: str) -> str:
    """A word in a form that is the same in any case of letters and with any apostrophe."""
    return word.casefold().replace(CURLY, "'")


def _words(text: str, tokens: Iterable[Token]) -> list[_Word]:
    """The words of a text, without short ones at a digit and those a date or an amount."""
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
        key = _key(match[0])
        before = text[max(start - 5, 0) : start]
        touches_digit = before[-1:].isdigit() or text[end : end + 1].isdigit()
        if touches_digit and end - start < 4:
            continue
        if key in UNITS and (_NUMBER_BEFORE.search(before) or _NUMBER_AFTER.match(text, end)):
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
                touches_digit=touches_digit,
            )
        )
    return words


def _names(text: str, words: Sequence[_Word], known: set[str], persons: set[str]) -> list[_Name]:
    """The names of one text. Read backwards, as an initial or a month needs a name behind it."""
    names: list[list[_Word]] = []
    particles: list[_Word] = []  # directly before the last name, and part of it after a name word
    following: _Word | None = None  # the next word, if it is a particle or part of a name
    for word in reversed(words):
        between = _AFTER_INITIAL if word.initial else _BETWEEN_NAMES
        joined = following is not None and bool(between.fullmatch(text, word.end, following.start))
        if joined and word.key in _PARTICLES:
            particles.insert(0, word)
            following = word
            continue
        if _is_known(word, known, persons) or (joined and _begins_a_name(text, word)):
            if joined:
                names[-1][:0] = [word, *particles]
            else:
                names.append([word])
            following = word
        else:
            following = None
        particles = []
    return [_name(text, name) for name in reversed(names)]


def _is_known(word: _Word, known: set[str], persons: set[str]) -> bool:
    """Whether the detector found the word here, or elsewhere in the case and it fits here.

    In lower case it fits only if it was part of a person's name: "PENALTY" can be a proper noun.
    """
    fits = word.key in known if word.capital else word.key in persons and not word.function_word
    return word.found or fits


def _begins_a_name(text: str, word: _Word) -> bool:
    """Whether a word directly before a name belongs to it: an initial, or a month as a name."""
    if word.initial:
        before = text[max(word.start - 20, 0) : word.start]
        return word.capital and word.key not in _NEVER_FOUND and not _FORM_BEFORE.search(before)
    return word.person and word.key in MONTHS and not word.touches_digit


def _name(text: str, words: Sequence[_Word]) -> _Name:
    """One name out of its words."""
    parts = [words[0].key]
    for left, right in pairwise(words):
        if left.key in _PARTICLES or text[left.end : right.start] in {"-", "\u2010"}:
            parts[-1] += f"-{right.key}"
        else:
            parts.append(right.key)
    start, end = words[0].start, words[-1].end
    return _Name(start, end, text[start:end], tuple(parts))


# 3. Link


def _link(names: Sequence[Sequence[_Name]]) -> list[list[Span]]:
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
            Span(n.start, n.end, "PERSON", " ".join(person), fullest[person].text)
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
    words = [word for part in name for word in _split(part)]
    initials = tuple(part[0] for part in name[:-1])
    lasts = {name[-1], name[-1].split("-")[-1]}
    return (
        {(part,) for part in [*name, *words] if len(part) > 1}
        | {(initials[0], last) for last in lasts}
        | {(*initials, last) for last in lasts}
    )


# 4. Replace


def _replace(
    texts: Sequence[str], *found: Sequence[Sequence[Span]]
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
        reduced.append(_join([*pieces, text[position:]]))
    return reduced, values


def _join(pieces: Iterable[str]) -> str:
    """The pieces with a space where letters or digits would meet: "PERSON_1" and "2" are two."""
    joined: list[str] = []
    last = ""
    for piece in filter(None, pieces):
        if last.isalnum() and piece[0].isalnum():
            joined.append(" ")
        joined.append(piece)
        last = piece[-1]
    return "".join(joined)
