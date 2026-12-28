"""What is sent to each provider, and what comes back."""

import json
import ssl
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
import truststore
from t05_support import (
    HAIKU,
    JEV,
    MARKED,
    MAX_TOKENS,
    MESSAGES,
    QUESTIONS,
    STATE,
    SYSTEM2_COST,
    SYSTEMS,
    TOOL,
    VERDICT,
    Clock,
    FakeProvider,
    Reply,
    SlowBody,
    System,
    answer_message,
    ask,
    ask1,
    ask2,
    attempts,
    chat_body,
    good,
    good_body,
    make_access,
    make_call,
    ok,
    snapshot,
    tool_message,
)
from typesafe_sdk import Choice, Noul

from recon import models
from recon.domain import Proposal, RecordExists


def test_system1_request_and_answer(engine: sa.Engine) -> None:
    provider = FakeProvider([good("typesafe")])
    answer = ask1(make_access(engine, provider))
    (request,) = provider.requests
    assert (request.method, str(request.url)) == ("POST", "https://api.typesafe.ai/v1/systemone")
    assert provider.body() == {
        "model": JEV,
        "state": STATE,
        "questions": {
            "order_a": {
                "type": "choice",
                "instructions": "Which correction fits?",
                "criteria": {
                    "c-low": "The refund is too low",
                    "c-fee": "The fee was kept correctly",
                },
            },
            "enough_evidence": {"type": "noul", "instructions": "Is the evidence enough?"},
        },
    }
    assert set(answer.choices) == {"order_a"}
    choice = answer.choices["order_a"]
    assert (choice.choice, choice.confidence) == ("c-low", 0.7)
    assert choice.probabilities == {"c-low": 0.85, "c-fee": 0.15}
    assert answer.yes_no == {"enough_evidence": 0.98}


def test_the_order_of_options_is_kept(engine: sa.Engine) -> None:
    """Jev favours the first option (F-10), so each order is its own request."""
    question = QUESTIONS["order_a"]
    assert isinstance(question, Choice)
    backwards = Choice(
        instructions=question.instructions, criteria=dict(reversed(question.criteria.items()))
    )
    provider = FakeProvider([good("typesafe"), good("typesafe")])
    access = make_access(engine, provider)
    noul = {"enough_evidence": Noul(instructions="Is the evidence enough?")}
    first = ask1(access)
    second = ask1(access, questions={"order_a": backwards, **noul})
    assert list(provider.body(0)["questions"]["order_a"]["criteria"]) == ["c-low", "c-fee"]
    assert list(provider.body(1)["questions"]["order_a"]["criteria"]) == ["c-fee", "c-low"]
    assert first.request_hash != second.request_hash


def test_system2_request_and_answer(engine: sa.Engine) -> None:
    provider = FakeProvider([good("openrouter")])
    answer = ask2(make_access(engine, provider))
    (request,) = provider.requests
    assert request.method == "POST"
    assert str(request.url) == "https://openrouter.ai/api/v1/chat/completions"
    body = provider.body()
    response_format = body.pop("response_format")
    del body["provider"]["max_price"]  # test_catalogue checks it for every model
    assert body == {
        "model": HAIKU,
        "messages": [MARKED, *MESSAGES[1:]],
        "max_tokens": MAX_TOKENS,
        "reasoning": {"effort": "low"},
        "service_tier": "default",
        "provider": {
            "order": ["anthropic"],
            "allow_fallbacks": False,
            "require_parameters": True,
        },
    }
    assert response_format["type"] == "json_schema"
    assert response_format["json_schema"]["strict"] is True
    assert response_format["json_schema"]["name"]
    assert answer.output == VERDICT
    assert answer.message == answer_message()
    assert answer.tool_calls == ()


def objects(schema: object) -> list[dict[str, Any]]:
    """Every object schema with properties, at any depth."""
    if isinstance(schema, list):
        return [found for item in schema for found in objects(item)]
    if not isinstance(schema, dict):
        return []
    below = [found for item in schema.values() for found in objects(item)]
    return [schema, *below] if schema.get("type") == "object" else below


def test_the_schema_of_a_proposal_is_strict(engine: sa.Engine) -> None:
    """`kind` has a default in Python, but strict output must always contain it."""
    proposal = Proposal(
        candidate_id="c-low", claims=(RecordExists(record_id="r-1"),), explanation="Short."
    )
    provider = FakeProvider([ok(chat_body(answer_message(proposal.model_dump_json())))])
    answer = ask2(make_access(engine, provider), output_schema=Proposal)
    assert answer.output == proposal
    found = objects(provider.body()["response_format"]["json_schema"]["schema"])
    assert len(found) >= 5  # the proposal and four kinds of claim
    for schema in found:
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == set(schema["properties"])


def test_the_schema_has_nothing_that_anthropic_refuses(engine: sa.Engine) -> None:
    """Seen live: "output_config.format.schema: For 'anyOf', 'discriminator' is not supported"."""
    provider = FakeProvider([good("openrouter")])
    with pytest.raises(models.InvalidOutput):  # the canned answer is not a proposal
        ask2(make_access(engine, provider), output_schema=Proposal)
    schema = provider.body()["response_format"]["json_schema"]["schema"]
    text = json.dumps(schema)
    assert '"discriminator"' not in text
    assert '"oneOf"' not in text
    kinds = schema["properties"]["claims"]["items"]["anyOf"]
    assert len(kinds) == 4  # every kind of claim is still offered


def test_reasoning_goes_back_unchanged(engine: sa.Engine) -> None:
    provider = FakeProvider(
        [ok(chat_body(tool_message(), finish_reason="tool_calls")), good("openrouter")]
    )
    access = make_access(engine, provider)
    first = ask2(access, tools=[TOOL])
    assert provider.body()["tools"] == [TOOL]
    assert "tool_choice" not in provider.body()
    assert first.message == tool_message()
    assert first.output is None
    (called,) = first.tool_calls
    assert (called.id, called.name) == ("call_abc123", "get_booking")
    assert called.arguments == '{"booking_id": "b-2"}'

    # After a restart, the message comes from the saved row.
    saved = ask2(make_access(engine, provider), tools=[TOOL])
    assert (saved.reused, saved.message) == (True, tool_message())
    assert saved.tool_calls == first.tool_calls

    result = {"role": "tool", "tool_call_id": called.id, "content": '{"fare": "BASIC"}'}
    messages = [*MESSAGES, saved.message, result]
    second = ask2(access, make_call(turn=1), messages=messages, tools=[TOOL], allow_tools=False)
    assert provider.body()["messages"] == [MARKED, *messages[1:]]
    assert provider.body()["tools"] == [TOOL]
    assert provider.body()["tool_choice"] == "none"
    assert second.output == VERDICT


CUT_OFF = {
    "no-text": chat_body(answer_message(""), finish_reason="length"),
    "null-text": chat_body(answer_message() | {"content": None}, finish_reason="length"),
    "whole-looking": chat_body(finish_reason="length"),
    "tool-call": chat_body(tool_message(), finish_reason="length"),
}
MISMATCH = {
    "not-json": chat_body(answer_message("The refund is short.")),
    "missing-field": chat_body(answer_message('{"candidate_id": "c-low"}')),
    "extra-field": chat_body(
        answer_message('{"candidate_id": "c", "explanation": "e", "approved": true}')
    ),
    "wrong-type": chat_body(answer_message('{"candidate_id": 7, "explanation": "e"}')),
    "null": chat_body(answer_message() | {"content": None}),
}


@pytest.mark.parametrize(
    ("body", "reason"),
    [(body, "cut_off") for body in CUT_OFF.values()]
    + [(body, "schema") for body in MISMATCH.values()],
    ids=[*CUT_OFF, *MISMATCH],
)
def test_invalid_output_allows_one_further_attempt(
    engine: sa.Engine, body: dict[str, Any], reason: str
) -> None:
    provider = FakeProvider([ok(body)])
    access = make_access(engine, provider)
    for _ in range(2):  # the second time from the saved row
        with pytest.raises(models.InvalidOutput) as caught:
            ask2(access)
        assert (caught.value.reason, caught.value.retryable) == (reason, False)
        assert caught.value.message == body["choices"][0]["message"]
    (row,) = attempts(engine)
    assert caught.value.attempt_id == row["id"]
    assert (row["status"], row["cost_nusd"], row["response"]) == ("completed", SYSTEM2_COST, body)

    provider.replies.append(good("openrouter"))
    assert ask2(access, make_call(output_try=1)).output == VERDICT
    assert [row["output_try"] for row in attempts(engine)] == [0, 1]


def test_invalid_output_still_counts(engine: sa.Engine) -> None:
    provider = FakeProvider([ok(MISMATCH["not-json"])])
    with pytest.raises(models.InvalidOutput):
        ask2(make_access(engine, provider))
    (row,) = attempts(engine)
    enough_for_one = row["reserve_nusd"] + SYSTEM2_COST - 1
    with pytest.raises(models.LimitExceeded):
        ask2(make_access(engine, provider, budget=lambda: enough_for_one), make_call(output_try=1))


@pytest.mark.parametrize("system", SYSTEMS)
def test_the_timeout_comes_from_the_snapshot(engine: sa.Engine, system: System) -> None:
    provider = FakeProvider([good(system)])
    call = make_call(settings=snapshot(limits={"call_timeout_seconds": 7}))
    ask(system, make_access(engine, provider), call)
    assert set(provider.requests[0].extensions["timeout"].values()) == {7}


TIMEOUT = 10


def slow_reply(body: SlowBody) -> httpx2.Response:
    """A 200 whose body arrives slowly."""
    return httpx2.Response(200, headers={"content-type": "application/json"}, stream=body)


def in_ten_chunks(system: System) -> list[bytes]:
    """The usual good response, cut into ten pieces."""
    content = json.dumps(good_body(system)).encode()
    size = len(content) // 10 + 1
    return [content[start : start + size] for start in range(0, len(content), size)]


def ends_in_time(system: System, engine: sa.Engine, reply: Reply, timer: Clock) -> None:
    """Expect the call to be given up for lack of time."""
    call = make_call(settings=snapshot(limits={"call_timeout_seconds": TIMEOUT}))
    with pytest.raises(models.ProviderError) as caught:
        ask(system, make_access(engine, FakeProvider([reply]), monotonic=timer), call)
    assert (caught.value.provider, caught.value.status) == (system, None)
    assert caught.value.retryable is True
    (row,) = attempts(engine)
    assert (row["status"], row["cost_nusd"], row["response"]) == ("failed", None, None)
    assert row["error"]
    assert row["reserve_nusd"] > 0


@pytest.mark.parametrize("system", SYSTEMS)
@pytest.mark.parametrize("chunks", ["whitespace", "answer"])
def test_a_response_that_keeps_dripping_is_given_up(
    engine: sa.Engine, system: System, chunks: str
) -> None:
    """Each chunk comes well within the SDK's own timeout, which therefore never fires."""
    timer = Clock(1_000)
    pieces = in_ten_chunks(system) if chunks == "answer" else []
    body = SlowBody([*pieces, *[b" "] * 30], 1.5, timer, endless=True)
    ends_in_time(system, engine, slow_reply(body), timer)
    assert timer.now == 1_010.5  # the first chunk after the limit
    assert body.closed


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_response_that_ends_at_the_limit_is_too_late(engine: sa.Engine, system: System) -> None:
    timer = Clock(1_000)
    body = SlowBody(in_ten_chunks(system), 1, timer)
    ends_in_time(system, engine, slow_reply(body), timer)


@pytest.mark.parametrize("system", SYSTEMS)
def test_the_wait_for_headers_counts(engine: sa.Engine, system: System) -> None:
    timer = Clock(1_000)

    def reply(_request: httpx2.Request) -> httpx2.Response:
        timer.now += 6
        return slow_reply(SlowBody(in_ten_chunks(system), 0.5, timer))

    ends_in_time(system, engine, reply, timer)


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_slow_response_inside_the_limit_succeeds(engine: sa.Engine, system: System) -> None:
    """Only the monotonic clock counts: here the wall clock is moved by an hour during the call."""
    timer, wall = Clock(1_000), Clock()

    def reply(_request: httpx2.Request) -> httpx2.Response:
        wall.now += 3_600
        return slow_reply(SlowBody(in_ten_chunks(system), 0.99, timer))

    call = make_call(settings=snapshot(limits={"call_timeout_seconds": TIMEOUT}))
    access = make_access(engine, FakeProvider([reply, good(system)]), clock=wall, monotonic=timer)
    ask(system, access, call)
    assert timer.now == pytest.approx(1_009.9)
    (row,) = attempts(engine)
    assert (row["status"], row["response"]) == ("completed", good_body(system))

    timer.now += 100  # each call has its own time
    turn = make_call(turn=1, settings=call.settings)
    assert ask(system, access, turn).reused is False


def test_https_uses_the_operating_systems_certificates(
    engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = FakeProvider([good("typesafe"), good("openrouter")])
    contexts: list[object] = []

    def transport(*_args: object, verify: object = None, **_kwargs: object) -> httpx2.MockTransport:
        contexts.append(verify)
        return provider.transport

    monkeypatch.setattr(httpx2, "HTTPTransport", transport)
    access = make_access(engine, transport=None)
    ask1(access)
    ask2(access)
    assert len(provider.requests) == 2
    assert contexts
    for context in contexts:
        assert isinstance(context, truststore.SSLContext)
        assert context.verify_mode == ssl.CERT_REQUIRED
        assert context.check_hostname is True


def test_closing_leaves_the_engine_open(engine: sa.Engine) -> None:
    access = make_access(engine, FakeProvider([good("typesafe")]))
    ask1(access)
    access.close()
    assert len(attempts(engine)) == 1
