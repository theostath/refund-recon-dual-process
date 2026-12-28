"""Protections that need trouble to show: an old console, a full table, spans and proposals of old
work, and the names of another run."""

from collections.abc import Callable, Iterator

import pytest
import sqlalchemy as sa
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from p2_cases import leaks
from p2_support import World, leaks_in, wait_until

from recon import store
from recon.evaluation_base import baseline_workflow_id
from recon.telemetry import open_store, outbox_table, span_table
from recon.workflows import WorkQueue, stop_old_work

OLD_HASH, NEW_HASH = "a" * 64, "b" * 64
PROPOSAL = {"candidate_id": "c-1", "claims": [], "explanation": "Jonas Halvorsen called."}


@pytest.fixture(scope="module")
def running(worlds: Callable[..., World]) -> World:
    """A worker that is already running, and whose table of names refuses one case."""
    made = worlds("before", "late", "refused")
    with made.engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TRIGGER refuse BEFORE INSERT ON reductions WHEN NEW.case_id = 'case-refused' "
            "BEGIN SELECT RAISE(ABORT, 'no'); END"
        )
    run_id = made.start("before")
    made.start_worker("scripted")
    made.wait(run_id, "before")
    return made


def assert_given_to_a_person(world: World, run_id: str, name: str) -> str:
    """No model saw the case, and nothing of it is anywhere; gives the error of the case."""
    row = world.wait(run_id, name)
    (item,) = world.rows(store.review_items, run_id=run_id)
    assert (row["state"], item["cause"]) == ("in_review", "workflow_error")
    assert world.requests(name) == []
    wait_until(lambda: "pending" not in world.outbox(run_id), "the spans")
    assert world.leaks() == {}
    return str(row["error"])


@pytest.mark.integration
def test_a_run_of_an_old_console_beside_a_new_worker_shows_no_model_a_name(running: World) -> None:
    """The worker has looked for old work already, so the case itself must be refused."""
    old = running.settings.snapshot().model_copy(update={"reduce_personal_data": False})

    error = assert_given_to_a_person(running, running.save_start("late", old), "late")

    assert "without the reduction" in error


@pytest.mark.integration
def test_an_error_of_the_table_of_names_does_not_quote_them(running: World) -> None:
    """SQLAlchemy's errors have the row in them, and DBOS saves errors."""
    error = assert_given_to_a_person(running, running.start("refused"), "refused")

    assert "could not be saved" in error


# The search for names itself


def sent_span(name: str, text: str = "nothing") -> bytes:
    """A span as Langfuse gets it, whose random IDs hold the letters j, o and n."""
    request = ExportTraceServiceRequest()
    span = request.resource_spans.add().scope_spans.add().spans.add(name=name)
    span.trace_id = bytes.fromhex("5ab463098705 18fc4530dc5d3309c731")
    span.span_id = bytes.fromhex("27a84a01fbfbb2dc")
    span.parent_span_id = bytes.fromhex("d30f6f893f4eeeab")
    span.attributes.add(key="note").value.string_value = text
    return request.SerializeToString()


def test_random_ids_before_the_name_of_a_span_are_no_name() -> None:
    """These IDs and "ask" read as "jonas". By chance, that made CI red once."""
    assert leaks_in(sent_span("ask")) == []


@pytest.mark.parametrize(
    ("name", "text"), [("ask", "Jonas called"), ("Jonas", "nothing"), ("ask", "Sm9uYXMgY2FsbGVk")]
)
def test_a_name_in_a_span_is_still_found(name: str, text: str) -> None:
    assert leaks_in(sent_span(name, text)) == ["jonas"]


# What a start does with old work, without a worker


@pytest.fixture
def telemetry(world: World) -> Iterator[sa.Engine]:
    """The telemetry database of a data folder."""
    engine = open_store(world.settings.telemetry_db_path)
    yield engine
    engine.dispose()


def stop_old(world: World, telemetry: sa.Engine) -> None:
    """What a worker does first."""
    work = WorkQueue(world.settings, world.engine)
    try:
        stop_old_work(world.engine, telemetry, work)
    finally:
        work.close()


@pytest.mark.parametrize("state", ["pending", "sending"])
def test_calls_of_an_old_baseline_are_never_sent(
    world: World, telemetry: sa.Engine, state: str
) -> None:
    """They have no run. Only the audit log tells whether their evaluation reduced its texts."""
    spans = {
        "old": (baseline_workflow_id(OLD_HASH, "case-one"), "attempt-1"),
        "new": (baseline_workflow_id(NEW_HASH, "case-one"), "attempt-2"),
        "unknown": (baseline_workflow_id("c" * 64, "case-one"), "attempt-3"),
        "dbos": ("case:run-1:case-one", None),
    }
    with store.write_session(world.engine) as session:
        for target, detail in ((OLD_HASH, {}), (NEW_HASH, {"reduce_personal_data": True})):
            store.write_audit(
                session,
                actor="cli:local",
                action=store.EVALUATION_START,
                target=target,
                detail=detail,
            )
    with telemetry.begin() as connection:
        for number, (workflow_id, attempt_id) in enumerate(spans.values(), 1):
            connection.execute(
                sa.insert(span_table).values(
                    id=number,
                    scope="s",
                    workflow_id=workflow_id,
                    attempt_id=attempt_id,
                    body=b"",
                )
            )
            connection.execute(sa.insert(outbox_table).values(span=number, state=state))

    stop_old(world, telemetry)

    with telemetry.connect() as connection:
        query = sa.select(outbox_table.c.state).order_by(outbox_table.c.span)
        found = dict(zip(spans, connection.scalars(query), strict=True))
    assert found == {"old": "failed", "new": state, "unknown": "failed", "dbos": state}


def test_an_old_case_loses_the_proposal_that_it_had(world: World, telemetry: sa.Engine) -> None:
    old = world.settings.snapshot().model_copy(update={"reduce_personal_data": False})
    run_id = world.save_start("one", old)
    with store.write_session(world.engine) as session:
        store.start_investigating(session, run_id=run_id, case_id="case-one", actor="system:worker")
        session.execute(
            sa.update(store.cases)
            .where(store.cases.c.run_id == run_id)
            .values(proposal=PROPOSAL, check_result={"status": "passed"})
        )

    stop_old(world, telemetry)

    row = world.case(run_id, "one")
    assert (row["state"], row["proposal"], row["check_result"]) == ("in_review", None, None)
    assert leaks(str(row["error"])) == []


def test_each_run_has_its_own_names(world: World) -> None:
    """The same case can have other placeholders in another run."""
    with store.write_session(world.engine) as session:
        for run_id, name in (("run-1", "Ann"), ("run-2", "Ben")):
            store.save_reduction(
                session,
                run_id=run_id,
                case_id="case-one",
                reduced_case={},
                names={"PERSON_1": name},
            )
        found = [
            store.load_names(session, run_id=run_id, case_id="case-one")
            for run_id in ("run-1", "run-2", "run-3")
        ]

    assert found == [{"PERSON_1": "Ann"}, {"PERSON_1": "Ben"}, {}]
