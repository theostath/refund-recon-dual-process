"""One real run through the console, with a worker that is killed in the middle and restarted.

The run is played once; each test looks at what the console showed. The page's first screen and its
case view are made of nothing else.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from t12_cases import EXPLANATION, SHORT_CENTS, candidate_id, candidate_ids, script
from t12_fake import JEV_COST, RELEASE, SYSTEM2_COST
from t12_support import Bystander, World, wait_until

from recon import store
from recon.worker import running_worker

pytestmark = pytest.mark.integration

CASES = ("clear", "failing", "held", "high", "markup", "one", "spot")
MOVING = ("queued", "investigating", "decision_queued")
Rows = dict[str, dict[str, Any]]


@dataclass(frozen=True)
class Look:
    """What the console showed at one moment."""

    rows: Rows
    held: dict[str, Any]
    summary: dict[str, Any]


@dataclass(frozen=True)
class Story:
    """The whole run."""

    world: World
    run_id: str
    first_pid: int
    second_pid: int
    answers: dict[str, Any]
    asking: Look  # System 2 was asked about `held`, everything else is at rest
    down: Look  # the worker was killed, and people decided meanwhile
    end: Look
    cases: Rows  # the detailed view of every case at the end
    bystander_lived: bool
    steps_error: bool


@pytest.fixture(scope="module")
def story(worlds: Callable[..., World]) -> Story:
    """Play the run."""
    world = worlds(*CASES, real_workers=True)
    operator, approver = world.sign_in("operator"), world.sign_in("approver")
    senior, viewer = world.sign_in("senior"), world.sign_in("viewer")
    answers: dict[str, Any] = {"first start": operator.do("/api/worker/restart")}
    run_id = operator.do("/api/runs")["run_id"]

    def look() -> Look:
        return Look(viewer.rows(run_id), viewer.case(run_id, "held"), viewer.read("/api/summary"))

    def at_rest(but: str | None = None) -> bool:
        rows = viewer.rows(run_id)
        return {name for name, row in rows.items() if row["state"] in MOVING} == {but} - {None}

    def asked() -> bool:
        purposes = [attempt["purpose"] for attempt in viewer.case(run_id, "held")["attempts"]]
        return purposes == ["system1", "system2"]

    wait_until(lambda: at_rest("held") and asked(), "all cases but the one that is held up")
    asking = look()
    with Bystander() as bystander:
        answers["kill"] = operator.do("/api/worker/kill")
        answers["second kill"] = operator.post("/api/worker/kill").outcome
        assert running_worker(world.settings) is None
        other = candidate_ids("high", "refund_too_low")[1]
        assert senior.decide(run_id, "high", "replace", other).status == 200
        assert approver.decide(run_id, "one", "approve").status == 200
        assert approver.decide(run_id, "markup", "reject").status == 200
        down = look()

        (world.folder / RELEASE).touch()
        answers["restart"] = operator.do("/api/worker/restart")
        wait_until(at_rest, "the end of the investigation")
        assert approver.decide(run_id, "held", "approve").status == 200
        assert approver.decide(run_id, "failing", "approve").status == 200
        wait_until(at_rest, "the last postings")
        lived = bystander.lives()
    # A step is noted by DBOS right after its transaction, so the last ones can take a moment.
    wait_until(
        lambda: viewer.case(run_id, "held")["timeline"][-1]["name"] == "score_person_agreed",
        "the last step",
    )
    cases = {name: viewer.case(run_id, name) for name in CASES}
    return Story(
        world=world,
        run_id=run_id,
        first_pid=answers["first start"]["process_id"],
        second_pid=answers["restart"]["process_id"],
        answers=answers,
        asking=asking,
        down=down,
        end=look(),
        cases=cases,
        bystander_lived=lived,
        steps_error=any(not case["steps_known"] for case in cases.values()),
    )


def test_what_happened_to_each_case(story: Story) -> None:
    found = {name: (row["state"], row["posted_cents"]) for name, row in story.end.rows.items()}
    high = candidate_ids("high", "refund_too_low")
    amounts = {c["id"]: c["amount_cents"] for c in story.cases["high"]["facts"]["candidates"]}
    assert found == {
        "clear": ("closed_match", None),
        "failing": ("posted", SHORT_CENTS),
        "held": ("posted", SHORT_CENTS),
        "high": ("posted", amounts[high[1]]),
        "markup": ("closed_rejected", None),
        "one": ("posted", SHORT_CENTS),
        "spot": ("closed_no_correction", None),
    }
    alone = {name for name, row in story.end.rows.items() if row["closed_without_person"]}
    assert alone == {"clear", "spot"}
    waiting = {n: row["cause"] for n, row in story.asking.rows.items() if row["review_item_id"]}
    assert waiting == {
        "failing": "check_failed",
        "high": "approval",
        "markup": "approval",
        "one": "approval",
    }
    assert story.asking.summary["waiting"] == 4
    assert story.end.summary["waiting"] == 0


def test_the_kill_is_the_workers_and_nobody_elses(story: Story) -> None:
    assert story.answers["first start"]["started"] is True
    assert story.answers["kill"] == {"process_id": story.first_pid}
    assert story.answers["second kill"] == (409, "no_worker")
    assert story.answers["restart"]["started"] is True
    assert story.bystander_lived
    workers = [look.summary["worker"] for look in (story.asking, story.down, story.end)]
    assert workers == [
        {"process_id": story.first_pid},
        {"process_id": None},
        {"process_id": story.second_pid},
    ]
    assert story.first_pid != story.second_pid
    assert story.world.processes()["started"] == [story.first_pid, story.second_pid]
    operator = story.world.people["operator"]
    kills = story.world.rows(store.audit, action="worker.kill")
    assert [(row["actor"], row["target"]) for row in kills] == [
        (operator, f"worker:{story.first_pid}")
    ]


def test_a_call_lost_in_the_kill_has_an_unknown_cost(story: Story) -> None:
    """AC-6, and AC-20's other half: the second worker does the work once."""
    assert story.down.held["case"]["state"] == "investigating"
    for look in (story.down, story.end):
        attempts = look.held["attempts"]
        lost = attempts[1]
        assert (lost["purpose"], lost["status"], lost["cost_nusd"]) == ("system2", "started", None)
        assert (lost["process_id"], lost["finished_at"]) == (story.first_pid, None)
        assert look.held["case"]["unknown_costs"] == 1
        assert look.rows["held"]["unknown_costs"] == 1
        assert look.summary["budget"]["unknown_costs"] == 1
        assert look.summary["budget"]["reserved_nusd"] == lost["reserve_nusd"] > 0
    calls = [
        (a["purpose"], a["attempt_number"], a["process_id"], a["status"], a["cost_nusd"])
        for a in story.end.held["attempts"]
    ]
    assert calls == [
        ("system1", 1, story.first_pid, "completed", JEV_COST),
        ("system2", 1, story.first_pid, "started", None),
        ("system2", 2, story.second_pid, "completed", SYSTEM2_COST),
        ("check", 1, story.second_pid, "completed", JEV_COST),
    ]
    assert story.end.rows["held"]["cost_nusd"] == 2 * JEV_COST + SYSTEM2_COST


def test_all_costs_add_up(story: Story) -> None:
    saved = [row["cost_nusd"] for row in story.world.rows(store.attempts)]
    known, unknown = sum(filter(None, saved)), saved.count(None)
    run = story.end.held["run"]
    totals = [run, story.end.summary["budget"]]
    assert [(t["cost_nusd"], t["unknown_costs"]) for t in totals] == [(known, unknown)] * 2
    for parts in (story.end.rows.values(), story.end.summary["models"]):
        assert sum(part["cost_nusd"] for part in parts) == known > 0
        assert sum(part["unknown_costs"] for part in parts) == unknown == 1
    assert story.end.rows["clear"]["attempts"] == 0


def test_each_posting_is_one_entry(story: Story) -> None:
    ledger = {row["case_id"]: row for row in story.world.rows(store.ledger)}
    assert len(ledger) == len(story.world.rows(store.ledger)) == 4
    book = story.end.summary["book"]
    posted = sum(row["amount_cents"] for row in ledger.values())
    assert (book["entries"], book["posted_cents"]) == (4, posted)
    assert story.end.held["run"]["posted_cents"] == posted
    assert story.end.held["run"]["states"] == {
        "closed_match": 1,
        "closed_no_correction": 1,
        "closed_rejected": 1,
        "posted": 4,
    }
    assert story.cases["markup"]["ledger"] is None
    assert story.cases["held"]["ledger"] == {
        name: value
        for name, value in ledger["case-held"].items()
        if name not in ("case_id", "run_id", "decided_by")
    } | {"decided_by": {"id": story.world.people["approver"], "name": "approver"}}


def test_a_replaced_proposal_shows_both(story: Story) -> None:
    """AC-18, with who decided and when."""
    found = story.cases["high"]
    first, second = candidate_ids("high", "refund_too_low")
    assert found["case"]["proposed"]["id"] == first
    assert found["case"]["final"]["id"] == second
    assert (found["ledger"]["proposed_candidate_id"], found["ledger"]["candidate_id"]) == (
        first,
        second,
    )
    review = found["reviews"][0]
    saved = story.world.rows(store.decisions, review_item_id=review["id"])[0]
    assert review["decision"] == {
        "kind": "replace",
        "candidate_id": second,
        "status": "done",
        "void_reason": None,
        "decided_by": {"id": story.world.people["senior"], "name": "senior"},
        "decided_at": saved["decided_at"],
        "finished_at": saved["finished_at"],
    }
    assert saved["finished_at"] is not None


def test_what_both_systems_said(story: Story) -> None:
    held = story.end.held
    chosen = candidate_id("held", "refund_too_low")
    system1 = held["system1"]
    assert (system1["choice_a"], system1["choice_b"]) == (chosen, chosen)
    assert system1["result"]["confidence_a"] == 0.25
    assert system1["result"]["order_a"][chosen] == pytest.approx(0.9)
    assert "low_confidence" in held["case"]["reasons"]
    assert held["proposal"]["candidate_id"] == chosen
    assert held["proposal"]["explanation"] == EXPLANATION
    assert [claim["kind"] for claim in held["proposal"]["claims"]] == [
        "record_exists",
        "note_meaning",
    ]
    assert held["check"] == {
        "status": "passed",
        "supports_candidate": True,
        "failed_claims": [],
        "support_score": script("held").support,
        "claim_scores": [None, script("held").claim],
    }
    assert story.cases["one"]["proposal"] is None
    assert story.cases["one"]["check"] is None
    assert story.cases["clear"]["system1"] is None


def test_what_failed_in_a_check(story: Story) -> None:
    failing = story.cases["failing"]
    assert failing["check"]["status"] == "failed"
    assert failing["check"]["support_score"] == script("failing").support
    assert failing["check"]["claim_scores"] == [None, script("failing").claim]
    assert [claim["kind"] for claim in failing["check"]["failed_claims"]] == ["note_meaning"]
    assert {attempt["revision"] for attempt in failing["attempts"]} == {0, 1}
    saved = story.world.rows(store.guardrail_events, case_id="case-failing")
    names = ("place", "rule", "action", "detail", "created_at")
    assert failing["guardrails"] == [{name: row[name] for name in names} for row in saved]
    assert ("turns", "revisions") in {(g["place"], g["rule"]) for g in failing["guardrails"]}


def test_the_timeline_goes_over_the_kill(story: Story) -> None:
    held = story.end.held
    assert not story.steps_error
    line = held["timeline"]
    assert [entry["started_at"] for entry in line] == sorted(e["started_at"] for e in line)
    steps = [entry for entry in line if entry["source"] == "step"]
    names = [entry["name"] for entry in steps]
    assert names[:2] == ["begin", "examine"]
    assert names[-2:] == ["post", "score_person_agreed"]
    assert {"ask", "check", "review"} <= set(names)
    assert {(e["status"], e["process_id"], e["attempt_id"]) for e in steps} == {
        ("done", None, None)
    }
    item = held["reviews"][0]["id"]
    assert {entry["workflow_id"] for entry in steps} == {
        f"case:{story.run_id}:case-held",
        f"decision:{item}",
    }
    attempts = [entry for entry in line if entry["source"] == "attempt"]
    assert [(e["attempt_id"], e["process_id"], e["status"]) for e in attempts] == [
        (a["id"], a["process_id"], a["status"]) for a in held["attempts"]
    ]
    saved = story.world.rows(store.cases, case_id="case-held")[0]
    assert held["trace_id"] == saved["traceparent"].split("-")[1]
    assert held["active_ms"] == saved["active_ms"]
