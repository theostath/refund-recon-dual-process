"""The cases of T13 with a person in their notes, and a detector that finds that person.

The test process and the worker process both import this module.
"""

import re

import t13_cases
from t13_cases import MARKER, SCRIPTS, Script

from recon.domain import Note
from recon.facts import RefundCase
from recon.privacy import Token

PERSON = "Zanthe Quillfeather"
# What a proposal says once names are replaced: neither the marker, the name nor the placeholder
# may reach a client.
EXPLANATION = f"PERSON_1 did not travel, so no fee may be kept. {MARKER}"

# System 2 is asked, and its proposal moves no money.
SCRIPTS["no money"] = Script(sure=False, choice="fee_retained_correctly")


def make_case(name: str) -> RefundCase:
    """The case of that name."""
    case = t13_cases.make_case(name)
    note = f"{PERSON} was told that the airline cancelled the flight. {MARKER}"
    return case.model_copy(update={"notes": (Note(id=f"note-{name}", text=note),)})


def detect(text: str) -> list[Token]:
    """The words of a text, of which only that person's name is one."""
    people = set(PERSON.split())
    return [
        Token(
            start=match.start(),
            end=match.end(),
            person=match[0] in people,
            proper=match[0] in people,
            function_word=False,
        )
        for match in re.finditer(r"\w+|[^\w\s]", text)
    ]
