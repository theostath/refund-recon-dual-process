"""Secrets, people and home directories never enter a stored span."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from t09_support import (
    BASIC,
    OPENROUTER_KEY,
    PUBLIC_KEY,
    SECRET_KEY,
    TYPESAFE_KEY,
    attributes_of,
    exported,
    exported_spans,
    files_of,
    make_settings,
)

from recon import tracing
from recon.telemetry import Telemetry, start_telemetry

KEYS = (PUBLIC_KEY, SECRET_KEY, OPENROUTER_KEY, TYPESAFE_KEY)
PERSON = "someone-6e1"
REDACTED = "[redacted]"


def home(*parts: str, slash: str) -> str:
    """A path in a home directory, built here so that this file holds none."""
    return slash.join([*parts, PERSON, "project", "worker.py"])


def stored_everywhere(telemetry: Telemetry, text: str) -> bytes:
    """Put a text in every part of a span, and give the store's files."""
    tracer = telemetry.provider.get_tracer("some.library")
    with (
        pytest.raises(ValueError, match="failed"),
        tracer.start_as_current_span(f"name {text}") as span,
    ):
        span.set_attribute("plain", f"before {text} after")
        span.set_attribute("list", ["x", text])
        span.set_attribute("json", json.dumps({"deep": [{"er": text}]}))
        span.add_event(f"event {text}", {"detail": text})
        span.add_link(span.get_span_context(), {"detail": text})
        raise ValueError(f"failed with {text}")
    (found,) = exported_spans(telemetry.engine).values()
    assert "after" in attributes_of(found)["plain"]
    assert [event.attributes for event in found.events]
    assert found.links
    assert found.status.message
    return files_of(telemetry.engine)


@pytest.mark.parametrize("key", KEYS)
def test_our_keys_are_removed_from_every_part_of_a_span(telemetry: Telemetry, key: str) -> None:
    stored = stored_everywhere(telemetry, key)
    assert key.encode() not in stored
    assert REDACTED.encode() in stored


def test_the_resource_is_cleaned_too(monkeypatch: pytest.MonkeyPatch) -> None:
    path = home("", "home", slash="/")
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", f"key={SECRET_KEY},path={path},kept=yes")
    telemetry = start_telemetry(make_settings())
    with tracing.span("work"):
        pass
    (message,) = exported(telemetry.engine)
    found = {
        item.key: item.value.string_value for item in message.resource_spans[0].resource.attributes
    }
    assert (found["key"], found["path"], found["kept"]) == (REDACTED, "~/project/worker.py", "yes")
    assert SECRET_KEY.encode() not in files_of(telemetry.engine)
    telemetry.close()


@pytest.mark.parametrize("scheme", ["Bearer", "Basic", "bearer"])
def test_authorization_values_are_removed_from_text(telemetry: Telemetry, scheme: str) -> None:
    stored = stored_everywhere(telemetry, f"{scheme} {BASIC}")
    assert BASIC.encode() not in stored


@pytest.mark.parametrize(
    "name",
    [
        "authorization",
        "http.request.header.Authorization",
        "password",
        "new_password",
        "token",
        "client-token",
        "access_token",
        "session.cookie",
        "langfuse_secret_key",
        "api_key",
        "x-api-key",
    ],
)
def test_attributes_with_a_secret_name_lose_their_value(telemetry: Telemetry, name: str) -> None:
    with tracing.span("sign-in", {name: "hunter2-value"}) as span:
        span.add_event("tried", {name: "hunter2-value"})
    assert attributes_of(exported_spans(telemetry.engine)["sign-in"])[name] == REDACTED
    assert b"hunter2-value" not in files_of(telemetry.engine)


def test_token_counts_and_ordinary_words_stay(telemetry: Telemetry) -> None:
    kept: dict[str, Any] = {
        "input_tokens": 326,
        "gen_ai.usage.output_tokens": 57,
        "note": "A basic fare; the bearer of the ticket paid.",
        "secretary": "x",
    }
    with tracing.span("usage", kept):
        pass
    found = attributes_of(exported_spans(telemetry.engine)["usage"])
    assert {name: found[name] for name in kept} == kept


# People


def test_people_and_clients_get_pseudonyms(telemetry: Telemetry) -> None:
    given = {
        "user_id": PERSON,
        "langfuse.user.id": PERSON,
        "authenticatedUser": PERSON,
        "client_id": "client-88c",
        "actor": f"user:{PERSON}",
    }
    with telemetry.provider.get_tracer("dbos-tracer").start_as_current_span(
        "decide", attributes=given
    ):
        pass
    found = attributes_of(exported_spans(telemetry.engine)["decide"])
    person = telemetry.pseudonym(f"user:{PERSON}")
    assert found == {
        "user_id": person,
        "langfuse.user.id": person,
        "authenticatedUser": person,
        "client_id": telemetry.pseudonym("client:client-88c"),
        "actor": person,
    }
    stored = files_of(telemetry.engine)
    assert PERSON.encode() not in stored
    assert b"client-88c" not in stored


def test_a_pseudonym_is_stable_here_and_different_elsewhere(
    telemetry: Telemetry, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    first = telemetry.pseudonym("user:u-1")
    assert re.fullmatch(r"user:[0-9a-f]{16}", first)
    others = {telemetry.pseudonym(one) for one in ("user:u-2", "client:u-1", "user:u-1 ")}
    assert len(others | {first}) == 4
    telemetry.close()
    again = start_telemetry(make_settings())
    assert again.pseudonym("user:u-1") == first
    again.close()
    monkeypatch.setenv("RECON_DATA_DIR", str(tmp_path / "another-machine"))
    elsewhere = start_telemetry(make_settings())
    assert elsewhere.pseudonym("user:u-1") != first
    elsewhere.close()


@pytest.mark.parametrize("identity", ["system:worker", "agent:system2", "cli:local"])
def test_identities_that_are_nobody_stay_readable(telemetry: Telemetry, identity: str) -> None:
    assert telemetry.pseudonym(identity) == identity
    with tracing.span("work", {"actor": identity}):
        pass
    assert attributes_of(exported_spans(telemetry.engine)["work"])["actor"] == identity


# Home directories


@pytest.mark.parametrize(
    "path",
    [
        home("C:", "Users", slash="\\"),
        home("d:", "Users", slash="/"),
        home("", "home", slash="/"),
        home("", "Users", slash="/"),
    ],
)
def test_home_directories_become_a_tilde(telemetry: Telemetry, path: str) -> None:
    stored = stored_everywhere(telemetry, path)
    assert PERSON.encode() not in stored
    plain = attributes_of(exported_spans(telemetry.engine).popitem()[1])["plain"]
    assert plain.replace("\\", "/") == "before ~/project/worker.py after"


def test_a_stack_trace_keeps_everything_but_the_home_directory(telemetry: Telemetry) -> None:
    path = home("C:", "Users", slash="\\")
    code = compile("def fail():\n    raise ValueError('bad row')\nfail()", path, "exec")
    with pytest.raises(ValueError, match="bad row"), tracing.span("step"):
        exec(code, {})  # noqa: S102 - only this gives a stack trace with a chosen path
    (event,) = exported_spans(telemetry.engine)["step"].events
    found = {item.key: item.value.string_value for item in event.attributes}
    assert '~\\project\\worker.py", line 2, in fail' in found["exception.stacktrace"]
    assert found["exception.message"] == "bad row"
    assert PERSON.encode() not in files_of(telemetry.engine)
