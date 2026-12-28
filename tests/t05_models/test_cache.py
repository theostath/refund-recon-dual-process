"""The cache marker behind the system prompt (A-23)."""

import json

import pytest
import sqlalchemy as sa
from t05_support import (
    MARKED,
    MESSAGES,
    FakeProvider,
    ask2,
    good,
    make_access,
    make_call,
    snapshot,
)

from recon import models

CLAUDE = ("anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.6")


def sent(engine: sa.Engine, model: str, **changes: object) -> dict[str, object]:
    """The body that the provider gets."""
    provider = FakeProvider([good("openrouter")])
    settings = models.choose_system2(snapshot(), model)
    ask2(make_access(engine, provider), make_call(settings=settings), **changes)
    return provider.body()


@pytest.mark.parametrize("model", CLAUDE)
def test_the_system_prompt_of_claude_is_marked(engine: sa.Engine, model: str) -> None:
    """Only the system prompt: what is private to a case is never written to the cache."""
    body = sent(engine, model)
    assert body["messages"] == [MARKED, MESSAGES[1]]
    assert json.dumps(body).count("cache_control") == 1


@pytest.mark.parametrize("model", sorted(set(models.SYSTEM2_MODELS) - set(CLAUDE)))
def test_other_models_get_no_marker(engine: sa.Engine, model: str) -> None:
    """They cache by themselves, and `require_parameters` could leave nobody to answer."""
    body = sent(engine, model)
    assert body["messages"] == list(MESSAGES)
    assert "cache_control" not in json.dumps(body)


def test_a_conversation_without_a_system_prompt_gets_no_marker(engine: sa.Engine) -> None:
    body = sent(engine, CLAUDE[0], messages=[MESSAGES[1]])
    assert body["messages"] == [MESSAGES[1]]


def test_the_callers_messages_stay_as_they_are(engine: sa.Engine) -> None:
    before = json.dumps(MESSAGES)
    sent(engine, CLAUDE[0])
    assert json.dumps(MESSAGES) == before
