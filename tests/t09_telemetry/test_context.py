"""What every span of ours carries, and how a case keeps one trace."""

import os

import pytest
import sqlalchemy as sa
from t09_support import CASE, RUN, add_case, attributes_of, exported_spans

from recon import store, tracing
from recon.telemetry import Telemetry, bind, read_spans, save_traceparent


def test_bound_values_are_on_every_span_of_ours(telemetry: Telemetry) -> None:
    with bind(run_id=RUN), tracing.span("run"):
        with (
            bind(case_id=CASE, system="system2", workflow_id=f"case:{RUN}:{CASE}"),
            tracing.span("turn"),
            tracing.span("tool", {"system": "code"}),
        ):
            pass
        with tracing.span("after"):
            pass
    with tracing.span("outside"):
        pass
    found = {name: attributes_of(span) for name, span in exported_spans(telemetry.engine).items()}
    own = {"process_id": os.getpid()}
    run = own | {"run_id": RUN, "langfuse.session.id": RUN}
    case = run | {"case_id": CASE, "workflow_id": f"case:{RUN}:{CASE}"}
    assert found["outside"] == own
    assert found["run"] == found["after"] == run
    assert found["turn"] == case | {"system": "system2"}
    assert found["tool"] == case | {"system": "code"}


def test_a_binding_ends_with_its_block_also_after_an_error(telemetry: Telemetry) -> None:
    with pytest.raises(ValueError, match="boom"), bind(run_id=RUN):
        raise ValueError("boom")
    with tracing.span("later"):
        pass
    assert "run_id" not in attributes_of(exported_spans(telemetry.engine)["later"])


def test_spans_of_others_are_stored_as_they_are(telemetry: Telemetry) -> None:
    with (
        bind(run_id=RUN),
        telemetry.provider.get_tracer("dbos-tracer").start_as_current_span("step"),
    ):
        pass
    assert attributes_of(exported_spans(telemetry.engine)["step"]) == {}


def test_the_saved_trace_joins_the_decision_to_the_case(
    telemetry: Telemetry, app: sa.Engine
) -> None:
    add_case(app)
    where = {"run_id": RUN, "case_id": CASE}
    with bind(**where):
        with tracing.span("investigate"), store.write_session(app) as session:
            first = save_traceparent(session, **where)
            assert first == tracing.current_traceparent()
        # The workflow starts over after a kill, in a new root span.
        with tracing.span("again"), store.write_session(app) as session:
            assert save_traceparent(session, **where) == first
        with store.write_session(app) as session:
            assert save_traceparent(session, **where) == first
        with tracing.span("post", parent=first):
            pass
    spans = {span.name: span for span in read_spans(telemetry.engine, **where)}
    assert spans["post"].trace_id == spans["investigate"].trace_id
    assert spans["post"].parent_span_id == spans["investigate"].span_id
    assert spans["again"].trace_id != spans["investigate"].trace_id


def test_saving_a_trace_leaves_the_transaction_to_the_caller(
    telemetry: Telemetry, app: sa.Engine
) -> None:
    add_case(app)
    with (
        pytest.raises(RuntimeError, match="undo"),
        tracing.span("investigate"),
        store.write_session(app) as session,
    ):
        assert save_traceparent(session, run_id=RUN, case_id=CASE) is not None
        raise RuntimeError("undo")
    with store.write_session(app) as session:
        assert save_traceparent(session, run_id=RUN, case_id=CASE) is None
        with pytest.raises(store.NotFound):
            save_traceparent(session, run_id=RUN, case_id="case-unknown")
    assert telemetry.failed_writes == 0
