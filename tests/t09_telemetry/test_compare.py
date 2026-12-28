"""Comparing a run with what Langfuse has (AC-9)."""

from decimal import Decimal
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from pydantic import SecretStr
from t09_support import (
    BASE_URL,
    CASE,
    PUBLIC_KEY,
    RUN,
    SECRET_KEY,
    Clock,
    FakeLangfuse,
    Stored,
    add_attempt,
    emit,
    make_sender,
)

from recon import tracing
from recon.outbox import CompareError, Comparison, Sender, compare_run
from recon.telemetry import Telemetry, bind

WORKFLOW = f"case:{RUN}:{CASE}"
GROUPS = ("doubled", "uncertain", "missing", "cost_differs", "matching")


def compare(telemetry: Telemetry, langfuse: FakeLangfuse, run_id: str = RUN) -> Comparison:
    return compare_run(
        telemetry.engine,
        run_id=run_id,
        base_url=BASE_URL,
        public_key=SecretStr(PUBLIC_KEY),
        secret_key=SecretStr(SECRET_KEY),
        transport=langfuse.transport,
    )


def groups(comparison: Comparison) -> dict[str, list[str]]:
    """The names in each group that is not empty."""
    found = {name: sorted(span.name for span in getattr(comparison, name)) for name in GROUPS}
    return {name: names for name, names in found.items() if names}


def paid_run(telemetry: Telemetry, app: sa.Engine) -> None:
    """A run with a DBOS span in a trace of its own, and one paid attempt."""
    dbos = telemetry.provider.get_tracer("dbos-tracer")
    dbos.start_span("workflow", attributes={"operationUUID": WORKFLOW}).end()
    add_attempt(app)
    with bind(run_id=RUN, case_id=CASE), tracing.span("investigate"):
        telemetry.record_attempts(app, workflow_id=WORKFLOW)


def attempt_of(langfuse: FakeLangfuse) -> dict[str, Any]:
    """The only observation with a cost."""
    (found,) = [one for one in langfuse.observations if one["totalCost"]]
    return found


def test_a_run_without_a_crash_matches(
    telemetry: Telemetry, app: sa.Engine, langfuse: FakeLangfuse, sender: Sender
) -> None:
    paid_run(telemetry, app)
    with telemetry.provider.get_tracer("fastapi").start_as_current_span(
        "never sent", attributes={"run_id": RUN}
    ):
        pass
    emit("of another run", run_id="run-2")
    sender.send_due()
    found = compare(telemetry, langfuse)
    assert list(groups(found)) == ["matching"]
    assert len(found.matching) == 3
    assert found.local_cost_nusd == 61_100
    assert isinstance(found.langfuse_cost_usd, Decimal)
    assert abs(found.langfuse_cost_usd - Decimal("0.0000611")) < Decimal("1e-12")


@pytest.mark.parametrize(("change", "group"), [(9e-7, "matching"), (1.1e-6, "cost_differs")])
@pytest.mark.parametrize("sign", [1, -1])
def test_costs_may_differ_by_a_millionth_of_a_dollar(
    telemetry: Telemetry,
    app: sa.Engine,
    langfuse: FakeLangfuse,
    sender: Sender,
    change: float,
    group: str,
    sign: int,
) -> None:
    paid_run(telemetry, app)
    sender.send_due()
    one = attempt_of(langfuse)
    one["totalCost"] += sign * change
    found = compare(telemetry, langfuse)
    paid = {
        name for name in GROUPS for span in getattr(found, name) if "attempt_id" in span.attributes
    }
    assert paid == {group}
    assert len(found.matching) + len(found.cost_differs) == 3


def test_an_unknown_cost_matches_nothing_and_zero_but_not_a_price(
    telemetry: Telemetry, app: sa.Engine, langfuse: FakeLangfuse, sender: Sender
) -> None:
    for number in range(3):
        add_attempt(app, f"a-{number}", attempt_number=number + 1, cost_nusd=None)
    telemetry.record_attempts(app, workflow_id=WORKFLOW)
    sender.send_due()
    for one, cost in zip(langfuse.observations, (None, 0, 0.0004), strict=True):
        one["totalCost"] = cost
    found = compare(telemetry, langfuse)
    assert (len(found.matching), len(found.cost_differs)) == (2, 1)


def test_missing_uncertain_and_doubled_spans_are_listed(
    telemetry: Telemetry, app: sa.Engine, langfuse: FakeLangfuse, clock: Clock
) -> None:
    langfuse.answers = [Stored(httpx2.ReadTimeout("slow"))]
    sender = make_sender(telemetry, langfuse, clock)
    emit("kept, not confirmed")
    sender.send_due()
    clock.now += 100
    langfuse.answers = [httpx2.ReadTimeout("slow")]
    emit("lost, not confirmed")
    sender.send_due()
    clock.now += 100
    paid_run(telemetry, app)
    emit("gone")
    sender.send_due()
    langfuse.observations.append(dict(attempt_of(langfuse)))
    gone = [one for one in langfuse.observations if one["type"] == "SPAN"][-1]
    langfuse.observations.remove(gone)
    emit("not sent yet")
    found = compare(telemetry, langfuse)
    assert len(found.doubled) == 1
    assert found.doubled[0].attributes["attempt_id"] == "attempt-1"
    assert groups(found) | {"doubled": []} == {
        "doubled": [],
        "uncertain": ["kept, not confirmed", "lost, not confirmed"],
        "missing": ["gone", "not sent yet"],
        "matching": ["investigate", "workflow"],
    }
    assert found.local_cost_nusd == 61_100
    assert abs(found.langfuse_cost_usd - Decimal("0.0001222")) < Decimal("1e-12")


def test_a_doubled_uncertain_span_is_doubled(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender
) -> None:
    langfuse.answers = [Stored(httpx2.ReadTimeout("slow"))]
    emit("a")
    sender.send_due()
    langfuse.observations *= 2
    assert groups(compare(telemetry, langfuse)) == {"doubled": ["a"]}


def test_the_same_span_id_in_another_trace_is_not_ours(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender
) -> None:
    emit("a")
    emit("b")
    sender.send_due()
    first, second = langfuse.observations
    langfuse.observations = [first, second | {"traceId": first["traceId"]}]
    assert groups(compare(telemetry, langfuse)) == {"matching": ["a"], "missing": ["b"]}


@pytest.mark.parametrize("empty_first_page", [False, True])
def test_every_page_is_read(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, empty_first_page: bool
) -> None:
    with tracing.span("root", {"run_id": RUN}):
        for number in range(6):
            emit(f"span-{number}")
    sender.send_due()
    # The two copies are on different pages.
    langfuse.observations.append(langfuse.observations[0] | {"startTime": "2020-01-02T00:00:00Z"})
    langfuse.page_size = 2
    langfuse.empty_first_page = empty_first_page
    found = compare(telemetry, langfuse)
    assert len(found.doubled) == 1
    assert len(found.matching) == 6
    assert [request.method for request in langfuse.requests].count("GET") >= 4


def test_an_unknown_run_is_an_error_and_not_a_match(
    telemetry: Telemetry, langfuse: FakeLangfuse
) -> None:
    emit("a")
    with pytest.raises(CompareError, match="run-unknown"):
        compare(telemetry, langfuse, "run-unknown")
    assert langfuse.requests == []


@pytest.mark.parametrize(
    "answer", [httpx2.Response(500), httpx2.ConnectError("refused"), httpx2.Response(200, text="?")]
)
def test_an_unreachable_langfuse_is_an_error_and_not_a_missing_span(
    telemetry: Telemetry, langfuse: FakeLangfuse, answer: httpx2.Response | Exception
) -> None:
    emit("a")
    langfuse.answers = [answer]
    with pytest.raises(CompareError):
        compare(telemetry, langfuse)


def busy(langfuse: FakeLangfuse, refusals: int, after: str = "7") -> httpx2.MockTransport:
    """Langfuse, which first refuses that many requests because there were too many."""
    left = [refusals]

    def answer(request: httpx2.Request) -> httpx2.Response:
        if left[0]:
            left[0] -= 1
            return httpx2.Response(429, headers={"Retry-After": after} if after else {})
        return langfuse.transport.handle_request(request)

    return httpx2.MockTransport(answer)


def compare_busy(
    telemetry: Telemetry, transport: httpx2.MockTransport, waits: list[float]
) -> Comparison:
    return compare_run(
        telemetry.engine,
        run_id=RUN,
        base_url=BASE_URL,
        public_key=SecretStr(PUBLIC_KEY),
        secret_key=SecretStr(SECRET_KEY),
        transport=transport,
        sleep=waits.append,
    )


@pytest.mark.parametrize(("after", "pause"), [("7", 7), ("0", 1), ("", 1), ("soon", 1)])
def test_a_busy_langfuse_is_asked_again_after_its_pause(
    telemetry: Telemetry,
    app: sa.Engine,
    langfuse: FakeLangfuse,
    sender: Sender,
    after: str,
    pause: int,
) -> None:
    """The free plan allows 30 requests a minute, and a run of the evaluation has 50 cases."""
    paid_run(telemetry, app)
    sender.send_due()
    waits: list[float] = []
    found = compare_busy(telemetry, busy(langfuse, 2, after), waits)
    assert waits == [pause, pause]
    assert list(groups(found)) == ["matching"]


@pytest.mark.parametrize(("after", "waited"), [("7", 5), ("3600", 0)])
def test_a_langfuse_that_stays_busy_is_an_error(
    telemetry: Telemetry,
    app: sa.Engine,
    langfuse: FakeLangfuse,
    sender: Sender,
    after: str,
    waited: int,
) -> None:
    paid_run(telemetry, app)
    sender.send_due()
    waits: list[float] = []
    with pytest.raises(CompareError, match="429"):
        compare_busy(telemetry, busy(langfuse, 1_000, after), waits)
    assert len(waits) == waited
