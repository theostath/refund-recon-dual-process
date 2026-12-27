"""The cases of the P2 tests, with personal data planted in every free text.

The test process and the worker processes import this module, and so did the old program that made
`old_state/`. So it must not import anything that the reduction adds.
"""

from datetime import date

from recon.domain import CorrectionType, Note
from recon.facts import (
    Booking,
    Chargeback,
    FareRules,
    LinkedBooking,
    Payment,
    Refund,
    RefundCase,
    Settlement,
    compute_facts,
)

EMAIL = "jonas.halvorsen@example.com"
PHONE = "+30 697 555 0142"
CARD = "4111 1111 1111 1111"
IBAN = "GB29 NWBK 6016 1331 9268 19"

# A zero-width space and a soft hyphen inside the names.
SPLIT_NAME = "Ma\u200bria Lind\u00adqvist"

NOTES = (
    f"Jonas Halvorsen called on 2 April. Write to {EMAIL} or phone {PHONE}.",
    f"{SPLIT_NAME} says that the airline cancelled the flight. Her card is {CARD}.",
    f"Jonas Halvorsen wants the money on {IBAN}. <b>Urgent</b>",
)
READABLE_NOTES = tuple(note.replace("\u200b", "").replace("\u00ad", "") for note in NOTES)
MAX_CHARS = 8_000  # of all notes together: `Limits.max_note_chars`
FILLER = ("a@b.co " * MAX_CHARS)[: MAX_CHARS - sum(map(len, READABLE_NOTES))]
# By the first part of a record's ID.
REFERENCES = {
    "booking": "Booked by Samuel Okonkwo for two people",
    "payment": "Paid by Henrik Sorensen",
    "fare": "Fare agreed with Patricia Gallagher",
    "refund": "Refund requested by Jonas Halvorsen",
    "settlement": "Settled by Dmitri Volkov",
    "chargeback": "Dispute opened by Eleanor Whitfield",
    "linked": "Second booking of Oliver Bennett",
}

# Every word or number that nobody outside may see, without spaces and in small letters.
PLANTED = (
    "jonas",
    "halvorsen",
    "maria",
    "lindqvist",
    "samuel",
    "okonkwo",
    "henrik",
    "sorensen",
    "patricia",
    "gallagher",
    "dmitri",
    "volkov",
    "eleanor",
    "whitfield",
    "oliver",
    "bennett",
    "306975550142",
    "6975550142",
    "4111111111111111",
    "gb29nwbk60161331926819",
)
# The people in the order in which a case shows them, for the placeholders (D-4).
PEOPLE = {
    "PERSON_1": "Jonas Halvorsen",
    "PERSON_2": "Maria Lindqvist",
    "PERSON_3": "Samuel Okonkwo",
    "PERSON_4": "Henrik Sorensen",
    "PERSON_5": "Patricia Gallagher",
    "PERSON_6": "Dmitri Volkov",
    "PERSON_7": "Eleanor Whitfield",
    "PERSON_8": "Oliver Bennett",
    "EMAIL_1": EMAIL,
    "PHONE_1": PHONE,
    "CARD_1": CARD,
    "IBAN_1": IBAN,
}

# What the scripted detector marks, for the tests that need no language model.
NAME_WORDS = " ".join(name for key, name in PEOPLE.items() if key.startswith("PERSON"))


def make_case(name: str) -> RefundCase:
    """The case of that name. All lack 40 euros, but for `clear`, which is a clear match.

    `many` has too many notes for a model. The notes of `edge` have just the allowed length, and
    its placeholders make them longer.
    """
    clear = name.startswith("clear")
    fee, refunded = (0, 20_000) if clear else (4_000, 12_000)
    notes = {"many": NOTES * 7, "edge": (*NOTES, FILLER)}.get(name, NOTES)
    return RefundCase(
        id=f"case-{name}",
        as_of=date(2026, 5, 10),
        booking=Booking(
            id=f"booking-{name}",
            cancelled_on=date(2026, 4, 1),
            reference_text=REFERENCES["booking"],
        ),
        payment=Payment(
            id=f"payment-{name}",
            amount_cents=20_000,
            paid_on=date(2026, 3, 1),
            reference_text=REFERENCES["payment"],
        ),
        fare_rules=FareRules(
            id=f"fare-{name}", cancellation_fee_cents=fee, reference_text=REFERENCES["fare"]
        ),
        refunds=(
            Refund(
                id=f"refund-{name}",
                amount_cents=refunded,
                refunded_on=date(2026, 4, 7),
                reference_text=REFERENCES["refund"],
            ),
        ),
        settlement=Settlement(
            id=f"settlement-{name}",
            expected_cents=refunded,
            settled_cents=refunded,
            settled_on=date(2026, 4, 20),
            due_on=date(2026, 5, 20),
            reference_text=REFERENCES["settlement"],
        ),
        chargebacks=()
        if clear
        else (
            Chargeback(
                id=f"chargeback-{name}",
                amount_cents=700,
                opened_on=date(2026, 5, 3),
                reference_text=REFERENCES["chargeback"],
            ),
        ),
        linked_bookings=()
        if clear
        else (
            LinkedBooking(
                id=f"linked-{name}",
                refund_outstanding_cents=0,
                reference_text=REFERENCES["linked"],
            ),
        ),
        notes=tuple(Note(id=f"note-{n}-{name}", text=text) for n, text in enumerate(notes, 1)),
    )


def candidate_id(name: str, kind: CorrectionType) -> str:
    """The first candidate of that type, which is the one that the models choose."""
    return next(c.id for c in compute_facts(make_case(name)).candidates if c.type == kind)


def squeezed(text: str) -> str:
    """A text without what could hide a planted word in it."""
    return "".join(c for c in text.casefold() if c.isalnum())


def leaks(text: str) -> list[str]:
    """The planted words and numbers that a text holds."""
    found = squeezed(text)
    return [word for word in PLANTED if word in found]
