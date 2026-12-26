"""The System 2 models a run can use, choosing one, and the size of a request.

The rules for pinning come from https://openrouter.ai/docs/guides/routing/provider-selection.md and
https://openrouter.ai/docs/guides/features/service-tiers.md.
"""

from decimal import Decimal
from itertools import product
from typing import Any

import pytest
import sqlalchemy as sa
from t05_support import (
    HAIKU,
    JEV,
    MAX_TOKENS,
    SYSTEMS,
    FakeProvider,
    System,
    add_attempt,
    ask,
    ask1,
    ask2,
    attempts,
    compact,
    good,
    make_access,
    make_call,
    snapshot,
)

from recon import models
from recon.config import Settings

MISTRAL = "mistralai/mistral-5-flash"
TERRA = "openai/gpt-6.1-terra"
SONNET = "anthropic/claude-sonnet-5.6"

# provider, nano-dollars for a token in and out, limit for a case
TABLE = {
    HAIKU: ("anthropic", 100, 500, 50_000_000),
    MISTRAL: ("mistral/zdr", 105, 300, 50_000_000),
    TERRA: ("openai", 1_000, 5_000, 150_000_000),
    SONNET: ("anthropic", 2_000, 10_000, 300_000_000),
}
each_model = pytest.mark.parametrize("model", TABLE)


def test_the_catalogue() -> None:
    found = {
        name: (m.provider, m.price.input_nusd, m.price.output_nusd, m.case_cost_nusd)
        for name, m in models.SYSTEM2_MODELS.items()
    }
    assert found == TABLE
    assert list(models.SYSTEM2_MODELS) == list(TABLE)  # lists show them in this order
    assert {m.efforts for m in models.SYSTEM2_MODELS.values()} == {("low", "high")}
    assert {JEV: models.Price(input_nusd=42, output_nusd=0)} == models.SYSTEM1_PRICES


def test_the_default_settings_agree_with_the_catalogue() -> None:
    default = Settings().snapshot()
    assert default.system2.model == HAIKU
    assert models.choose_system2(default, HAIKU) == default


@each_model
@pytest.mark.parametrize("effort", ["low", "high"])
def test_choosing_a_model(model: str, effort: str) -> None:
    before = snapshot(limits={"tool_turns": 3})
    saved = before.model_dump()
    chosen = models.choose_system2(before, model, effort)
    provider, _, _, case_limit = TABLE[model]
    assert chosen.model_dump() == saved | {
        "system2": {
            "model": model,
            "effort": effort,
            "max_tokens": MAX_TOKENS,
            "provider": provider,
            "case_cost_nusd": case_limit,
        }
    }
    assert before.model_dump() == saved


def test_the_effort_stays_unless_given() -> None:
    before = snapshot(system2={"effort": "high"})
    assert models.choose_system2(before, TERRA).system2.effort == "high"
    with pytest.raises(models.InvalidCall):
        models.choose_system2(snapshot(system2={"effort": "medium"}), TERRA)


def test_a_model_from_the_environment_gets_its_own_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SYSTEM2__MODEL", TERRA)
    default = Settings().snapshot()
    chosen = models.choose_system2(default, default.system2.model)
    assert (chosen.system2.model, chosen.system2.provider) == (TERRA, "openai")
    assert chosen.system2.case_cost_nusd == 150_000_000


def test_an_unknown_choice_names_the_allowed_ones() -> None:
    with pytest.raises(models.InvalidCall) as caught:
        models.choose_system2(snapshot(), "openai/gpt-6.1-terra:nitro")
    assert all(model in str(caught.value) for model in TABLE)
    with pytest.raises(models.InvalidCall) as caught:
        models.choose_system2(snapshot(), MISTRAL, "max")
    assert "low" in str(caught.value)
    assert "high" in str(caught.value)


@pytest.mark.parametrize(
    "system2",
    [
        {"model": "nobody/unknown-1"},
        {"model": f"{HAIKU}:nitro"},
        {"model": TERRA},  # with the default's provider
        {"model": TERRA, "provider": "openai/fast"},
        {"model": MISTRAL, "provider": "mistral"},
        {"provider": "google-vertex"},
        {"effort": "medium"},
    ],
    ids=lambda system2: "-".join(system2.values()).replace("/", "_"),
)
@pytest.mark.parametrize("mode", ["live", "replay"])
def test_a_call_outside_the_catalogue_is_refused(
    engine: sa.Engine, system2: dict[str, str], mode: str
) -> None:
    provider = FakeProvider()
    with pytest.raises(models.InvalidCall) as caught:
        ask2(
            make_access(engine, provider),
            make_call(settings=snapshot(mode, system2=system2)),
        )
    assert caught.value.retryable is False
    assert provider.requests == []
    assert attempts(engine) == []


@each_model
def test_each_model_is_pinned_and_paid_at_its_own_price(engine: sa.Engine, model: str) -> None:
    """The table's price must be the highest one possible.

    `openai` also names `openai/fast`, at twice the price, once that tier is let in, and a default
    tier set for the workspace does so. `service_tier` keeps it out, and `max_price` refuses it.
    """
    provider = FakeProvider([good("openrouter")])
    settings = models.choose_system2(snapshot(), model, "high")
    ask2(make_access(engine, provider), make_call(settings=settings))
    slug, price_in, price_out, _ = TABLE[model]
    body = provider.body()
    assert (body["model"], body["reasoning"]) == (model, {"effort": "high"})
    assert body["service_tier"] == "default"
    routing = dict(body["provider"])
    maximum = routing.pop("max_price")
    assert routing == {"order": [slug], "allow_fallbacks": False, "require_parameters": True}
    # Dollars for a million tokens. The guide shows numbers and the API's schema strings.
    assert {name: Decimal(str(value)) for name, value in maximum.items()} == {
        "prompt": Decimal(price_in) / 1_000,
        "completion": Decimal(price_out) / 1_000,
    }
    (row,) = attempts(engine)
    assert row["model"] == model
    size = len(compact(body))
    assert row["reserve_nusd"] == (size + 500) * price_in + MAX_TOKENS * price_out


@each_model
def test_each_model_has_its_own_limit_for_a_case(engine: sa.Engine, model: str) -> None:
    settings = models.choose_system2(snapshot(), model)
    limit = TABLE[model][3]
    same = {"run_id": "run-1", "case_id": "case-1"}
    provider = FakeProvider([good("openrouter")])
    access = make_access(engine, provider)
    ask2(access, make_call(settings=settings))
    (row,) = attempts(engine)
    left = limit - row["cost_nusd"] - row["reserve_nusd"]
    add_attempt(engine, **same, cost_nusd=left)
    provider.replies.append(good("openrouter"))
    ask2(access, make_call(settings=settings, turn=1))  # exactly at the limit
    with pytest.raises(models.LimitExceeded) as caught:
        ask2(access, make_call(settings=settings, turn=2))
    assert caught.value.limit == "case"


def test_every_choice_has_its_own_hash(engine: sa.Engine) -> None:
    access = make_access(engine, recordings=None)
    found = set()
    for model, effort in product(TABLE, ("low", "high")):
        settings = models.choose_system2(snapshot("replay"), model, effort)
        with pytest.raises(models.UnknownRequest) as caught:
            ask2(access, make_call(settings=settings))
        found.add(caught.value.request_hash)
    assert len(found) == 8


def ask_with(system: System, access: models.ModelAccess, text: str) -> object:
    """The usual request with some text added."""
    if system == "typesafe":
        return ask1(access, state=text)
    return ask2(access, messages=[{"role": "user", "content": text}])


@pytest.mark.parametrize("system", SYSTEMS)
def test_a_request_over_100_000_bytes_is_refused(engine: sa.Engine, system: System) -> None:
    """Above that size Haiku and Terra cost more. A `€` is three bytes."""
    assert models.MAX_REQUEST_BYTES == 100_000
    provider = FakeProvider([good(system)])
    access = make_access(engine, provider)
    ask_with(system, access, "€")
    rest = 100_000 - len(compact(provider.body()))
    before = attempts(engine)
    largest = "€" * (rest // 3 + 1) + "x" * (rest % 3)
    with pytest.raises(models.InvalidCall) as caught:
        ask_with(system, access, largest + "x")
    assert caught.value.retryable is False
    assert len(provider.requests) == 1
    assert attempts(engine) == before

    provider.replies.append(good(system))
    ask_with(system, access, largest)
    assert len(compact(provider.body())) == 100_000
    assert len(attempts(engine)) == 2


def test_an_unpriced_system1_model_is_refused(engine: sa.Engine) -> None:
    settings: Any = snapshot()
    other = settings.system1.model_copy(update={"model": "jev-latest"})
    call = make_call(settings=settings.model_copy(update={"system1": other}))
    provider = FakeProvider()
    with pytest.raises(models.InvalidCall):
        ask("typesafe", make_access(engine, provider), call)
    assert provider.requests == []
    assert attempts(engine) == []
