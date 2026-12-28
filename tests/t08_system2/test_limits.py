"""Every limit on tools, turns and time, at the limit and one past it (AC-26)."""

from collections.abc import Callable
from typing import Any

import pytest
from t08_fake import FakeModels, linked, propose, record, say, use
from t08_support import BAD, GOOD, Run, names, snapshot, text_of, with_text

from recon.models import LimitExceeded, ProviderError
from recon.system2 import Step

SIX = [
    use(record("booking-1"), record("payment-1")),
    use(record("fare-1"), record("refund-1")),
    use(record("refund-2"), record("settlement-1")),
]


def of(place: str, events: list[str]) -> list[str]:
    """The events of one place."""
    return [e for e in events if e.startswith(place)]


# Calls


def test_two_calls_a_turn_and_six_a_case_are_run() -> None:
    models = FakeModels([*SIX, propose(GOOD)])
    run = Run(models)
    outcome = run.go()
    assert run.kinds.count("tool") == 6
    assert outcome.cause is None
    assert outcome.events == ()


def test_a_third_call_in_a_turn_is_told_to_wait() -> None:
    models = FakeModels(
        [
            use(record("refund-1"), record("refund-2"), ("post_refund", {}), record("fare-1")),
            use(record("fare-1")),
            propose(GOOD),
        ]
    )
    run = Run(models)
    outcome = run.go()
    contents = models.asked[1].tool_contents
    assert [c.get("error") for c in contents] == [None, None] + ["tool_calls_per_turn"] * 2
    assert {c["what_to_do"] for c in contents[2:]} == {"call_again_next_turn"}
    # Not looked at, so an unknown tool is not a violation and the same call is not a repeat.
    assert names(outcome.events) == ["tools/tool_calls_per_turn/told"] * 2
    assert run.kinds.count("tool") == 3
    assert models.asked[2].tool_contents[-1]["untrusted_reference_text"] == text_of("fare-1")


def test_a_seventh_call_is_told_to_answer() -> None:
    models = FakeModels([*SIX, use(record("chargeback-1")), propose(GOOD)])
    run = Run(models)
    outcome = run.go()
    last = models.asked[-1].tool_contents[-1]
    assert (last["error"], last["what_to_do"]) == ("tool_calls_per_case", "answer_now")
    assert names(of_tools := outcome.events)[0] == "tools/tool_calls_per_case/told"
    assert len(of_tools) == 2  # and the last turn with tools
    assert run.kinds.count("tool") == 6
    assert outcome.cause is None


def test_a_call_over_the_turn_limit_does_not_use_up_the_case_limit() -> None:
    models = FakeModels(
        [use(record("refund-1"), record("refund-2")), use(record("fare-1")), propose(GOOD)]
    )
    run = Run(models, settings=snapshot(tool_calls_per_turn=1, tool_calls_per_case=2))
    outcome = run.go()
    assert run.kinds.count("tool") == 2
    assert names(outcome.events) == ["tools/tool_calls_per_turn/told"]


@pytest.mark.parametrize("limits", [{"tool_turns": 1}, {"tool_calls_per_case": 1}])
def test_nobody_is_told_to_call_again_when_that_is_impossible(limits: dict[str, int]) -> None:
    models = FakeModels([use(record("refund-1"), record("refund-2")), propose(GOOD)])
    Run(models, settings=snapshot(tool_calls_per_turn=1, **limits)).go()
    assert models.asked[1].tool_contents[1]["what_to_do"] == "answer_now"


def test_a_repeated_call_gets_the_earlier_result() -> None:
    models = FakeModels(
        [
            use(record("refund-1"), ("get_record", ' {"record_id":\n"refund-1"}')),
            use(record("refund-1"), linked("booking-2")),
            propose(GOOD),
        ]
    )
    run = Run(models)
    outcome = run.go()
    tools = [m["content"] for m in models.asked[2].messages if m["role"] == "tool"]
    assert tools[0] == tools[1] == tools[2] != tools[3]
    assert run.kinds == ["ask", "tool", "screen", "ask", "tool", "screen", "ask", "check"]
    assert names(outcome.events) == ["tools/repeated_call/earlier_result"] * 2


def test_repeated_calls_use_up_the_limit() -> None:
    models = FakeModels(
        [use(record("refund-1"), record("refund-1")), use(record("fare-1")), propose(GOOD)]
    )
    outcome = Run(models, settings=snapshot(tool_calls_per_case=2)).go()
    assert names(outcome.events) == [
        "tools/repeated_call/earlier_result",
        "tools/tool_calls_per_case/told",
    ]


@pytest.mark.parametrize(("ms", "given"), [(5_000, True), (5_001, False)])
def test_a_tool_call_may_take_five_seconds(ms: int, given: bool) -> None:
    models = FakeModels([use(record("refund-1")), use(record("refund-1")), propose(GOOD)])
    run = Run(models, ms=lambda step, _: ms if step.kind == "tool" else 0)
    outcome = run.go()
    first, second = models.asked[2].tool_contents
    assert first == second
    assert ("record" in first) is given
    assert bool(models.screened) is given
    if not given:
        assert (first["error"], first["what_to_do"]) == ("tool_timeout", "call_again_next_turn")
        assert names(outcome.events)[0] == "tools/tool_timeout/withheld"
    assert outcome.cause is None


def test_a_long_text_is_cut_and_says_so() -> None:
    long = "Ω" * 4_000
    models = FakeModels([use(record("refund-1")), propose(GOOD)])
    outcome = Run(models, case=with_text(long + "HIDDEN")).go()
    (content,) = models.asked[1].tool_contents
    assert content["untrusted_reference_text"] == long
    assert content["reference_text_status"] == "cut"
    assert models.screened[0].state == {"untrusted_text": long}
    assert names(outcome.events) == ["tools/tool_result_chars/cut"]
    assert all("HIDDEN" not in a.body for a in (*models.asked, *models.checked))


def test_control_characters_leave_reference_text() -> None:
    models = FakeModels([use(record("refund-1")), propose(GOOD)])
    outcome = Run(models, case=with_text("a\x1b\u202eb")).go()
    (content,) = models.asked[1].tool_contents
    assert content["untrusted_reference_text"] == "ab"
    assert content["reference_text_status"] == "complete"
    assert names(outcome.events) == ["tools/control_characters/removed"]


# Violations

VIOLATIONS: list[tuple[str, tuple[str, Any]]] = [
    ("unknown_tool", ("post_refund", {"record_id": "refund-1"})),
    ("invalid_arguments", record(["refund-1"])),
    ("unlinked_record", linked("booking-9")),
]


@pytest.mark.parametrize(("status", "bad"), VIOLATIONS)
def test_one_violation_is_refused_and_two_stop_system_2(status: str, bad: tuple[str, Any]) -> None:
    models = FakeModels([use(bad, record("refund-1")), propose(GOOD)])
    outcome = Run(models).go()
    assert outcome.cause is None
    assert names(outcome.events) == [f"tools/{status}/refused"]
    refused, fine = models.asked[1].tool_contents
    assert refused["error"] == status
    assert "record" not in refused
    assert fine["record"]["id"] == "refund-1"

    # The same bad call again gave no result to return, so it counts again.
    models = FakeModels([use(bad), use(bad, record("refund-1"))])
    run = Run(models)
    outcome = run.go()
    assert outcome.cause == "tool_violations"
    assert outcome.detail == status
    assert outcome.proposal is None
    assert names(outcome.events) == [f"tools/{status}/refused"] * 2 + ["tools/violations/stopped"]
    assert run.kinds == ["ask", "tool", "ask", "tool"]


def test_two_different_violations_in_one_turn_stop_it() -> None:
    models = FakeModels([use(VIOLATIONS[0][1], VIOLATIONS[2][1])])
    outcome = Run(models).go()
    assert (outcome.cause, outcome.detail) == ("tool_violations", "unlinked_record")


def test_the_wrong_one_of_the_two_tools_is_no_violation() -> None:
    models = FakeModels([use(record("booking-2"), linked("refund-1")), propose(GOOD)])
    outcome = Run(models).go()
    assert [c["error"] for c in models.asked[1].tool_contents] == ["wrong_tool"] * 2
    assert outcome.events == ()
    assert outcome.cause is None


def test_refusals_never_repeat_what_the_model_wrote() -> None:
    models = FakeModels([use(linked("ECHO \ud800")), propose(GOOD)])
    outcome = Run(models).go()
    (content,) = models.asked[1].tool_contents
    assert "ECHO" not in str(content)
    assert "ECHO" not in str([e.detail for e in outcome.events])


# Turns


def test_four_turns_with_tools_then_one_answer() -> None:
    models = FakeModels([use(record("refund-1"))] * 4 + [propose(GOOD)])
    outcome = Run(models).go()
    assert [a.allow_tools for a in models.asked] == [True] * 4 + [False]
    assert outcome.cause is None
    assert names(outcome.events)[-1] == "turns/tool_turns/told"
    assert of("turns", names(outcome.events)) == ["turns/tool_turns/told"]


def test_three_turns_with_tools_leave_another() -> None:
    models = FakeModels([use(record("refund-1"))] * 3 + [propose(GOOD)])
    outcome = Run(models).go()
    assert models.asked[-1].allow_tools
    assert of("turns", names(outcome.events)) == []


def test_a_tool_call_in_the_final_answer_is_invalid() -> None:
    models = FakeModels([use(record("refund-1"))] * 6)
    run = Run(models)
    outcome = run.go()
    assert (outcome.cause, outcome.detail) == ("invalid_output", "schema")
    assert [(s.turn, s.output_try) for s in run.steps if s.kind == "ask"][-2:] == [(4, 0), (4, 1)]
    assert names(outcome.events)[-1] == "turns/output_retries/stopped"
    assert outcome.proposal is None


def test_all_turn_limits_together_and_separately_counted() -> None:
    models = FakeModels(
        [*[use(record("refund-1"))] * 4, say("not JSON"), propose(BAD), propose(GOOD)]
    )
    run = Run(models)
    outcome = run.go()
    keys = [(s.kind, s.turn, s.revision, s.output_try) for s in run.steps if s.kind != "tool"]
    assert keys == [
        ("ask", 0, 0, 0),
        ("screen", 0, 0, 0),
        ("ask", 1, 0, 0),
        ("ask", 2, 0, 0),
        ("ask", 3, 0, 0),
        ("ask", 4, 0, 0),
        ("ask", 4, 0, 1),
        ("check", 4, 0, 1),
        ("ask", 4, 1, 0),
        ("check", 4, 1, 0),
    ]
    assert outcome.cause is None
    assert outcome.proposal == GOOD


@pytest.mark.parametrize("retries", [0, 1, 2])
def test_output_retries_are_counted_for_the_whole_case(retries: int) -> None:
    # One is used in the first turn, so a second one is missing in a later turn.
    models = FakeModels([say("x"), use(record("refund-1")), say("y"), propose(GOOD)])
    outcome = Run(models, settings=snapshot(output_retries=retries)).go()
    assert (outcome.cause, len(models.asked)) == [
        ("invalid_output", 1),
        ("invalid_output", 3),
        (None, 4),
    ][retries]


# Time


@pytest.mark.parametrize("over", [0, 1])
@pytest.mark.parametrize("last", ["ask", "tool", "screen", "check"])
def test_five_minutes_of_active_time(last: str, over: int) -> None:
    models = FakeModels([use(record("refund-1")), propose(GOOD)])
    kinds = ["ask", "tool", "screen", "ask", "check"]
    position = max(i for i, kind in enumerate(kinds) if kind == last)

    def ms(_step: Step, number: int) -> int:
        """Most of the time goes to the first step, because a tool call may not take that long."""
        used = 298_000 if number == 0 else 0
        return used + 2_000 + over if number == position else used

    run = Run(models, ms=ms)
    outcome = run.go()
    assert outcome.active_ms == 300_000 + over
    assert outcome.cause == ("time_limit" if over else None)
    assert run.kinds == (kinds[: position + 1] if over else kinds)
    assert names(outcome.events) == (["time/case_active_seconds/stopped"] if over else [])


def test_what_the_last_step_found_is_kept() -> None:
    late: Callable[[Step, int], int] = lambda step, _: 300_001 if step.kind == "check" else 0  # noqa: E731
    outcome = Run(FakeModels([propose(GOOD)]), ms=late).go()
    assert outcome.cause == "time_limit"
    assert outcome.proposal == GOOD
    assert outcome.check is not None
    assert outcome.check.status == "passed"

    slow: Callable[[Step, int], int] = lambda _step, _: 300_001  # noqa: E731
    outcome = Run(FakeModels([propose(GOOD)]), ms=slow).go()
    assert (outcome.cause, outcome.proposal, outcome.check) == ("time_limit", GOOD, None)


def test_time_used_before_system_2_counts() -> None:
    assert Run(FakeModels([propose(GOOD)]), active_ms=299_998).go().cause is None
    assert Run(FakeModels([propose(GOOD)]), active_ms=299_999).go().cause == "time_limit"
    models = FakeModels()
    outcome = Run(models, active_ms=300_001).go()
    assert (outcome.cause, outcome.active_ms, models.count) == ("time_limit", 300_001, 0)


def test_an_earlier_cause_is_not_replaced_by_the_time() -> None:
    error = ProviderError("down", "openrouter", 503)
    outcome = Run(FakeModels([error]), ms=lambda _step, _: 300_001).go()
    assert outcome.cause == "system2_unavailable"
    assert outcome.events == ()


# Cost: T5 enforces it, and T8 says what it means


@pytest.mark.parametrize(
    ("limit", "cause"),
    [("case", "case_cost"), ("budget", "budget"), ("client_day", "client_budget")],
)
@pytest.mark.parametrize("where", ["ask", "screen", "check"])
def test_a_cost_limit_stops_the_case_wherever_it_trips(limit: Any, cause: str, where: str) -> None:  # noqa: ANN401
    error = LimitExceeded(limit)

    def screen(_text: str) -> float:
        if where == "screen":
            raise error
        return 0.0

    script = [use(record("refund-1")), error if where == "ask" else propose(GOOD)]
    run = Run(FakeModels(script, screen=screen, checks=[error] if where == "check" else []))
    outcome = run.go()
    assert outcome.cause == cause
    assert run.kinds[-1] == where
    assert names(outcome.events) == [f"cost/{limit}/stopped"]
    assert outcome.reasons == ("low_confidence",)
    if where == "check":
        assert outcome.proposal == GOOD
        assert outcome.check is not None
        assert outcome.check.status == "unavailable"
    else:
        assert (outcome.proposal, outcome.check) == (None, None)
