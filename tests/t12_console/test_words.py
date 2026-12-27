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
        "The airline confirmed €705.10 and paid €605.10. €100.00 is missing.",
    ]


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
