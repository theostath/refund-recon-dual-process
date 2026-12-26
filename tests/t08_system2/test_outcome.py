"""Screening, the revision, failures, and what a person and T10 get to read."""

import ast
import json
import pickle
import sys
from itertools import pairwise
from pathlib import Path
from typing import Any, cast, get_args

import pytest
from t08_fake import CutOff, FakeModels, propose, record, say, use
from t08_support import (
    BAD,
    CASE,
    FEE,
    GOOD,
    MEANING,
    MOVE,
    S1,
    WRONG,
    Run,
    make_call,
    make_handoff,
    names,
    proposal,
    snapshot,
    text_of,
    with_text,
)

import recon
from recon.domain import CheckResult, Note, NoteMeaning, Reason
from recon.models import (
    InvalidCall,
    LimitExceeded,
    ModelAccess,
    ModelError,
    ProviderError,
    ProviderPaused,
    UnknownRequest,
)
from recon.system2 import (
    Cause,
    Conversation,
    Outcome,
    advance,
    failed,
    investigate,
    next_step,
    perform,
    start,
)

DOWN = ProviderError("no answer", "typesafe", 503)
PASSED = CheckResult(status="passed", failed_claims=(), supports_candidate=True)


# Screening


def test_text_is_screened_before_system_2_sees_it() -> None:
    models = FakeModels()

    def screen(text: str) -> float:
        assert all(text not in asked.body for asked in models.asked)
        return 0.31  # at the threshold is not over it

    models.screen = screen
    models.script = [use(record("refund-1"), record("refund-2")), propose(GOOD)]
    outcome = Run(models).go()
    screened = [request.state["untrusted_text"] for request in models.screened]
    assert screened == [text_of("refund-1"), text_of("refund-2")]
    given = [c["untrusted_reference_text"] for c in models.asked[1].tool_contents]
    assert given == screened
    assert outcome.reasons == ("low_confidence",)


def test_suspicious_text_is_withheld_and_raises_the_reason() -> None:
    models = FakeModels(
        [use(record("refund-1"), record("refund-2")), use(record("refund-1")), propose(GOOD)],
        screen=lambda text: 0.3101 if "refund-1" in text else 0.0,
    )
    handoff = make_handoff(reasons=("low_confidence", "high_value"))
    outcome = Run(models, handoff=handoff).go()
    withheld, fine, again = models.asked[2].tool_contents
    assert withheld["record"]["id"] == "refund-1"
    assert withheld["untrusted_reference_text"] is None
    assert withheld["reference_text_status"] == "withheld_instruction"
    assert again == withheld
    assert fine["untrusted_reference_text"] == text_of("refund-2")
    assert outcome.reasons == ("low_confidence", "suspected_instruction", "high_value")
    assert names(outcome.events)[0] == "tools/suspected_instruction/withheld"
    assert outcome.cause is None
    # Nobody but the screen saw it, and it cannot be cited.
    assert len(models.screened) == 2
    texts = models.checked[0].state["untrusted_reference_texts"]
    assert texts == [{"id": "refund-2", "text": text_of("refund-2")}]


def test_the_reason_is_added_once() -> None:
    models = FakeModels(
        [use(record("refund-1"), record("refund-2")), propose(GOOD)], screen=lambda _: 1.0
    )
    handoff = make_handoff(reasons=("suspected_instruction",))
    assert Run(models, handoff=handoff).go().reasons == ("suspected_instruction",)


@pytest.mark.parametrize("error", [DOWN, ProviderPaused("typesafe", 30), InvalidCall("no key")])
def test_text_that_could_not_be_screened_is_withheld(error: ModelError) -> None:
    def screen(_text: str) -> float:
        raise error

    models = FakeModels([use(record("refund-1")), propose(GOOD)], screen=screen)
    outcome = Run(models).go()
    (content,) = models.asked[1].tool_contents
    assert content["record"]["id"] == "refund-1"
    assert content["untrusted_reference_text"] is None
    assert content["reference_text_status"] == "withheld_unscreened"
    assert all(text_of("refund-1") not in a.body for a in (*models.asked, *models.checked))
    assert names(outcome.events) == ["tools/screen_failed/withheld"]
    # A reason that keeps the case from closing without a person.
    assert outcome.reasons == ("low_confidence", "s1_unavailable")
    assert outcome.cause is None


@pytest.mark.parametrize("text", ["", " \n\t", "\x00"])
def test_blank_text_needs_no_screen(text: str) -> None:
    models = FakeModels([use(record("refund-1")), propose(GOOD)])
    run = Run(models, case=with_text(text))
    run.go()
    assert run.kinds == ["ask", "tool", "ask", "check"]
    assert models.asked[1].tool_contents[0]["reference_text_status"] == "complete"


def test_text_that_was_given_can_be_cited_and_is_shown_to_the_check() -> None:
    cited = proposal(NoteMeaning(note_id="refund-1", statement="It says so."))
    outcome = Run(models := FakeModels([use(record("refund-1")), propose(cited)])).go()
    assert outcome.check == PASSED
    texts = models.checked[0].state["untrusted_reference_texts"]
    assert texts == [{"id": "refund-1", "text": text_of("refund-1")}]


def test_the_arm_without_jev_asks_it_nothing() -> None:
    models = FakeModels([use(record("refund-1")), propose(BAD), propose(GOOD)])
    handoff = make_handoff(s1=None, reasons=())
    outcome = Run(models, handoff=handoff, use_jev=False).go()
    assert (models.screened, models.checked) == ([], [])
    assert models.asked[1].tool_contents[0]["untrusted_reference_text"] == text_of("refund-1")
    # The objection says nothing about a question that was never asked.
    objection = json.loads(models.asked[2].messages[-1]["content"])["objection"]
    assert objection["supports_candidate"] is True
    assert outcome.check == CheckResult(status="passed", failed_claims=(), supports_candidate=None)
    assert outcome.reasons == ()


# The check and the revision


def test_a_passed_check_decides_nothing() -> None:
    outcome = Run(FakeModels([propose(GOOD)])).go()
    assert outcome == Outcome(
        proposal=GOOD,
        check=PASSED,
        cause=None,
        detail=None,
        reasons=("low_confidence",),
        s1=S1,
        events=(),
        active_ms=2,
    )
    assert set(Outcome.model_fields) == {
        "proposal",
        "check",
        "cause",
        "detail",
        "reasons",
        "s1",
        "events",
        "active_ms",
    }


def test_the_causes_are_these() -> None:
    assert set(get_args(Cause)) == {
        "invalid_output",
        "tool_violations",
        "time_limit",
        "case_cost",
        "check_failed",
        "budget",
        "client_budget",
        "system2_unavailable",
        "check_unavailable",
    }


def test_one_failed_check_allows_one_revision() -> None:
    moved = proposal(chosen=MOVE.id)
    run = Run(FakeModels([propose(BAD), propose(moved)]))
    outcome = run.go()
    assert run.kinds == ["ask", "check", "ask", "check"]
    assert (outcome.proposal, outcome.check, outcome.cause) == (moved, PASSED, None)


def test_a_second_failure_goes_to_a_person_with_both_views() -> None:
    second = proposal(WRONG, MEANING, chosen=MOVE.id)
    models = FakeModels([propose(BAD), propose(second)], checks=[{}, {"claim_1": 0.0}])
    outcome = Run(models).go()
    assert outcome.cause == "check_failed"
    assert outcome.proposal == second
    assert outcome.check == CheckResult(
        status="failed", failed_claims=(WRONG, MEANING), supports_candidate=True
    )
    assert outcome.s1 == S1
    assert names(outcome.events) == ["turns/revisions/stopped"]


def test_the_number_of_revisions_comes_from_the_settings() -> None:
    outcome = Run(FakeModels([propose(BAD)]), settings=snapshot(revisions=0)).go()
    assert outcome.cause == "check_failed"
    models = FakeModels([propose(BAD), propose(BAD), propose(GOOD)])
    assert Run(models, settings=snapshot(revisions=2)).go().cause is None


def test_differing_from_system_1_is_not_a_failure() -> None:
    sure = S1.model_copy(
        update={"order_a": {FEE.id: 1.0}, "order_b": {FEE.id: 1.0}, "confidence_a": 1.0}
    )
    models = FakeModels([propose(proposal(chosen=MOVE.id))])
    outcome = Run(models, handoff=make_handoff(s1=sure)).go()
    assert (outcome.check, outcome.cause) == (PASSED, None)


def test_an_invalid_revision_keeps_the_first_proposal_and_its_check() -> None:
    models = FakeModels([propose(BAD), say("x"), propose(proposal(chosen="c-unlisted"))])
    outcome = Run(models).go()
    assert (outcome.cause, outcome.detail) == ("invalid_output", "unlisted_candidate")
    assert outcome.proposal == BAD
    assert outcome.check is not None
    assert outcome.check.failed_claims == (WRONG,)


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        (CutOff(say("{")), "cut_off"),
        (say("{}"), "schema"),
        (propose(proposal(chosen="c-unlisted")), "unlisted_candidate"),
    ],
)
def test_a_second_invalid_output_stops(answer: Any, detail: str) -> None:  # noqa: ANN401
    outcome = Run(FakeModels([say("x"), answer])).go()
    assert (outcome.cause, outcome.detail) == ("invalid_output", detail)
    assert (outcome.proposal, outcome.check) == (None, None)
    assert names(outcome.events) == ["turns/output_retries/stopped"]


def test_the_check_shown_always_belongs_to_the_proposal_shown() -> None:
    # The time runs out after the revision and before its check.
    models = FakeModels([propose(BAD), propose(GOOD)])
    outcome = Run(models, ms=lambda _step, number: 300_001 if number == 2 else 0).go()
    assert (outcome.cause, outcome.proposal, outcome.check) == ("time_limit", GOOD, None)


# Failures


@pytest.mark.parametrize("turn", [0, 1])
def test_system_2_down_goes_to_a_person_with_the_reason(turn: int) -> None:
    error = ProviderError("openrouter failed: 503", "openrouter", 503)
    outcome = Run(FakeModels([use(record("refund-1"))] * turn + [error])).go()
    assert outcome.cause == "system2_unavailable"
    assert outcome.detail == str(error)
    assert (outcome.proposal, outcome.check, outcome.s1) == (None, None, S1)


def test_jev_down_makes_the_check_unavailable() -> None:
    outcome = Run(FakeModels([propose(BAD)], checks=[DOWN])).go()
    assert outcome.check == CheckResult(
        status="unavailable", failed_claims=(), supports_candidate=None
    )
    assert (outcome.cause, outcome.detail) == ("check_unavailable", str(DOWN))
    assert outcome.proposal == BAD


def test_a_missing_recording_is_not_hidden() -> None:
    error = UnknownRequest("ab" * 32, 0)
    with pytest.raises(UnknownRequest):
        failed(error)


# One step at a time


def drive(run: Run, count: int) -> Conversation:
    """The state after some steps."""
    run.go()
    return run.states[count]


def test_errors_reach_the_caller_and_the_step_can_be_repeated() -> None:
    models = FakeModels([DOWN, propose(GOOD)])
    state = start(make_handoff(), CASE, settings=snapshot())
    access = cast(ModelAccess, models)
    with pytest.raises(ProviderError):
        perform(access, make_call(), state, case=CASE)
    perform(access, make_call(), state, case=CASE)
    assert models.asked[0].body == models.asked[1].body
    assert models.asked[0].call == models.asked[1].call


def test_each_step_makes_at_most_one_call() -> None:
    models = FakeModels([use(record("refund-1"), record("fare-1")), propose(BAD), propose(GOOD)])
    counts: list[int] = []
    run = Run(models, between=lambda state: counts.append(models.count) or state)
    run.go()
    counts.append(models.count)
    made = [after - before for before, after in pairwise(counts)]
    assert made == [0 if kind == "tool" else 1 for kind in run.kinds]


def test_a_saved_state_goes_on_with_the_same_requests() -> None:
    script = [use(record("refund-1")), say("x"), propose(BAD), propose(GOOD)]

    def through_json(state: Conversation) -> Conversation:
        loaded = Conversation.model_validate_json(state.model_dump_json())
        assert loaded == state
        assert next_step(loaded) == next_step(state)
        return loaded

    plain, saved = FakeModels(list(script)), FakeModels(list(script))
    outcome = Run(plain).go()
    assert Run(saved, between=through_json).go() == outcome
    assert [a.body for a in saved.asked] == [a.body for a in plain.asked]
    assert [c.body for c in saved.checked] == [c.body for c in plain.checked]
    assert Outcome.model_validate_json(outcome.model_dump_json()) == outcome


def test_saved_results_lead_to_the_same_state() -> None:
    models = FakeModels([use(record("refund-1")), propose(BAD), DOWN])
    settings, access = snapshot(), cast(ModelAccess, models)
    first = state = start(make_handoff(), CASE, settings=settings)
    results = []
    while next_step(state) is not None:
        try:
            result = perform(access, make_call(settings), state, case=CASE)
        except ModelError as error:
            result = failed(error)
        results.append(pickle.dumps(result))  # as DBOS saves a step
        state = advance(state, result, settings=settings, elapsed_ms=10)

    replayed = first
    for saved in results:
        replayed = advance(replayed, pickle.loads(saved), settings=settings, elapsed_ms=10)  # noqa: S301
    assert replayed == state
    assert len(results) == 6


def test_events_only_grow() -> None:
    script = [use(("nope", {}), record("refund-1"), record("fare-1")), say("x"), propose(GOOD)]
    run = Run(FakeModels(script, screen=lambda _: 1.0))
    outcome = run.go()
    for before, after in pairwise(run.states):
        assert after.events[: len(before.events)] == before.events
        assert after.active_ms > before.active_ms
    assert run.states[-1].events == outcome.events
    assert len(outcome.events) == 3


def test_calls_carry_the_key_of_their_step() -> None:
    models = FakeModels([use(record("refund-1")), say("x"), propose(BAD), propose(GOOD)])
    Run(models).go()
    calls = [r.call for r in (*models.asked, *models.screened, *models.checked)]
    assert [(c.purpose, c.turn, c.revision, c.output_try) for c in calls] == [
        ("system2", 0, 0, 0),
        ("system2", 1, 0, 0),
        ("system2", 1, 0, 1),
        ("system2", 1, 1, 0),
        ("screen", 0, 0, 0),
        ("check", 1, 0, 1),
        ("check", 1, 1, 0),
    ]
    given = make_call()
    kept = ("workflow_id", "settings", "repeat", "run_id", "case_id", "client_id")
    assert all(getattr(c, name) == getattr(given, name) for c in calls for name in kept)


def test_steps_cannot_be_mixed_up() -> None:
    settings = snapshot()
    models = FakeModels([use(record("refund-1")), propose(GOOD)])
    access = cast(ModelAccess, models)
    state = start(make_handoff(), CASE, settings=settings)
    answer = perform(access, make_call(), state, case=CASE)
    waiting = advance(state, answer, settings=settings, elapsed_ms=0)
    with pytest.raises(ValueError):
        advance(waiting, answer, settings=settings, elapsed_ms=0)
    with pytest.raises(ValueError):
        perform(access, make_call(), waiting, case=CASE.model_copy(update={"id": "case-2"}))

    done = drive(Run(FakeModels([propose(GOOD)])), -1)
    assert next_step(done) is None
    with pytest.raises(ValueError):
        perform(access, make_call(), done, case=CASE)
    with pytest.raises(ValueError):
        advance(done, answer, settings=settings, elapsed_ms=0)


def test_start_refuses_a_handoff_that_does_not_fit() -> None:
    settings = snapshot()
    other = CASE.model_copy(update={"id": "case-2"})
    dirty = CASE.model_copy(update={"notes": (Note(id="note-1", text="a\x00"),)})
    long = CASE.model_copy(update={"notes": (Note(id="note-1", text="x" * 8_001),)})
    fewer = CASE.model_copy(update={"notes": CASE.notes[:1]})
    handoff = make_handoff()
    clear = handoff.model_copy(
        update={"facts": handoff.facts.model_copy(update={"clear_match": True})}
    )
    mixed = handoff.model_copy(update={"facts": make_handoff(other).facts})
    for given, case in (
        (handoff, other),
        (handoff, fewer),
        (mixed, CASE),
        (clear, CASE),
        (make_handoff(dirty), dirty),
        (make_handoff(long), long),
    ):
        with pytest.raises(ValueError):
            start(given, case, settings=settings)
    with pytest.raises(ValueError):
        start(handoff, CASE, settings=settings, use_jev=False)


def test_the_plain_loop_gives_the_same_outcome() -> None:
    ticks = iter(range(1_000))
    script = [use(record("refund-1")), propose(BAD), propose(GOOD)]
    outcome = investigate(
        cast(ModelAccess, FakeModels(list(script))),
        make_call(),
        handoff=make_handoff(),
        case=CASE,
        active_ms=5,
        monotonic=lambda: next(ticks) / 1_000,
    )
    expected = Run(FakeModels(list(script))).go()
    assert outcome.active_ms > 5
    assert outcome.model_copy(update={"active_ms": 0}) == expected.model_copy(
        update={"active_ms": 0}
    )


def test_the_plain_loop_does_not_retry() -> None:
    models = FakeModels([LimitExceeded("case")])
    outcome = investigate(cast(ModelAccess, models), make_call(), handoff=make_handoff(), case=CASE)
    assert outcome.cause == "case_cost"
    assert models.count == 1


# Reasons and imports


def test_reasons_keep_the_order_of_the_contract() -> None:
    order = list(get_args(Reason))
    models = FakeModels([use(record("refund-1")), propose(GOOD)], screen=lambda _: 1.0)
    reasons: tuple[Reason, ...] = ("notes_contradict", "not_enough_evidence", "high_value")
    outcome = Run(models, handoff=make_handoff(reasons=reasons)).go()
    assert list(outcome.reasons) == sorted({*reasons, "suspected_instruction"}, key=order.index)


@pytest.mark.parametrize("name", ["guardrails", "check", "system2"])
def test_nothing_that_can_write_is_within_reach(name: str) -> None:
    source = (Path(recon.__file__).parent / f"{name}.py").read_text(encoding="utf-8")
    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "relative imports would hide a module from this test"
            imported |= {f"{node.module}.{alias.name}" for alias in node.names}
    ours = {n for n in imported if n.split(".")[0] == "recon"}
    allowed = ("config", "domain", "facts", "models", "system1", "guardrails", "check")
    assert {n for n in ours if n.split(".")[1] not in allowed} == set()
    outside = {n.split(".")[0] for n in imported - ours}
    assert outside - set(sys.stdlib_module_names) <= {"pydantic", "typesafe_sdk"}
    assert not outside & {"os", "io", "pathlib", "sqlite3", "subprocess", "socket", "random"}
    calls = {n.id for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Name)}
    assert not calls & {"open", "eval", "exec", "__import__"}
