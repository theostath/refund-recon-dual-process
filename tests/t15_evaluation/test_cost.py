"""`recon cost`: what we spent by our own count, and by OpenRouter's (AC-15)."""

from typing import Any

import httpx2
import pytest
from t15_world import DOLLAR, OPENROUTER_KEY, Done, World, assert_private

from recon import store


def key_body(usage: object) -> dict[str, Any]:
    """OpenRouter's answer about a key. Its label shows part of the key."""
    return {
        "data": {
            "label": "sk-or-v1-5c2...0de",
            "usage": usage,
            "limit": 7,
            "limit_remaining": 5.5,
            "is_free_tier": False,
        }
    }


class OpenRouter:
    """Answers about the key, and keeps the requests."""

    def __init__(self, answer: httpx2.Response | Exception) -> None:
        self.answer = answer
        self.requests: list[httpx2.Request] = []

    def __call__(self, _transport: object, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def ask(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    answer: httpx2.Response | Exception,
    **environment: str,
) -> tuple[Done, OpenRouter]:
    """Run `recon cost --openrouter` with this answer."""
    provider = OpenRouter(answer)
    monkeypatch.setattr(
        httpx2.HTTPTransport,
        "handle_request",
        lambda transport, request: provider(transport, request),
    )
    return world.run("cost", "--openrouter", **environment), provider


def assert_no_key(done: Done) -> None:
    """No key, and no part of one."""
    assert "sk-or" not in done.out + done.err
    assert OPENROUTER_KEY not in done.out + done.err
    assert_private(done.out + done.err)


def test_our_total_is_over_every_database(world: World) -> None:
    """The console's, the evaluation's and those of live demos."""
    world.spend(250_000_000, path=world.var / "application.sqlite")
    world.spend(1_000_000_000)
    world.spend(30_000_000, path=world.var / "demo" / "x" / "application.sqlite")

    done = world.run("cost")

    assert done.code == 0, done.err
    assert "$1.280000" in done.out
    assert_no_key(done)


def test_an_unknown_cost_is_shown_apart_with_its_reserve(world: World) -> None:
    world.spend(1_000_000_000)
    world.spend(None, reserve=3_000_000)
    world.spend(None, reserve=4_000_000)

    done = world.run("cost")

    assert "$1.000000" in done.out
    assert "$0.007000" in done.out
    assert "2 calls" in done.out and "unknown" in done.out


def test_replayed_calls_cost_nothing(world: World) -> None:
    world.spend(5_000)
    with world.writing() as session:
        session.execute(store.attempts.update().values(mode="replay"))

    assert "$0.000000" in world.run("cost").out


def test_without_a_database_it_makes_none(world: World) -> None:
    done = world.run("cost")

    assert done.code == 0, done.err
    assert "$0.000000" in done.out
    assert not world.var.exists()


@pytest.mark.parametrize(
    ("usage", "shown", "code"),
    [(1.2345678, "$1.234568", 0), (5, "$5.000000", 0), (5.000001, "$5.000001", 1)],
)
def test_openrouters_figure_and_whether_it_is_within_five_dollars(
    world: World, monkeypatch: pytest.MonkeyPatch, usage: float, shown: str, code: int
) -> None:
    done, provider = ask(world, monkeypatch, httpx2.Response(200, json=key_body(usage)))

    assert done.code == code, done
    assert shown in done.out
    assert "OpenRouter" in done.out
    assert_no_key(done)
    (request,) = provider.requests
    assert (request.method, str(request.url)) == ("GET", "https://openrouter.ai/api/v1/key")
    assert request.headers["authorization"] == f"Bearer {OPENROUTER_KEY}"


@pytest.mark.parametrize(
    "answer",
    [
        httpx2.Response(401, json={"error": {"message": f"bad key {OPENROUTER_KEY}"}}),
        httpx2.Response(200, content=b"<html>"),
        httpx2.Response(200, json={"data": {}}),
        httpx2.Response(200, json=key_body("much")),
        httpx2.Response(200, json=[]),
        httpx2.ConnectError(f"no route for {OPENROUTER_KEY}"),
    ],
    ids=["401", "no-json", "no-usage", "no-number", "list", "offline"],
)
def test_without_an_answer_our_own_total_still_shows(
    world: World, monkeypatch: pytest.MonkeyPatch, answer: httpx2.Response | Exception
) -> None:
    world.spend(DOLLAR)

    done, _ = ask(world, monkeypatch, answer)

    assert done.code == 1
    assert "$1.000000" in done.out
    assert done.err.startswith("recon: ") and done.err.count("\n") == 1
    assert "OpenRouter" in done.err
    assert_no_key(done)


@pytest.mark.parametrize(
    ("environment", "word"),
    [({"OPENROUTER_API_KEY": ""}, "OPENROUTER_API_KEY"), ({"MODEL_MODE": "replay"}, "MODEL_MODE")],
)
def test_no_question_without_a_key_or_in_replay(
    world: World, monkeypatch: pytest.MonkeyPatch, environment: dict[str, str], word: str
) -> None:
    done, provider = ask(world, monkeypatch, httpx2.Response(200, json=key_body(1)), **environment)

    assert done.code == 1
    assert word in done.err
    assert provider.requests == []
