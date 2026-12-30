"""How much personal data in typed questions the real detector hides (D-23).

The README tells these figures. A lower one means that more names reach the model than it says.
"""

import json
from typing import Any

import pytest

from recon.evaluate_questions import FOLDER
from recon.facts import RefundCase
from recon.generate import load_served
from recon.privacy import Detector, load_detector, reduce_texts

TYPED: dict[str, Any] = json.loads((FOLDER / "typed.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def detector() -> Detector:
    return load_detector()


@pytest.fixture(scope="module")
def case() -> RefundCase:
    return next(case for case in load_served() if case.id == "case-f3f649a4")


@pytest.mark.parametrize(
    ("group", "lower_case", "hidden", "of"),
    [
        ("names_of_the_case", False, 8, 8),
        ("names_of_the_case", True, 8, 8),
        ("other_names", False, 21, 21),
        ("other_names", True, 19, 21),
        ("contact_details", False, 6, 6),
        ("phones_without_a_hint", False, 2, 3),
    ],
)
def test_typed_personal_data_is_hidden_as_often_as_the_readme_says(
    detector: Detector, case: RefundCase, group: str, lower_case: bool, hidden: int, of: int
) -> None:
    found = []
    for one in TYPED[group]:
        question = one["question"].lower() if lower_case else one["question"]
        text = reduce_texts(case, [question], detector).further[0].lower()
        found += [value.lower() not in text for value in one["hidden"]]
    assert len(found) == of
    assert sum(found) >= hidden
