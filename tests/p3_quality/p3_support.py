"""Saved calls with their times, and the report about them, for the P3 tests."""

from collections.abc import Sequence
from itertools import count
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session
from t15_rows import SNAPSHOT, Rows

from recon import store
from recon.models import choose_system2

JEV = "jev-1.16.0"
HAIKU = "anthropic/claude-haiku-5.5"
MISTRAL = "mistralai/mistral-5-flash"
GPT = "openai/gpt-6.1-terra"
SONNET = "anthropic/claude-sonnet-5.6"
A, B, C, D = ("a" * 64, "b" * 64, "c" * 64, "d" * 64)  # manifest hashes

_numbers = count()


def call_times() -> sa.Table:
    """The new table, looked up late so that a missing one fails a test and not the import."""
    return store.metadata.tables["call_times"]


def saved_times(engine: sa.Engine) -> list[tuple[int, str]]:
    """Milliseconds and outcome of every timed call, in the order the calls were made."""
    table, attempts = call_times(), store.attempts
    query = (
        sa.select(table.c.elapsed_ms, table.c.outcome)
        .join(attempts, attempts.c.id == table.c.attempt_id)
        .order_by(sa.text("attempts.rowid"))
    )
    with store.read_session(engine) as session:
        found = [(row.elapsed_ms, row.outcome) for row in session.execute(query)]
        total = session.scalar(sa.select(sa.func.count()).select_from(table))
    assert len(found) == total, "a time belongs to no attempt"
    return found


def drop_call_times(session: Session) -> None:
    """Make the database one from before P3."""
    session.execute(sa.text("DROP TABLE IF EXISTS call_times"))


def save_time(session: Session, attempt_id: str, ms: int, outcome: str = "answered") -> None:
    """Save the time of a call."""
    session.execute(
        sa.insert(call_times()).values(attempt_id=attempt_id, elapsed_ms=ms, outcome=outcome)
    )


def add_call(
    session: Session,
    run_id: str | None,
    ms: int | None = None,  # `None`: no time was saved
    outcome: str = "answered",
    *,
    model: str = JEV,
    purpose: str = "system1",
    case_id: str = "case-x",
    **columns: Any,  # noqa: ANN401 - any other column of an attempt
) -> None:
    """Save one call that ended, and its time."""
    number = next(_numbers)
    values: dict[str, Any] = {
        "id": f"call-{number}",
        "workflow_id": f"case:{run_id}:{case_id}",
        "purpose": purpose,
        "turn": 0,
        "revision": 0,
        "output_try": 0,
        "request_hash": f"hash-{number}",
        "attempt_number": 1,
        "run_id": run_id,
        "case_id": case_id,
        "process_id": 1,
        "mode": "live",
        "status": "completed" if outcome == "answered" else "failed",
        "provider": "typesafe" if model == JEV else "openrouter",
        "model": model,
        "reserve_nusd": 1,
        "started_at": 1_000_000 + 1_000 * number,
        "finished_at": 1_000_500 + 1_000 * number,
    }
    session.execute(sa.insert(store.attempts).values(**(values | columns)))
    if ms is not None:
        save_time(session, str(values["id"]), ms, outcome)


def evaluation(
    session: Session,
    manifest_hash: str = A,
    *,
    split: str = "development",
    model: str = HAIKU,
    effort: str = "low",
    number: int = 0,  # a later run has a higher one
) -> Rows:
    """An evaluation without runs."""
    snapshot = choose_system2(SNAPSHOT, model, effort)
    rows = Rows(session, split=split, manifest_hash=manifest_hash, snapshot=snapshot)
    rows.number = number
    return rows


def time_case(
    session: Session, run_id: str, case_id: str, times: Sequence[int | tuple[int, str] | None]
) -> None:
    """Give the calls of a case-run their times, in the order they were made."""
    columns = store.attempts.c
    query = (
        sa.select(columns.id)
        .where(columns.run_id == run_id, columns.case_id == case_id)
        .order_by(sa.text("rowid"))
    )
    ids = session.scalars(query).all()
    assert len(ids) == len(times), ids
    for attempt_id, time in zip(ids, times, strict=True):
        if time is not None:
            save_time(session, attempt_id, *(time if isinstance(time, tuple) else (time,)))


# The report


def quality(session: Session) -> dict[str, Any]:
    """The report as JSON has it."""
    from recon.evaluation_quality import build_quality

    return build_quality(session)


def latency(session: Session) -> list[dict[str, Any]]:
    """The part about latency."""
    found: list[dict[str, Any]] = quality(session)["latency"]
    return found


def calls_of(entry: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    """The rows of an evaluation's calls, by model and purpose."""
    found = {(row["model"], row["purpose"]): row for row in entry["calls"]}
    assert len(found) == len(entry["calls"])
    return found


def cases_of(entry: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The rows of an evaluation's cases, by arm."""
    found = {row["arm"]: row for row in entry["cases"]}
    assert len(found) == len(entry["cases"])
    return found


def exactly(ms: int) -> dict[str, Any]:
    """A time that was measured to its end."""
    return {"ms": ms, "or_more": False}


def or_more(ms: int = 60_000) -> dict[str, Any]:
    """A call that was given up at the limit."""
    return {"ms": ms, "or_more": True}


def part(row: dict[str, Any], *names: str) -> tuple[Any, ...]:
    """Some values of a row."""
    return tuple(row[name] for name in names)


def sections(text: str) -> list[str]:
    """The text under each `## ` heading, with it."""
    return text.split("\n## ")[1:]


def table(text: str, first: str) -> dict[str, dict[str, str]]:
    """The rows of the Markdown table whose first column has this name, by that column."""
    lines = text.splitlines()
    start = next(n for n, line in enumerate(lines) if line.startswith(f"| {first} |"))
    rows = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        rows.append([cell.strip() for cell in line.strip("|").split("|")])
    names = rows[0]
    assert len(set(names)) == len(names)
    return {row[0]: dict(zip(names, row, strict=True)) for row in rows[2:]}
