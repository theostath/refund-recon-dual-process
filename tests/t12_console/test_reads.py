"""What the console shows, read from databases that the tests have written."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from t12_cases import MARKUP, SHORT_CENTS, candidate_id, make_case
from t12_support import CHEAP, World

from recon import cli, identity, store
from recon.domain import CheckResult, NoteMeaning, Proposal, RecordExists
from recon.facts import compute_facts
from recon.telemetry import open_store
from recon.worker import running_worker

JEV = {"purpose": "system1", "provider": "typesafe", "model": "jev-1.16.0"}
HAIKU = "anthropic/claude-haiku-5.5"


def done(cost_nusd: int, **values: object) -> dict[str, object]:
    """The columns of a completed attempt."""
    return {
        "status": "completed",
        "cost_nusd": cost_nusd,
        "input_tokens": 1_200,
        "output_tokens": 34,
        "finished_at": 1_798_000_009_000,
        **values,
    }


def money(found: dict[str, Any]) -> tuple[int, int]:
    """A cost as the API gives it."""
    return found["cost_nusd"], found["unknown_costs"]


# Costs (AC-6)


def test_costs_add_up_and_an_unknown_one_is_never_zero(world: World) -> None:
    first, second = world.in_review("one", "two"), world.in_review("three")
    lost = world.add_attempt(first, "one", reserve_nusd=7_000_000)
    world.add_attempt(first, "one", attempt_number=2, **done(61_100))
    world.add_attempt(first, "one", **JEV, **done(42_000))
    world.add_attempt(first, "two", status="failed", cost_nusd=0, error="refused")
    world.add_attempt(second, "three", reserve_nusd=500)
    world.add_attempt(second, "three", mode="replay", **done(900_000))
    world.add_attempt(second, "three", mode="replay", reserve_nusd=800)
    person = world.sign_in("viewer")

    rows = person.rows(first) | person.rows(second)
    assert {name: money(row) for name, row in rows.items()} == {
        "one": (103_100, 1),
        "two": (0, 0),
        "three": (900_000, 2),
    }
    assert {name: row["attempts"] for name, row in rows.items()} == {"one": 3, "two": 1, "three": 3}
    runs = {run["run_id"]: run for run in person.read("/api/runs")["runs"]}
    assert money(runs[first]) == (103_100, 1)
    assert money(runs[second]) == (900_000, 2)

    summary = person.read("/api/summary")
    assert summary["budget"] == {
        "limit_nusd": 5_000_000_000,
        "cost_nusd": 103_100,  # nobody pays for a replay
        "unknown_costs": 2,
        "reserved_nusd": 7_000_500,
    }
    models = [
        (row["model"], row["mode"], row["attempts"], *money(row)) for row in summary["models"]
    ]
    assert models == [
        (HAIKU, "live", 4, 61_100, 2),
        (HAIKU, "replay", 2, 900_000, 1),
        ("jev-1.16.0", "live", 1, 42_000, 0),
    ]
    saved = [row["cost_nusd"] for row in world.rows(store.attempts)]
    assert sum(row["cost_nusd"] for row in summary["models"]) == sum(filter(None, saved))
    assert sum(row["unknown_costs"] for row in summary["models"]) == saved.count(None)

    attempts = person.case(first, "one")["attempts"]
    assert [attempt["cost_nusd"] for attempt in attempts] == [None, 61_100, 42_000]
    assert attempts[0] == {
        "id": lost,
        "purpose": "system2",
        "turn": 0,
        "revision": 0,
        "output_try": 0,
        "attempt_number": 1,
        "process_id": 1234,
        "mode": "live",
        "status": "started",
        "provider": "openrouter",
        "model": HAIKU,
        "served_model": None,
        "served_provider": None,
        "input_tokens": None,
        "output_tokens": None,
        "reserve_nusd": 7_000_000,
        "cost_nusd": None,
        "error": None,
        "started_at": 1_798_000_000_000,
        "finished_at": None,
    }
    assert (attempts[1]["input_tokens"], attempts[1]["output_tokens"]) == (1_200, 34)


# Lists


def test_which_cases_are_listed(world: World) -> None:
    viewer = world.sign_in("viewer")
    assert viewer.read("/api/cases") == {"run": None, "cases": []}
    assert viewer.read("/api/runs") == {"runs": [], "total": 0}
    older, newer = world.in_review("two", "one"), world.in_review("high")
    operator = world.sign_in("operator")
    operator.do(f"/api/runs/{older}/cases/case-two/cancel")
    # A run without cases, because the only one is open, must not hide the results.
    empty = operator.do("/api/runs", {"case_ids": ["case-one"]})["run_id"]
    for number, run_id in enumerate((older, newer, empty)):
        world.write(
            sa.update(store.runs).where(store.runs.c.id == run_id).values(created_at=1_000 + number)
        )

    def listed(query: str) -> tuple[str | None, list[tuple[str, str]]]:
        found = viewer.read(f"/api/cases{query}")
        run = found["run"] and found["run"]["run_id"]
        return run, [(row["run_id"], row["case_id"]) for row in found["cases"]]

    assert listed("") == (newer, [(newer, "case-high")])
    assert listed(f"?run={older}") == (older, [(older, "case-one"), (older, "case-two")])
    assert listed(f"?run={empty}") == (empty, [])
    assert listed("?waiting=true") == (None, [(newer, "case-high"), (older, "case-one")])
    assert viewer.read("/api/summary")["waiting"] == 2
    assert viewer.get("/api/cases?run=nothing").outcome == (404, "not_found")
    assert viewer.get(f"/api/cases?run={older}&waiting=true").outcome == (422, "invalid")
    assert viewer.get("/api/cases?waiting=perhaps").outcome == (422, "invalid")
    assert viewer.get(f"/api/runs/{older}/cases/case-high").outcome == (404, "not_found")

    runs = viewer.read("/api/runs")
    assert runs["total"] == 3
    assert [(run["run_id"], run["cases"], run["states"]) for run in runs["runs"]] == [
        (empty, 0, {}),
        (newer, 1, {"in_review": 1}),
        (older, 2, {"cancelled": 1, "in_review": 1}),
    ]
    assert viewer.read(f"/api/cases?run={older}")["run"] == runs["runs"][2]


def test_a_row_says_what_the_first_screen_needs(world: World) -> None:
    run_id = world.in_review("one", reasons=("low_confidence",))
    found = world.sign_in("viewer").rows(run_id)["one"]
    item = world.rows(store.review_items)[0]
    case = world.rows(store.cases)[0]
    chosen = next(
        candidate
        for candidate in compute_facts(make_case("one")).candidates
        if candidate.id == candidate_id("one", "refund_too_low")
    )
    assert found == {
        "run_id": run_id,
        "case_id": "case-one",
        "book_id": 1,
        "model": HAIKU,
        "effort": "low",
        "mode": "live",
        "state": "in_review",
        "created_at": case["created_at"],
        "updated_at": case["updated_at"],
        "reasons": ["low_confidence"],
        "cause": "approval",
        "review_item_id": item["id"],
        "waiting_since": item["created_at"],
        "amount_at_stake_cents": SHORT_CENTS,
        "proposed": chosen.model_dump(mode="json"),
        "final": None,
        "posted_cents": None,
        "closed_without_person": False,
        "check": None,
        "error": None,
        "attempts": 0,
        "cost_nusd": 0,
        "unknown_costs": 0,
    }


@contextmanager
def statements() -> Iterator[list[str]]:
    """The SQL that this process runs in the meantime."""
    seen: list[str] = []

    def note(*arguments: Any) -> None:  # noqa: ANN401 - SQLAlchemy's event
        seen.append(arguments[2])

    sa.event.listen(sa.Engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        sa.event.remove(sa.Engine, "before_cursor_execute", note)


def test_a_list_needs_the_same_queries_for_one_case_and_for_many(world: World) -> None:
    viewer = world.sign_in("viewer")
    run_id = world.in_review("one")
    world.add_attempt(run_id, "one")
    paths = ["/api/cases", "/api/cases?waiting=true", "/api/runs", "/api/summary"]

    def count() -> dict[str, int]:
        found = {}
        for path in paths:
            with statements() as seen:
                viewer.read(path)
            found[path] = len(seen)
        return found

    before = count()
    names = [f"more-{number}" for number in range(30)]
    many = world.in_review(*names)
    world.add_attempt(many, names[0])
    for number in range(5):
        world.in_review(f"single-{number}")
    assert len(viewer.read("/api/cases?waiting=true")["cases"]) == 36
    assert count() == before
    assert min(before.values()) > 0


def test_only_the_newest_hundred_runs(world: World) -> None:
    world.in_review("one")
    row = world.rows(store.runs)[0]
    copies = [row | {"id": f"run-{number}", "created_at": number} for number in range(104)]
    world.write(sa.insert(store.runs).values(copies))
    found = world.sign_in("viewer").read("/api/runs")
    assert found["total"] == 105
    assert len(found["runs"]) == 100
    times = [one["created_at"] for one in found["runs"]]
    assert times == sorted(times, reverse=True)
    assert times[-1] == 5


# One case


def test_text_from_outside_arrives_unchanged_as_json(world: World) -> None:
    """AC-13: the page gets it as a string, and `test_page.py` sees that it stays one."""
    run_id = world.in_review("markup", "five")
    viewer = world.sign_in("viewer")
    found = viewer.case(run_id, "markup")
    case = make_case("markup")
    assert found["refund_case"] == json.loads(case.model_dump_json())
    assert found["refund_case"]["notes"][0]["text"] == MARKUP
    assert found["facts"] == json.loads(compute_facts(case).model_dump_json())
    assert found["thresholds"] == world.settings.thresholds.model_dump()
    # A case that this console does not have, as an evaluation's.
    other = viewer.case(run_id, "five")
    assert other["refund_case"] is None
    assert other["facts"]["case_id"] == "case-five"


def saved_check(world: World, run_id: str, name: str, status: str) -> Proposal:
    """Save a proposal with three claims, of which code tests the first, and its check."""
    note = f"note-{name}"
    proposal = Proposal(
        candidate_id=candidate_id(name, "refund_too_low"),
        claims=(
            RecordExists(record_id=f"payment-{name}"),
            NoteMeaning(note_id=note, statement="It was cancelled."),
            NoteMeaning(note_id=note, statement="By the airline."),
        ),
        explanation=MARKUP,
    )
    check = CheckResult(status=status, failed_claims=proposal.claims[2:], supports_candidate=False)
    world.write(
        sa.update(store.cases)
        .where(store.cases.c.run_id == run_id, store.cases.c.case_id == f"case-{name}")
        .values(
            proposal=proposal.model_dump(mode="json"), check_result=check.model_dump(mode="json")
        )
    )
    return proposal


def answers(support: float, *claims: float) -> dict[str, object]:
    """The saved response of a check in which Jev was asked about the last claims."""
    given = {"supports_candidate": support}
    given |= {f"claim_{number}": value for number, value in enumerate(claims, start=1)}
    return {
        "response": {"answers": {name: {"type": "noul", "noul": n} for name, n in given.items()}}
    }


def test_the_check_shows_the_scores_of_the_newest_revision_only(world: World) -> None:
    run_id = world.in_review("one")
    proposal = saved_check(world, run_id, "one", "failed")
    viewer = world.sign_in("viewer")
    jev = JEV | {"purpose": "check"}

    def scores() -> tuple[float | None, list[float | None]]:
        check = viewer.case(run_id, "one")["check"]
        assert check["status"] == "failed"
        assert check["supports_candidate"] is False
        assert check["failed_claims"] == [proposal.claims[2].model_dump(mode="json")]
        return check["support_score"], check["claim_scores"]

    assert scores() == (None, [])
    world.add_attempt(run_id, "one", **done(1))
    world.add_attempt(run_id, "one", **jev, **done(1, **answers(0.13, 0.99, 0.31)))
    assert scores() == (0.13, [None, 0.99, 0.31])
    # The revision was not checked, or its check got no answer: the old score is not its own.
    world.add_attempt(run_id, "one", revision=1, **done(1))
    assert scores() == (None, [])
    world.add_attempt(run_id, "one", revision=1, **jev)
    assert scores() == (None, [])
    world.add_attempt(run_id, "one", revision=1, **jev, **done(1, **answers(0.45, 0.98, 0.2)))
    assert scores() == (0.45, [None, 0.98, 0.2])
    assert viewer.case(run_id, "one")["proposal"] == proposal.model_dump(mode="json")
    assert viewer.rows(run_id)["one"]["check"] == "failed"


def test_saved_errors_lose_their_paths(world: World) -> None:
    run_id = world.in_review("one", "two", proposed=None, cause="workflow_error")
    path = world.folder / "data" / "application.sqlite"
    text = f"OSError: could not read {path}"
    world.write(
        sa.update(store.cases).where(store.cases.c.case_id == "case-one").values(error=text)
    )
    world.add_attempt(run_id, "one", status="failed", error=text)
    viewer = world.sign_in("viewer")
    found = viewer.case(run_id, "one")  # `check_answer` looks for the path
    assert found["case"]["error"].startswith("OSError: could not read")
    assert found["attempts"][0]["error"].startswith("OSError: could not read")
    assert viewer.rows(run_id)["one"]["error"] == found["case"]["error"]
    assert viewer.rows(run_id)["two"]["error"] is None


def test_without_a_worker_the_timeline_has_the_attempts(world: World) -> None:
    run_id = world.in_review("one")
    attempt = world.add_attempt(run_id, "one")
    found = world.sign_in("viewer").case(run_id, "one")
    assert found["steps_known"] is False
    assert found["timeline"] == [
        {
            "source": "attempt",
            "name": "system2",
            "workflow_id": f"case:{run_id}:case-one",
            "started_at": 1_798_000_000_000,
            "finished_at": None,
            "status": "started",
            "process_id": 1234,
            "attempt_id": attempt,
        }
    ]
    assert not world.settings.dbos_db_path.exists()


# Totals


def test_the_book_and_the_telemetry(world: World) -> None:
    run_id = world.in_review("one", "two")
    for name, book in (("one", 1), ("two", 1), ("one", 7)):
        chosen = candidate_id(name, "refund_too_low")
        world.write(
            sa.insert(store.ledger).values(
                book_id=book,
                case_id=f"case-{name}",
                run_id=run_id if book == 1 else "another-run",
                review_item_id="item",
                candidate_id=chosen,
                proposed_candidate_id=None,
                correction_type="refund_too_low",
                amount_cents=SHORT_CENTS,
                decided_by=world.people["senior"],
                posted_at=5,
            )
        )
    operator = world.sign_in("operator")
    operator.do("/api/runs", {"case_ids": ["case-three", "case-four"]})  # leaves two spans
    engine = open_store(world.settings.telemetry_db_path)
    try:
        with store.write_session(engine) as session:
            for number, state in enumerate(("uncertain", "failed")):
                session.execute(
                    sa.text(
                        "UPDATE outbox SET state = :state WHERE rowid = "
                        "(SELECT rowid FROM outbox ORDER BY rowid LIMIT 1 OFFSET :number)"
                    ),
                    {"state": state, "number": number},
                )
    finally:
        engine.dispose()

    summary = operator.read("/api/summary")
    assert summary["book"] == {
        "id": 1,
        "opened_at": world.rows(store.books)[0]["opened_at"],
        "opened_by": {"id": "system:init", "name": None},
        "entries": 2,
        "posted_cents": 2 * SHORT_CENTS,
        "limit_cents": 1_000_000,
    }
    telemetry = summary["telemetry"]
    none = dict.fromkeys(("pending", "sending", "sent", "uncertain", "failed"), 0)
    assert telemetry["span_states"] == none | {"uncertain": 1, "failed": 1}
    assert telemetry["score_states"] == none
    assert (telemetry["spans"], telemetry["failed_writes"], telemetry["last_error"]) == (2, 0, None)
    assert telemetry["delivery"] in ("test", "ci")
    runs = {run["run_id"]: run["posted_cents"] for run in operator.read("/api/runs")["runs"]}
    assert runs[run_id] == 2 * SHORT_CENTS
    assert sorted(runs.values()) == [0, 2 * SHORT_CENTS]
    ledger = operator.case(run_id, "one")["ledger"]
    assert (ledger["book_id"], ledger["amount_cents"]) == (1, SHORT_CENTS)
    assert ledger["decided_by"] == {"id": world.people["senior"], "name": "senior"}
    assert operator.rows(run_id)["one"]["posted_cents"] == SHORT_CENTS


def test_the_audit_log_in_pages(world: World) -> None:
    world.in_review("one", "two")
    admin = world.sign_in("admin")
    everything = admin.read("/api/audit?limit=200")["entries"]
    saved = world.rows(store.audit)[::-1]
    assert [entry["id"] for entry in everything] == [row["id"] for row in saved]
    assert everything[0] == {
        "id": saved[0]["id"],
        "at": saved[0]["at"],
        "actor": {"id": world.people["admin"], "name": "admin"},
        "action": "session.sign_in",
        "target": world.people["admin"],
        "detail": None,
    }
    names = {entry["actor"]["id"]: entry["actor"]["name"] for entry in everything}
    assert (names["cli:local"], names["system:worker"]) == (None, None)
    page = admin.read("/api/audit?limit=3")["entries"]
    assert page == everything[:3]
    after = admin.read(f"/api/audit?limit=3&before={page[-1]['id']}")["entries"]
    assert after == everything[3:6]
    assert admin.read("/api/audit?before=1")["entries"] == []
    for query in ("limit=0", "limit=201", "limit=-1", "limit=x", "before=x"):
        assert admin.get(f"/api/audit?{query}").outcome == (422, "invalid"), query


# A folder that somebody else has filled


def test_looking_at_finished_results_starts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """As with a finished demo: its folder has no account that anyone knows the password of."""
    before = World(tmp_path, ("one",), model_mode="replay")
    run_id = before.in_review("one")
    before.add_attempt(run_id, "one", mode="replay", **done(61_100))
    before.client.__exit__(None, None, None)

    monkeypatch.setenv("RECON_DATA_DIR", str(before.settings.data_dir))
    monkeypatch.setattr(identity, "DEFAULT_SCRYPT", CHEAP)
    assert cli.main(["users", "create", "looker", "--role", "viewer"]) == 0
    name, role, password = capsys.readouterr().out.split()
    assert (name, role) == ("looker", "viewer")
    before.reopen()
    try:
        looker = before.sign_in("looker", password)
        assert looker.read("/api/me")["can"] == ["ask", "view"]
        found = looker.read("/api/cases")
        assert [row["mode"] for row in found["cases"]] == ["replay"]
        assert found["run"]["mode"] == "replay"
        summary = looker.read("/api/summary")
        assert (summary["mode"], summary["telemetry"]["delivery"]) == ("replay", "replay")
        assert money(summary["budget"]) == (0, 0)
        assert looker.case(run_id, "one")["steps_known"] is False
        assert looker.post("/api/worker/restart").code == "role"
        assert before.stub.asked == []
        assert running_worker(before.settings) is None
        assert not before.settings.dbos_db_path.exists()
    finally:
        before.close()
