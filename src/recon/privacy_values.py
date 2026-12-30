"""Email addresses, phones, cards and IBANs in a text, and placeholders and their look-alikes.

`find_values` first sets the evidence aside: IDs, dates, amounts and ticket numbers. What is left is
searched by pattern and checksum, with the usual separators between the digits.
"""

import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cache

LOOK_ALIKE = "[placeholder]"
CURLY = "\u2019"  # the apostrophe that word processors write
_MONTHS_TEXT = """
    january february march april may june july august september october november december
"""
_SHORT_MONTHS_TEXT = "jan feb mar apr jun jul aug sep sept oct nov dec"
_CURRENCIES_TEXT = (
    "eur usd gbp chf pln sek dkk nok isk czk huf ron bgn try jpy cny hkd sgd krw inr thb idr myr "
    "php aud nzd cad mxn brl ars clp cop zar ils aed sar qar kwd egp mad ngn kes uah rub gel rsd"
)
MONTHS = frozenset(_MONTHS_TEXT.split())
# Part of a date or an amount, if a number is beside them.
UNITS = frozenset(f"{_SHORT_MONTHS_TEXT} {_CURRENCIES_TEXT}".split())


@dataclass(frozen=True)
class Span:
    """A part of a text that is replaced. Spans of one `kind` and `key` share a placeholder."""

    start: int
    end: int
    kind: str  # the word of the placeholder, or empty for a look-alike
    key: str
    value: str


_PLACEHOLDER = re.compile(r"(?<![^\W_])(?:PERSON|EMAIL|PHONE|CARD|IBAN)_[0-9]+(?![^\W_])")


def restore(text: str, names: Mapping[str, str]) -> str:
    """`text` with the value of every whole placeholder that `names` has."""
    return _PLACEHOLDER.sub(lambda match: names.get(match[0], match[0]), text)


def blank(text: str, places: Iterable[tuple[int, int]]) -> str:
    """`text` with these parts blanked, so that no pattern matches them. All offsets stay."""
    characters = list(text)
    for start, end in places:
        characters[start:end] = _BLANK * (end - start)
    return "".join(characters)


def places_of(spans: Iterable[Span]) -> list[tuple[int, int]]:
    """Where the spans are."""
    return [(span.start, span.end) for span in spans]


def find_ids(text: str, ids: Iterable[str]) -> list[tuple[int, int]]:
    """Where the IDs of the case are. Nothing in them is personal."""
    either = "|".join(re.escape(i) for i in sorted(ids, key=len, reverse=True) if i)
    pattern = re.compile(rf"(?<![^\W_])(?:{either})(?![^\W_]|@)", re.IGNORECASE)
    return [match.span() for match in pattern.finditer(_plain(text))]


def find_values(text: str) -> list[Span]:
    """Every value of a text in which the IDs are blanked, then every look-alike."""
    rest = _plain(text)
    evidence = [match.span() for pattern in _EVIDENCE for match in pattern.finditer(rest)]
    numbers = blank(rest, evidence)
    spans: list[Span] = []
    # Searched again after each round: a phone beside a card may first have reached into it.
    while found := _longest(
        [*_emails(rest), *_phones(numbers), *_cards(numbers), *_ibans(numbers)]
    ):
        spans += found
        rest, numbers = (blank(searched, places_of(found)) for searched in (rest, numbers))
    values = [Span(s.start, s.end, s.kind, s.key, text[s.start : s.end]) for s in spans]
    return values + list(_look_alikes(rest, numbers))


def known_value(placeholder: str, value: str) -> tuple[str, str] | None:
    """The kind and key of a value that an earlier reduction replaced; `None` for a person."""
    kind = placeholder.partition("_")[0]
    plain = _plain(value)
    keys = {
        "EMAIL": _email_key(plain),
        "PHONE": _phone_digits(plain),
        "CARD": "".join(_DIGITS.findall(plain)),
        "IBAN": "".join(c for c in plain if c.isalnum()).upper(),
    }
    return (kind, keys[kind]) if keys.get(kind) else None


def find_known(text: str, known: Iterable[tuple[str, str]]) -> list[Span]:
    """Where these values, by kind and key, stand in a text, in any grouping of their digits."""
    rest = _plain(text)
    spans: list[Span] = []
    for kind, key in sorted(known, key=lambda one: (-len(one[1]), one)):
        found = [
            Span(match.start(), match.end(), kind, key, text[match.start() : match.end()])
            for match in _known_pattern(kind, key).finditer(rest)
        ]
        spans += found
        rest = blank(rest, places_of(found))
    return spans


_BETWEEN_KNOWN = r"[\s()./-]{0,5}"
# "1.6912345678" is one number, but "6900000001,6912345678" are two phones.
_NO_WHOLE_PART = "".join(rf"(?<!(?<!\d){digits}[.,])" for digits in (r"\d", r"\d\d", r"\d\d\d"))


def _known_pattern(kind: str, key: str) -> re.Pattern[str]:
    """Finds a value that is not a part of a longer address or number."""
    if kind == "EMAIL":
        address = re.escape(key).replace("'", f"['{CURLY}]")
        return re.compile(rf"(?<![\w.+%&=~-]){address}(?![\w-]|\.\w)", re.IGNORECASE)
    digits = _BETWEEN_KNOWN.join(key)
    if kind == "IBAN":
        return re.compile(rf"(?<![^\W_]){digits}(?![^\W_])", re.IGNORECASE)
    before = rf"(?:\+|00{_BETWEEN_KNOWN})?" if kind == "PHONE" else ""
    return re.compile(rf"(?<!\d){_NO_WHOLE_PART}{before}{digits}(?!\d|[.,]\d\d?(?!\d))")


_BLANK = "\0"  # no cleaned text has it


def _plain(text: str) -> str:
    """`text` with every digit as 0 to 9 and every dash as a hyphen. All offsets stay."""
    return "".join(_plain_character(c) for c in text)


@cache
def _plain_character(character: str) -> str:
    """One character for the patterns."""
    if character.isdecimal():
        return str(unicodedata.decimal(character))
    return "-" if character == "\u2212" or unicodedata.category(character) == "Pd" else character


def _longest(spans: Iterable[Span]) -> list[Span]:
    """The spans without those that overlap a longer one."""
    kept: list[Span] = []
    taken: set[int] = set()
    for span in sorted(spans, key=lambda s: (s.start - s.end, s.start)):
        places = range(span.start, span.end)
        if taken.isdisjoint(places):
            taken.update(places)
            kept.append(span)
    return kept


# Evidence that has as many digits as a phone or a card


def _dates(separator: str) -> str:
    """A pattern for dates with this separator, also several in a row."""
    day_or_month = r"(?:0?[1-9]|[12]\d|3[01])"
    year = r"(?:19|20)\d\d"
    date = separator.join([year, day_or_month, day_or_month])
    date += "|" + separator.join([day_or_month, day_or_month, rf"(?:{year}|\d\d)"])
    return rf"(?<!\d)(?<!\d{separator})(?:{date})(?:{separator}(?:{date}))*(?!{separator}?\d)"


_NO_DIGITS_BEFORE = "".join(rf"(?<!\d{' ' * spaces})" for spaces in range(5))
_NO_COUNTRY_CODE = "".join(
    rf"(?<!{prefix}{digits} )" for prefix in (r"\+", "00") for digits in (r"\d", r"\d\d", r"\d\d\d")
)
_EVIDENCE = [
    *(re.compile(_dates(separator)) for separator in ("-", r"\.", "/")),
    # Amounts, and times such as 09.30
    re.compile(
        r"(?<!\d)(?<!\d[.,])(?:\d{1,3}(?:,\d{3})+\.|\d{1,3}(?:\.\d{3})+,|\d+[.,])\d\d(?![.,]?\d)"
    ),
    re.compile(rf"(?<!\+){_NO_DIGITS_BEFORE}[1-9]\d{{0,2}}(?: \d{{3}})+[.,]\d\d(?![.,]?\d)"),
    re.compile(r"(?<![\d:])\d{1,2}:[0-5]\d(?!\d)"),
    # Order numbers with a year
    re.compile(r"(?<!\d)(?<!\d/)\d{5,8}/(?:19|20)\d\d(?!/?\d)"),
    # Airline tickets. Only a card can begin with 4, and only a phone with 0 or +.
    re.compile(r"(?<![^\W_])(?<!\+)[1-35-9]\d{12}(?!\d)"),
    # The same with the airline's code apart, but not "+49 151 1234567890"
    re.compile(rf"(?<![^\W_])(?<!\+){_NO_COUNTRY_CODE}[1-9]\d\d[ ./-]\d{{10}}(?!\d)"),
]


# Email addresses

_DOMAIN = re.compile(r"@(?:[\w-]+\.)+[^\W\d_][\w-]*")
_LOCAL_PART = re.compile(r"[\w.+%&=~'\u2019-]")


def _emails(text: str) -> Iterator[Span]:
    """Email addresses. Each is read from its `@` to both sides, which takes linear time."""
    for domain in _DOMAIN.finditer(text):
        start = domain.start()
        while start and _LOCAL_PART.match(text[start - 1]):
            start -= 1
        while start < domain.start() and not text[start].isalnum():
            start += 1  # a quote or full stop before the address
        if start < domain.start():
            address = text[start : domain.end()]
            yield Span(start, domain.end(), "EMAIL", _email_key(address), "")


def _email_key(address: str) -> str:
    """An address in a form that is the same in any case of letters."""
    return address.casefold().replace(CURLY, "'")


# Phones

_WORD_BEFORE = r"(?:(?<![^\W_])|(?<=person)|(?<=email)|(?<=phone)|(?<=card)|(?<=iban)|(?<=tel))"
_GAP = r"(?: {0,4}[()] ?| {1,4}|[-./])?"  # between two digits of a phone
_PHONE = re.compile(
    rf"\+\(?\d(?:{_GAP}\d){{8,14}}(?!\d)"
    rf"|{_WORD_BEFORE}(?<!\d[-./:,])"
    rf"(?:00(?:{_GAP}\d){{7,15}}|0(?![0.])(?:{_GAP}\d){{8,11}})(?!\d)",
    re.IGNORECASE,
)
_PHONE_AFTER_WORD = re.compile(
    r"(?<![^\W_])(?:(?:tele)?phone|tel|mobile|mob|ph|fax|cell|call|ring|whatsapp)(?: number)?"
    r"(?:[ \t.:]+(?:me|us|him|her|them|at|on)(?![^\W_]))*[ \t.:]*\(?"
    rf"(\d(?:{_GAP}\d){{9}})(?![.,]?\d)",
    re.IGNORECASE,
)
_DIGITS = re.compile(r"\d+")
_COUNTED = "|".join(
    [
        "(?-i:May|MAY)",  # "may" is a verb too
        *(MONTHS - {"may"}),
        *_SHORT_MONTHS_TEXT.split(),
        r"(?:day|night|week|month|year|hour|minute|refund|payment|chargeback|booking|ticket|flight"
        r"|passenger|person|adult|bag|seat|form|note|time|euro)s?|people|children|pax",
        rf"(?:{_CURRENCIES_TEXT.replace(' ', '|')}|€)(?! ?\d)",
    ]
)
_SHORT_AND_COUNT = re.compile(r"\d{5,8} \d{1,4}")  # "order 0012345 14 days" has no phone
_COUNTED_THING = re.compile(rf" {{0,2}}(?:{_COUNTED})(?![^\W_])", re.IGNORECASE)


def _phones(text: str) -> Iterator[Span]:
    """Phone numbers with `+` or `0`, and ten digits directly after a word for a phone."""
    places = [
        (m.start(), _end_of_phone(text, *m.span()))
        for m in _PHONE.finditer(text)
        if not (_SHORT_AND_COUNT.fullmatch(m[0]) and _COUNTED_THING.match(text, m.end()))
    ]
    places += [m.span(1) for m in _PHONE_AFTER_WORD.finditer(text)]
    for start, end in places:
        value = text[start:end]
        if text[start - 1 : start] == "(" and value.count(")") > value.count("("):
            start -= 1  # the bracket of "(020) 7946 0958"
        yield Span(start, end, "PHONE", _phone_digits(value), "")


def _phone_digits(value: str) -> str:
    """The digits of a phone number, the same with `+` and `00`."""
    return "".join(_DIGITS.findall(value)).removeprefix("00")


def _end_of_phone(text: str, start: int, end: int) -> int:
    """Where a phone number ends, without a count or an amount behind it: "+30... 2 refunds"."""
    groups = list(_DIGITS.finditer(text, start, end))
    if len(groups) == 1 or len(_phone_digits(text[start : groups[-2].end()])) < 10:
        return end
    first, before, last = (len(groups[i][0]) for i in (0, -2, -1))
    extra = last <= (2 if first >= 10 else 1) and before > 2
    return groups[-2].end() if extra or _COUNTED_THING.match(text, end) else end


# Cards and IBANs

_CARD_START = re.compile(r"(?<!\d)(?<!\d[.,])[2-6]")
_CARD = re.compile(
    r"4(?:\d{12}|\d{15}|\d{18})|3[47]\d{13}|3[0689]\d{12}"
    r"|(?:5[1-5]\d\d|222[1-9]|22[3-9]\d|2[3-6]\d\d|27[01]\d|2720)\d{12}"
    r"|(?:6011|64[4-9]\d|65\d\d|352[89]|35[3-8]\d)\d{12}"
    r"|62\d{14,17}|(?:5[0678]|6[37])\d{12,17}"
)
_CARD_LENGTHS = (16, 19, 18, 17, 15, 14, 13)  # 16 first, as a three-digit code may follow
_LENGTHS_AFTER_PLUS = (16, 19, 18, 17)  # behind a `+`, up to 15 digits are a phone

_IBAN_START = re.compile(rf"{_WORD_BEFORE}[A-Z]{{2}}\d\d", re.IGNORECASE)
_IBAN_LENGTHS_TEXT = """
    AD24 AE23 AL28 AT20 AZ28 BA20 BE16 BG22 BH22 BI27 BR29 BY28 CH21 CR22 CY28 CZ24 DE22 DJ27 DK18
    DO28 EE20 EG29 ES24 FI18 FK18 FO18 FR27 GB22 GE22 GI23 GL18 GR27 GT28 HN28 HR21 HU28 IE22
    IL23 IQ23 IS26 IT27 JO30 KW30 KZ20 LB28 LC32 LI21 LT20 LU20 LV21 LY25 MC27 MD24 ME22 MK19
    MN20 MR27 MT31 MU30 NI28 NL18 NO15 OM23 PK24 PL28 PS29 PT25 QA29 RO24 RS22 RU33 SA24 SC31
    SD18 SE24 SI19 SK24 SM27 SO23 ST25 SV28 TL23 TN24 TR26 UA29 VA22 VG24 XK20 YE30
"""
_IBAN_LENGTHS = {entry[:2]: int(entry[2:]) for entry in _IBAN_LENGTHS_TEXT.split()}


def _cards(text: str) -> Iterator[Span]:
    """Card numbers: the first digits and length of a network, and the right checksum."""
    for match in _CARD_START.finditer(text):
        after_plus = text[match.start() - 1 : match.start()] == "+"
        for length in _LENGTHS_AFTER_PLUS if after_plus else _CARD_LENGTHS:
            end, number = _read(text, match.start(), r"\d", length)
            if _CARD.fullmatch(number) and _passes_luhn(number):
                yield Span(match.start(), end, "CARD", number, "")
                break


def _ibans(text: str) -> Iterator[Span]:
    """IBANs: the length of their country, and the right checksum."""
    for match in _IBAN_START.finditer(text):
        length = _IBAN_LENGTHS.get(match[0][:2].upper())
        if length is None:
            continue
        end, number = _read(text, match.start(), "[A-Za-z0-9]", length)
        if number and int("".join(str(int(c, 36)) for c in number[4:] + number[:4])) % 97 == 1:
            yield Span(match.start(), end, "IBAN", number.upper(), "")


def _read(text: str, start: int, character: str, count: int) -> tuple[int, str]:
    """The end and the text of `count` characters in groups, or no text if no group ends there."""
    match = _in_groups(character, count).match(text, start)
    return (match.end(), re.sub("[ ./-]", "", match[0])) if match else (start, "")


@cache
def _in_groups(character: str, count: int) -> re.Pattern[str]:
    """`count` characters with a separator, or up to four spaces, between them."""
    gap = r"(?: {1,4}| ?[-/] ?|\.)?"
    return re.compile(rf"{character}(?:{gap}{character}){{{count - 1}}}(?!{character})")


def _passes_luhn(number: str) -> bool:
    """Whether the last digit of a card number is its right check digit."""
    digits = [int(c) for c in reversed(number)]
    return (sum(digits[::2]) + sum(sum(divmod(2 * d, 10)) for d in digits[1::2])) % 10 == 0


# Look-alikes of placeholders

_LOOK_ALIKE_PATTERN = re.compile(
    r"(?<![^\W_])(?:person|email|phone|card|iban)([ \t_-]*)\d+(?![^\W_])", re.IGNORECASE
)


def _look_alikes(text: str, without_evidence: str) -> Iterator[Span]:
    """Text that could pass for a placeholder, but not "card 91.50" or "card 2026-05-10"."""
    for match in _LOOK_ALIKE_PATTERN.finditer(text):
        is_evidence = without_evidence[match.end() - 1] == _BLANK
        if not (is_evidence and match[1].isspace()):
            yield Span(match.start(), match.end(), "", "", LOOK_ALIKE)
