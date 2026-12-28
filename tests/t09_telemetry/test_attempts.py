"""Each attempt has one span, built from its row."""

import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from typing import Any

import pytest
import sqlalchemy as sa
from opentelemetry.trace import StatusCode
from t09_support import (
    CASE,
    HAIKU,
    RUN,
    START,
    add_attempt,
    attributes_of,
    exported,
    exported_spans,
    make_settings,
    spans_in,
)

from recon import tracing
from recon.telemetry import StoredSpan, Telemetry, read_spans, read_status, start_telemetry

WORKFLOW = f"case:{RUN}:{CASE}"
START_NS = int(START) * 10**9


def attempt_spans(telemetry: Telemetry) -> dict[str, StoredSpan]:
    """The attempt spans of the usual run, by attempt ID."""
    return {
        span.attributes["attempt_id"]: span
        for span in read_spans(telemetry.engine, run_id=RUN)
        if "attempt_id" in span.attributes
    }


def test_a_paid_attempt_becomes_a_generation(telemetry: Telemetry, app: sa.Engine) -> None:
    add_attempt(app)
    prompt = [{"role": "user", "content": "€40 λιγότερα"}]
    with tracing.span("step"):
        assert telemetry.record_attempts(app, workflow_id=WORKFLOW, prompt=prompt) == 1
    span = attempt_spans(telemetry)["attempt-1"]
    found = dict(span.attributes)
    assert json.loads(found.pop("langfuse.observation.usage_details")) == {
        "input": 326,
        "output": 57,
    }
    cost = json.loads(found.pop("langfuse.observation.cost_details"), parse_float=Decimal)
    assert set(cost) == {"total"}
    assert abs(cost["total"] - Decimal("0.0000611")) < Decimal("1e-12")
    assert json.loads(found.pop("langfuse.observation.input")) == prompt
    output = json.loads(found.pop("langfuse.observation.output"))
    assert output["choices"][0]["message"]["content"] == "Ελλιπής επιστροφή."
    assert found == {
        "langfuse.observation.type": "generation",
        "langfuse.observation.model.name": f"{HAIKU}-20261001",
        "langfuse.session.id": RUN,
        "attempt_id": "attempt-1",
        "attempt_number": 1,
        "workflow_id": WORKFLOW,
        "purpose": "investigate",
        "turn": 1,
        "revision": 0,
        "output_try": 0,
        "request_hash": "ab" * 32,
        "provider": "openrouter",
        "model": HAIKU,
        "mode": "live",
        "status": "completed",
        "run_id": RUN,
        "case_id": CASE,
        "process_id": 4242,
        "system": "system2",
        "cost_nusd": 61_100,
    }
    assert (span.start_ns, span.end_ns) == (START_NS, START_NS + 1_500_000_000)
    assert (span.scope, span.state) == ("recon", "pending")
    spans = exported_spans(telemetry.engine)
    assert span.parent_span_id == spans["step"].span_id.hex()
    assert span.trace_id == spans["step"].trace_id.hex()


def test_jev_has_its_cost_and_the_requested_model(telemetry: Telemetry, app: sa.Engine) -> None:
    changes: dict[str, Any] = {"provider": "typesafe", "model": "jev-1.16.0", "served_model": None}
    add_attempt(app, cost_nusd=5_040, client_id="client-7", **changes)
    telemetry.record_attempts(app, workflow_id=WORKFLOW)
    found = attempt_spans(telemetry)["attempt-1"].attributes
    assert found["system"] == "system1"
    assert found["langfuse.observation.model.name"] == "jev-1.16.0"
    assert json.loads(found["langfuse.observation.cost_details"]) == {
        "total": pytest.approx(5.04e-6, rel=1e-9)
    }
    assert found["client_id"] == telemetry.pseudonym("client:client-7")
    assert "langfuse.observation.input" not in found


def test_an_unknown_cost_is_absent_and_never_zero(telemetry: Telemetry, app: sa.Engine) -> None:
    lost: dict[str, Any] = {"input_tokens": None, "output_tokens": None, "response": None}
    add_attempt(app, "lost", status="started", finished_at=None, cost_nusd=None, **lost)
    add_attempt(
        app, "refused", attempt_number=2, status="failed", error="rate limit", cost_nusd=0, **lost
    )
    assert telemetry.record_attempts(app, workflow_id=WORKFLOW) == 2
    spans = attempt_spans(telemetry)
    unknown, refused = spans["lost"], spans["refused"]
    assert "cost_nusd" not in unknown.attributes
    assert "langfuse.observation.cost_details" not in unknown.attributes
    assert "langfuse.observation.usage_details" not in unknown.attributes
    assert "langfuse.observation.output" not in unknown.attributes
    assert unknown.start_ns == unknown.end_ns == START_NS
    assert refused.attributes["cost_nusd"] == 0
    assert json.loads(refused.attributes["langfuse.observation.cost_details"]) == {"total": 0}
    status = {
        attributes_of(span)["attempt_id"]: (span.status.code, span.status.message)
        for span in _protos(telemetry)
    }
    assert status["lost"][0] == status["refused"][0] == StatusCode.ERROR.value
    assert status["refused"][1] == "rate limit"


def _protos(telemetry: Telemetry) -> list[Any]:
    return [span for message in exported(telemetry.engine) for span in spans_in(message)]


def test_a_reused_attempt_emits_nothing_also_after_a_restart(
    telemetry: Telemetry, app: sa.Engine
) -> None:
    add_attempt(app)
    add_attempt(app, "of-another-case", workflow_id=f"case:{RUN}:case-2", case_id="case-2")
    assert telemetry.record_attempts(app, workflow_id=WORKFLOW) == 1
    assert telemetry.record_attempts(app, workflow_id=WORKFLOW) == 0
    telemetry.close()
    second = start_telemetry(make_settings())
    assert second.record_attempts(app, workflow_id=WORKFLOW) == 0
    add_attempt(app, "attempt-2", attempt_number=2)
    assert second.record_attempts(app, workflow_id=WORKFLOW) == 1
    assert set(attempt_spans(second)) == {"attempt-1", "attempt-2"}
    assert read_status(second.engine).spans == 2
    second.close()


def test_an_attempt_that_could_not_be_stored_is_recorded_later(
    telemetry: Telemetry, app: sa.Engine
) -> None:
    add_attempt(app)
    broken = "CREATE TRIGGER broken BEFORE INSERT ON spans BEGIN SELECT RAISE(ABORT, 'no'); END"
    with telemetry.engine.begin() as connection:
        connection.execute(sa.text(broken))
    telemetry.record_attempts(app, workflow_id=WORKFLOW)
    assert telemetry.failed_writes == 1
    with telemetry.engine.begin() as connection:
        connection.execute(sa.text("DROP TRIGGER broken"))
    telemetry.record_attempts(app, workflow_id=WORKFLOW)
    assert set(attempt_spans(telemetry)) == {"attempt-1"}


def test_threads_give_an_attempt_one_span(telemetry: Telemetry, app: sa.Engine) -> None:
    for number in range(1, 6):
        add_attempt(app, f"attempt-{number}", attempt_number=number)
    barrier = Barrier(8)

    def record(_number: int) -> int:
        barrier.wait()
        return telemetry.record_attempts(app, workflow_id=WORKFLOW)

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(record, range(8))) == 5
    assert read_status(telemetry.engine).spans == 5
    assert len(attempt_spans(telemetry)) == 5
    assert telemetry.failed_writes == 0


def test_a_replayed_attempt_is_stored_and_never_queued(
    telemetry: Telemetry, app: sa.Engine
) -> None:
    add_attempt(app, mode="replay")
    telemetry.record_attempts(app, workflow_id=WORKFLOW)
    span = attempt_spans(telemetry)["attempt-1"]
    assert span.state is None
    assert span.attributes["cost_nusd"] == 61_100
