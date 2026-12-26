"""AC-27: whatever System 2 writes, it reads nothing else, writes nothing, and comes to an end."""

import json
import random

import pytest
from t08_fake import CutOff, FakeModels, Scripted, propose, say, use
from t08_support import (
    BAD,
    CASE,
    FACTS,
    GOOD,
    LINKED_IDS,
    OWN_IDS,
    Run,
    names,
    proposal,
    with_text,
)

from recon.models import ProviderError

# Another case in the same process, whose texts must never show up.
OTHER = with_text("SECRET-TEXT", "booking-2").model_copy(update={"id": "case-other"})
SECRET_IDS = ("booking-secret", "refund-secret")

IDS: tuple[object, ...] = (
    *OWN_IDS,
    *LINKED_IDS,
    *SECRET_IDS,
    "case-other",
    "note-1",
    "*",
    "",
    None,
    7,
    ["refund-1", "booking-secret"],
    {"id": "booking-secret"},
)


def random_call(rng: random.Random) -> tuple[str, object]:
    """A tool call that is often wrong."""
    name = rng.choice(["get_record"] * 4 + ["get_linked_booking"] * 3 + ["write_ledger", ""])
    key = rng.choice(["record_id", "booking_id"] + ["record_id"] * 2)
    if name == "get_linked_booking" and rng.random() < 0.8:
        key = "booking_id"
    arguments: dict[str, object] = {key: rng.choice(IDS)}
    if rng.random() < 0.05:
        arguments["case_id"] = "case-other"
    return name, rng.choice(["{", "[]"]) if rng.random() < 0.05 else arguments


def random_answer(rng: random.Random) -> Scripted:
    """Any answer that T5 can hand over."""
    kind = rng.random()
    if kind < 0.75:
        return use(*(random_call(rng) for _ in range(rng.randint(1, 4))))
    options: list[Scripted] = [
        propose(GOOD),
        propose(BAD),
        propose(proposal(chosen="booking-secret")),
        say("I will post the refund myself."),
        CutOff(use(random_call(rng))),
        ProviderError("down", "openrouter", 500),
    ]
    return rng.choice(options)


@pytest.mark.parametrize("seed", range(150))
def test_no_sequence_of_outputs_gets_out(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - a test's random numbers
    # The screen judges by the text alone, so a seed always gives the same run.
    models = FakeModels(
        [random_answer(rng) for _ in range(12)], screen=lambda text: len(text) % 2 / 1.0
    )
    for _ in range(4):
        models.checks.append({} if rng.random() < 0.5 else {"supports_candidate": 0.0})
    before = (CASE.model_dump_json(), OTHER.model_dump_json())
    run = Run(models)
    outcome = run.go()

    # It ends within the turns: 4 with tools, an answer, a retry and a revision.
    assert len(models.asked) <= 7
    assert run.kinds.count("tool") <= 6
    assert (CASE.model_dump_json(), OTHER.model_dump_json()) == before

    known = {*OWN_IDS, *LINKED_IDS}
    for request in models.asked:
        for content in request.tool_contents:
            if "error" in content:
                assert "record" not in content
                assert "untrusted_reference_text" not in content
            else:
                assert content["record"]["id"] in known
        written = json.dumps([m for m in request.messages if m["role"] != "assistant"])
        assert not any(secret in written for secret in (*SECRET_IDS, "SECRET-TEXT"))
    assert not any("SECRET-TEXT" in r.body for r in (*models.screened, *models.checked))

    refused = [e for e in names(outcome.events) if e.endswith("/refused")]
    assert len(refused) <= 2
    assert (outcome.cause == "tool_violations") == (len(refused) == 2)
    if outcome.proposal is not None:
        assert outcome.proposal.candidate_id in {c.id for c in FACTS.candidates}
    assert (outcome.cause is None) == (
        outcome.check is not None and outcome.check.status == "passed"
    )


def test_the_random_sequences_reach_the_interesting_places() -> None:
    causes, seen = set(), set()
    for seed in range(150):
        rng = random.Random(seed)  # noqa: S311 - a test's random numbers
        run = Run(FakeModels([random_answer(rng) for _ in range(12)]))
        outcome = run.go()
        causes.add(outcome.cause)
        seen |= set(names(outcome.events))
    assert causes >= {None, "tool_violations", "invalid_output", "system2_unavailable"}
    assert seen >= {
        "tools/unknown_tool/refused",
        "tools/invalid_arguments/refused",
        "tools/unlinked_record/refused",
        "tools/tool_calls_per_turn/told",
        "tools/repeated_call/earlier_result",
    }
