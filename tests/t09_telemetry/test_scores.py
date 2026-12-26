"""Scores are kept with their first time, and can be sent again safely."""

from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from t09_support import START, Clock, FakeLangfuse, score_counts

from recon.outbox import Sender
from recon.telemetry import Telemetry, read_status, score_id

TRACE = "c" * 32


def test_the_id_is_made_from_trace_name_and_repeat() -> None:
    assert score_id(TRACE, "outcome", 2) == f"{TRACE}-outcome-2"


def test_scores_are_sent_in_the_documented_shape(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, clock: Clock
) -> None:
    given: list[tuple[Any, bool | str]] = [
        ("check_passed", True),
        ("escalated", False),
        ("person_agreed", True),
        ("outcome", "abstained"),
    ]
    for name, value in given:
        assert telemetry.record_score(trace_id=TRACE, name=name, value=value) == score_id(
            TRACE, name, 0
        )
    telemetry.record_score(trace_id=TRACE, name="outcome", value="wrong", repeat=1)
    clock.now += 3 * 86_400
    assert sender.send_due() == 5
    sent = {one["id"]: one for batch in langfuse.score_batches for one in batch}
    assert len(sent) == 5
    for one in sent.values():
        time = datetime.fromisoformat(one.pop("timestamp"))
        assert time.tzinfo is not None
        assert time == datetime.fromtimestamp(START, UTC)
        assert type(one["value"]) is not bool, "a boolean score is the number 1 or 0"
    assert sent == {
        score_id(TRACE, name, repeat): {
            "id": score_id(TRACE, name, repeat),
            "traceId": TRACE,
            "name": name,
            "value": value,
            "dataType": kind,
        }
        for name, repeat, value, kind in (
            ("check_passed", 0, 1, "BOOLEAN"),
            ("escalated", 0, 0, "BOOLEAN"),
            ("person_agreed", 0, 1, "BOOLEAN"),
            ("outcome", 0, "abstained", "CATEGORICAL"),
            ("outcome", 1, "wrong", "CATEGORICAL"),
        )
    }


def test_a_score_sent_again_is_the_same_in_every_field(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, clock: Clock
) -> None:
    langfuse.answers = [httpx2.ReadTimeout("slow")]
    telemetry.record_score(trace_id=TRACE, name="escalated", value=True)
    sender.send_due()
    clock.now += 2 * 86_400
    assert sender.send_due() == 1
    first, second = langfuse.score_batches
    assert first == second


def test_recording_a_score_again_changes_nothing(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, clock: Clock
) -> None:
    telemetry.record_score(trace_id=TRACE, name="escalated", value=True)
    sender.send_due()
    clock.now += 60
    telemetry.record_score(trace_id=TRACE, name="escalated", value=True)
    assert score_counts(telemetry.engine) == {"sent": 1}
    assert sender.send_due() == 0
    assert len(langfuse.score_batches) == 1


def test_a_new_value_keeps_the_time_and_replaces_the_old_one(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender, clock: Clock
) -> None:
    telemetry.record_score(trace_id=TRACE, name="person_agreed", value=True)
    sender.send_due()
    clock.now += 2 * 86_400
    telemetry.record_score(trace_id=TRACE, name="person_agreed", value=False)
    assert sender.send_due() == 1
    (first,), (second,) = langfuse.score_batches
    assert second == first | {"value": 0}


def test_a_new_value_during_a_request_is_sent_afterwards(
    telemetry: Telemetry, langfuse: FakeLangfuse, sender: Sender
) -> None:
    def change(_request: httpx2.Request) -> httpx2.Response:
        telemetry.record_score(trace_id=TRACE, name="person_agreed", value=False)
        return httpx2.Response(202, json={"message": "Accepted"})

    langfuse.answers = [change]
    telemetry.record_score(trace_id=TRACE, name="person_agreed", value=True)
    sender.send_due()
    sender.send_due()
    assert [batch[0]["value"] for batch in langfuse.score_batches] == [1, 0]
    assert score_counts(telemetry.engine) == {"sent": 1}


@pytest.mark.parametrize(
    ("rejected", "state"), [(0, "sent"), (1, "uncertain"), (2, "failed")], ids=str
)
def test_a_207_is_not_sent_again(
    telemetry: Telemetry,
    langfuse: FakeLangfuse,
    sender: Sender,
    clock: Clock,
    rejected: int,
    state: str,
) -> None:
    errors = [{"message": "invalid"}] * rejected
    body = {"accepted": 2 - rejected, "rejected": rejected, "errors": errors}
    langfuse.answers = [httpx2.Response(207, json=body)]
    for repeat in range(2):
        telemetry.record_score(trace_id=TRACE, name="outcome", value="correct", repeat=repeat)
    sender.send_due()
    assert score_counts(telemetry.engine) == {state: 2}
    clock.now += 100_000
    assert sender.send_due() == 0
    assert len(langfuse.requests) == 1


@pytest.mark.parametrize(
    ("name", "value"),
    [("escalated", "yes"), ("outcome", True), ("outcome", "good"), ("helpful", True)],
)
def test_other_names_and_values_are_refused(telemetry: Telemetry, name: Any, value: Any) -> None:  # noqa: ANN401
    with pytest.raises(ValueError, match=name):
        telemetry.record_score(trace_id=TRACE, name=name, value=value)
    assert score_counts(telemetry.engine) == {}


def test_a_score_that_cannot_be_stored_does_not_stop_the_work(telemetry: Telemetry) -> None:
    with telemetry.engine.begin() as connection:
        tables = connection.execute(
            sa.text(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite%'"
            )
        ).scalars()
        for table in tables.all():
            connection.execute(
                sa.text(
                    f"CREATE TRIGGER broken_{table} BEFORE INSERT ON {table} "
                    "BEGIN SELECT RAISE(ABORT, 'no'); END"
                )
            )
    found = telemetry.record_score(trace_id=TRACE, name="escalated", value=True)
    assert found == score_id(TRACE, "escalated", 0)
    assert telemetry.failed_writes == 1
    assert score_counts(telemetry.engine) == {}
    assert read_status(telemetry.engine).spans == 0
