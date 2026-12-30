"""Every route of the console, who may use it, and a harmless request for each."""

from dataclasses import dataclass

VIEW = frozenset({"viewer", "operator", "approver", "senior_approver", "admin"})
OPERATOR = frozenset({"operator"})
APPROVERS = frozenset({"approver", "senior_approver"})
ADMIN = frozenset({"admin"})


@dataclass(frozen=True)
class Rule:
    """One route: who may use it, a request, and what someone who may gets for that request."""

    roles: frozenset[str] | None  # `None`: anyone, without a session
    path: str
    outcome: tuple[int, str | None] = (200, None)
    json: object = None


NOWHERE = (404, "not_found")
CASE = "/api/runs/no-run/cases/case-one"

RULES: dict[tuple[str, str], Rule] = {
    ("GET", "/"): Rule(None, "/"),
    ("GET", "/static/{path}"): Rule(None, "/static/none.js"),
    ("POST", "/api/sign-in"): Rule(
        None, "/api/sign-in", (401, "refused"), {"username": "nobody", "password": "wrong"}
    ),
    ("POST", "/api/sign-out"): Rule(VIEW, "/api/sign-out"),
    ("GET", "/api/me"): Rule(VIEW, "/api/me"),
    ("GET", "/api/options"): Rule(VIEW, "/api/options"),
    ("GET", "/api/summary"): Rule(VIEW, "/api/summary"),
    ("GET", "/api/runs"): Rule(VIEW, "/api/runs"),
    ("GET", "/api/cases"): Rule(VIEW, "/api/cases"),
    ("GET", "/api/runs/{run_id}/cases/{case_id}"): Rule(VIEW, CASE, NOWHERE),
    ("GET", "/api/runs/{run_id}/cases/{case_id}/questions"): Rule(
        VIEW, f"{CASE}/questions", NOWHERE
    ),
    ("GET", "/api/audit"): Rule(ADMIN, "/api/audit"),
    ("POST", "/api/runs"): Rule(OPERATOR, "/api/runs", NOWHERE, {"case_ids": ["case-nowhere"]}),
    ("POST", "/api/runs/{run_id}/cases/{case_id}/cancel"): Rule(
        OPERATOR, f"{CASE}/cancel", NOWHERE
    ),
    ("POST", "/api/runs/{run_id}/cases/{case_id}/questions"): Rule(  # `ask`, which all have
        VIEW, f"{CASE}/questions", NOWHERE, {"question": "Why?"}
    ),
    ("POST", "/api/books"): Rule(OPERATOR, "/api/books"),
    ("POST", "/api/crash-points"): Rule(
        OPERATOR,
        "/api/crash-points",
        NOWHERE,
        {"name": "mid_model_call", "case_id": "case-nowhere", "system": "system1"},
    ),
    ("POST", "/api/worker/kill"): Rule(OPERATOR, "/api/worker/kill", (409, "no_worker")),
    ("POST", "/api/worker/restart"): Rule(OPERATOR, "/api/worker/restart"),
    ("POST", "/api/reviews/{review_item_id}/decision"): Rule(
        APPROVERS, "/api/reviews/no-item/decision", NOWHERE, {"kind": "reject"}
    ),
}
