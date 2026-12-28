"""What the page says about a case and offers for a run, worked out by its own modules in Node.

`about.js` and `choice.js` touch no document, so they can be asked directly. How it looks is checked
in a browser.
"""

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from recon import console
from recon.facts import RefundCase, compute_facts
from recon.generate import load_served

STATIC = Path(console.__file__).parent / "static"
STORY = "case-f3f649a4"
PLANTED = "case-39522034"
Ask = Callable[[str, str, list[Any]], list[Any]]


@pytest.fixture(scope="module")
def ask(tmp_path_factory: pytest.TempPathFactory) -> Ask:
    """Call a function of one of the page's modules, once for each list of arguments."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    folder = tmp_path_factory.mktemp("page")
    shutil.copytree(STATIC, folder, dirs_exist_ok=True)
    (folder / "package.json").write_text('{"type": "module"}', encoding="utf-8")

    def call(module: str, function: str, calls: list[Any]) -> list[Any]:
        program = (
            f'import {{ {function} }} from "./{module}";\n'
            'import { readFileSync } from "node:fs";\n'
            'const calls = JSON.parse(readFileSync(0, "utf8"));\n'
            f"console.log(JSON.stringify(calls.map((one) => {function}(...one))));\n"
        )
        (folder / "ask.js").write_text(program, encoding="utf-8")
        done = subprocess.run(
            [node, "ask.js"],
            cwd=folder,
            input=json.dumps(calls),
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
        assert done.returncode == 0, done.stderr
        found: list[Any] = json.loads(done.stdout)
        return found

    return call


# What a case is about


@pytest.fixture(scope="module")
def about(ask: Ask) -> dict[str, dict[str, Any]]:
    """What the page says about every case that it can show."""
    cases = load_served()
    found = ask("about.js", "aboutCase", [[case.model_dump(mode="json")] for case in cases])
    return {case.id: said for case, said in zip(cases, found, strict=True)}


def euros(cents: int) -> str:
    """An amount as the page writes it."""
    return f"€{cents / 100:,.2f}"


def test_the_story_of_a_refund_paid_twice(about: dict[str, dict[str, Any]]) -> None:
    assert about[STORY] == {
        "headline": "Refunded €705.10 more than the customer paid",
        "facts": [
            "The customer paid €705.10 on 25 Dec 2025. The booking was cancelled on 3 Feb 2026.",
            "The fare rules have no cancellation fee.",
            "We refunded €705.10 on 13 Feb 2026 and €705.10 on 15 Feb 2026, €1,410.20 in total. "
            "That is €705.10 more than the customer paid.",
            "The airline paid us all of the €705.10 that it had confirmed.",
            "Another booking is linked to this one. A refund of €705.10 is still owed on it.",
        ],
    }


def test_the_story_of_money_taken_back_through_the_bank(about: dict[str, dict[str, Any]]) -> None:
    assert about[PLANTED] == {
        "headline": "Refunded €91.20 less than the customer paid, "
        "and the customer took €37.16 back through the bank",
        "facts": [
            "The customer paid €345.70 on 10 Mar 2026. The booking was cancelled on 15 May 2026.",
            "If it was the customer who cancelled, we may keep a fee of €91.20.",
            "We refunded €254.50 on 28 May 2026. "
            "That is €91.20 less than the customer paid, exactly the fee.",
            "The customer also took €37.16 back through the bank on 10 Jun 2026.",
            "The airline paid us all of the €254.50 that it had confirmed.",
        ],
    }


def test_every_case_is_told_with_its_own_amounts(about: dict[str, dict[str, Any]]) -> None:
    for case in load_served():
        said = about[case.id]
        text = " ".join([said["headline"], *said["facts"]])
        assert "undefined" not in text
        assert "NaN" not in text
        assert "€-" not in text
        assert "-€" not in text
        amounts = [case.payment.amount_cents, *(one.amount_cents for one in case.refunds)]
        amounts += [one.amount_cents for one in case.chargebacks]
        amounts += [one.refund_outstanding_cents for one in case.linked_bookings]
        amounts.append(case.settlement.expected_cents)
        assert [cents for cents in amounts if euros(cents) not in text] == [], case.id


def test_only_a_clear_case_is_said_to_agree(about: dict[str, dict[str, Any]]) -> None:
    clear = {case.id for case in load_served() if compute_facts(case).clear_match}
    agree = {name for name, said in about.items() if "agree" in said["headline"]}
    assert agree == clear


def changed(**changes: Any) -> RefundCase:  # noqa: ANN401 - fields of a case
    """The story's case with other records."""
    case = next(case for case in load_served() if case.id == STORY)
    return RefundCase.model_validate(case.model_dump() | {"linked_bookings": (), **changes})


def test_what_the_airline_owes(ask: Ask) -> None:
    case = changed()
    one = case.refunds[:1]
    settled = case.settlement
    late = settled.model_copy(update={"settled_cents": 0, "settled_on": None})
    overdue = late.model_copy(update={"due_on": case.as_of.replace(day=1)})
    short = settled.model_copy(update={"settled_cents": 60_510})
    made = [changed(refunds=one, settlement=it.model_dump()) for it in (late, overdue, short)]
    made.append(changed(refunds=()))
    found = ask("about.js", "aboutCase", [[it.model_dump(mode="json")] for it in made])
    assert [said["headline"] for said in found] == [
        "The airline has not paid us €705.10 yet",
        "The airline has not paid us €705.10 yet",
        "The airline paid €100.00 less than it confirmed",
        "Nothing refunded of the €705.10 that the customer paid",
    ]
    assert [said["facts"][-1] for said in found[:3]] == [
        "The airline confirmed €705.10 and has paid nothing yet. It has until 3 Apr 2026.",
        "The airline confirmed €705.10 and has paid nothing yet. It was due on 1 Mar 2026.",
        "The airline confirmed €705.10 and paid €605.10. €100.00 is missing. "
        "It has until 3 Apr 2026.",
    ]


def simple(
    *refunds: int, fee: int = 0, owed: int | None = None, taken: int = 0, expected: int = 100
) -> RefundCase:
    """A case of a payment of €100, with amounts in whole euros."""
    case = next(case for case in load_served() if case.id == STORY).model_dump()
    first = case["refunds"][0]
    linked = {"id": "booking-linked", "refund_outstanding_cents": (owed or 0) * 100}
    bank = {"id": "chargeback-1", "amount_cents": taken * 100, "opened_on": "2026-03-01"}
    cents = {"expected_cents": expected * 100, "settled_cents": expected * 100}
    settled_on = case["settlement"]["settled_on"] if expected else None
    return RefundCase.model_validate(
        case
        | {
            "payment": case["payment"] | {"amount_cents": 10_000},
            "fare_rules": case["fare_rules"] | {"cancellation_fee_cents": fee * 100},
            "refunds": [
                first | {"id": f"refund-{i}", "amount_cents": euro * 100}
                for i, euro in enumerate(refunds)
            ],
            "settlement": case["settlement"] | cents | {"settled_on": settled_on},
            "linked_bookings": [] if owed is None else [linked],
            "chargebacks": [bank] if taken else [],
        }
    )


def test_agree_is_never_said_while_a_question_is_open(ask: Ask) -> None:
    made = [
        simple(*refunds, fee=fee, owed=owed, taken=taken, expected=expected)
        for refunds in ((), (100,), (50, 50), (85,), (100, 100), (30, 70))
        for fee in (0, 15)
        for owed in (None, 0, 50, 100)
        for taken in (0, 20)
        for expected in (0, 85, 100)
    ]
    found = ask("about.js", "aboutCase", [[case.model_dump(mode="json")] for case in made])
    said = ["agree" in one["headline"] for one in found]
    clear = [compute_facts(case).clear_match for case in made]
    assert any(clear)
    assert [
        one["headline"]
        for one, agrees, is_clear in zip(found, said, clear, strict=True)
        if agrees and not is_clear
    ] == []


def test_what_is_easily_told_wrong(ask: Ask) -> None:
    made = [simple(100, fee=15), simple(100, owed=100), simple(100, owed=0), simple(taken=20)]
    made += [simple(100, expected=90), simple(100, taken=20)]
    found = ask("about.js", "aboutCase", [[case.model_dump(mode="json")] for case in made])
    fee, linked, nothing_owed, bank, less, both = found
    assert fee["headline"] == "Refunded in full, although a fee of €15.00 may apply"
    assert linked["headline"] == "The amounts match, but €100.00 is still owed on a linked booking"
    assert nothing_owed["facts"][-1] == (
        "Another booking is linked to this one. No refund is owed on it."
    )
    assert bank["facts"][2:4] == [
        "We have refunded nothing ourselves so far.",
        "The customer took €20.00 back through the bank on 1 Mar 2026.",
    ]
    assert both["headline"] == (
        "Refunded in full, and the customer took €20.00 back through the bank"
    )
    assert less["facts"][-1] == (
        "The airline paid us all of the €90.00 that it had confirmed. "
        "It confirmed €10.00 less than we refunded."
    )


# What a run can be started with

MODELS = [
    {"id": "a/usual", "default": True, "efforts": ["low", "high"]},
    {"id": "b/other", "default": False, "efforts": ["medium"]},
]
OPTIONS = {
    "mode": "replay",
    "models": MODELS,
    "default_effort": "low",
    "case_ids": ["case-1", "case-2", "case-3", "case-4"],
    "clear_case_ids": ["case-1", "case-2"],
    "saved_case_ids": ["case-4"],
}
LIVE = OPTIONS | {"mode": "live", "saved_case_ids": None}
UNKNOWN = OPTIONS | {"saved_case_ids": None}
ALL = {"which": "all", "cases": [], "model": "b/other", "effort": "medium"}
SOME = ALL | {"which": "some", "cases": ["case-3", "case-4"]}


def test_replay_offers_only_what_it_can_replay(ask: Ask) -> None:
    every, some = ask("choice.js", "startChoice", [[OPTIONS, ALL], [OPTIONS, SOME]])
    assert every["limited"] is True
    assert every["offered"] == ["case-1", "case-2", "case-4"]
    assert every["request"] == {
        "case_ids": ["case-1", "case-2", "case-4"],
        "model": "a/usual",
        "effort": "low",
    }
    assert (every["chosen"], every["clear"]) == (3, 2)
    assert some["request"]["case_ids"] == ["case-4"]
    assert (some["chosen"], some["clear"]) == (1, 0)


def test_live_and_an_unknown_folder_offer_everything(ask: Ask) -> None:
    calls = [[LIVE, ALL], [UNKNOWN, ALL], [LIVE, SOME]]
    live, unknown, some = ask("choice.js", "startChoice", calls)
    for found in (live, unknown):
        assert found["limited"] is False
        assert found["offered"] == OPTIONS["case_ids"]
        assert found["request"] == {"case_ids": None, "model": "b/other", "effort": "medium"}
        assert (found["chosen"], found["clear"]) == (4, 2)
    assert some["request"]["case_ids"] == ["case-3", "case-4"]


def test_nothing_is_chosen_at_first(ask: Ask) -> None:
    fresh = {"which": None, "cases": [], "model": None, "effort": None}
    (found,) = ask("choice.js", "startChoice", [[LIVE, fresh]])
    assert found["chosen"] == 0
    assert found["request"] == {"case_ids": [], "model": "a/usual", "effort": "low"}
