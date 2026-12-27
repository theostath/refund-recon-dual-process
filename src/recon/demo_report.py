"""What the demo prints about a case, and the expectations of `recon demo --check`.

Everything is read from the databases of the demo's own folder. `tests/t11_demo/INTERFACE.md`
gives the labels and the expectations.
"""

import re
import textwrap
import unicodedata
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from dbos import DBOSClient, WorkflowStatus

from recon import store, tracing
from recon.config import Limits, Settings
from recon.domain import (
    FINAL_STATES,
    Candidate,
    Facts,
    Proposal,
    S1Result,
    case_workflow_id,
    decision_workflow_id,
)
from recon.facts import RefundCase
from recon.privacy import restore
from recon.router import first_choice
from recon.telemetry import StoredSpan, open_store, read_spans
from recon.workflows import APPLICATION, LEDGER_CRASH_POINT, MODEL_CRASH_POINTS, dbos_url

CRASH_POINTS = (*MODEL_CRASH_POINTS, LEDGER_CRASH_POINT)
_UNFINISHED = frozenset({"PENDING", "ENQUEUED", "DELAYED"})

_WIDTH = 100
_INDENT = "    "
_EXPLANATION_CHARS = 280
_PROBLEM_CHARS = 300


# Words for the codes

_FINDINGS = {
    "settlement_pending": "the airline still has time to pay",
    "fee_retained_correctly": "the cancellation fee explains the difference",
    "duplicate_refund": "the same refund was paid twice",
    "refund_too_low": "the customer got too little back",
    "refund_too_high": "the customer got too much back",
    "airline_short_settlement": "the airline paid less than it confirmed",
    "posted_to_wrong_booking": "a refund was entered on the wrong booking",
    "chargeback_and_refund": "the customer got money back both from us and through the bank",
    "insufficient_evidence": "the records and notes do not settle what went wrong",
}
_ACTIONS = {
    "settlement_pending": "move no money yet, {}",
    "fee_retained_correctly": "move no money, {}",
    "duplicate_refund": "claim {} back from the customer",
    "refund_too_low": "pay the customer {} more",
    "refund_too_high": "claim {} back from the customer",
    "airline_short_settlement": "claim {} from the airline",
    "posted_to_wrong_booking": "move {} to the linked booking",
    "chargeback_and_refund": "claim {} back from the bank",
    "insufficient_evidence": "move no money, {}",
}
_REASONS = {
    "low_confidence": "Jev was not sure enough",
    "order_sensitive": "Jev chose differently when the options came in another order",
    "notes_contradict": "a note seems to contradict the records",
    "suspected_instruction": "a text in the case seems to give orders to the program",
    "not_enough_evidence": "the evidence may not be enough",
    "high_value": f"EUR {Limits().high_value_cents // 100} or more is at stake",
    "s1_unavailable": "Jev gave no answer",
}
_CAUSES = {
    "approval": "it needs an approval",
    "input_limit": "its notes are too many or too long for a model",
    "invalid_output": "System 2's answer could not be used",
    "tool_violations": "System 2 asked for things that it may not have",
    "time_limit": "the time for one case is used up",
    "case_cost": "the money for one case is used up",
    "check_failed": "the proposal did not pass its check",
    "budget": "the budget is used up",
    "system2_unavailable": "System 2 gave no answer",
    "check_unavailable": "the proposal could not be checked",
    "book_limit": "the ledger's limit would be passed",
    "workflow_error": "something unexpected went wrong",
}
_ENDS = {
    "posted": "the correction is in the ledger",
    "already_posted": "the ledger already had a correction for it",
    "closed_match": "the records agree, so there is nothing to correct",
    "closed_no_correction": "no money has to move",
    "closed_rejected": "the proposal was rejected, so nothing is corrected",
    "cancelled": "the case was cancelled",
}
_MOMENTS = {
    "mid_model_call": "while System 2 was being asked",
    "after_response_before_save": "after System 2 had answered, before the answer was saved",
    "after_save_before_checkpoint": "right after System 2's answer was saved",
    LEDGER_CRASH_POINT: "right after the ledger entry was saved",
}
_CHECKS = {
    "killed": "the worker really died in the middle, and another one finished the case",
    "attempts": "only a call that was lost is made a second time",
    "states": "every case has ended, and so has all work on it",
    "decision": "each case that needed a person has one decision, which was carried out",
    "ledger": "one entry for each case that moves money, and none for the others",
    "trace": "all recorded steps of a case are under one ID, before and after the kill",
    "costs": "the cost of every call is known, except for a lost one",
    "no-model": "no model was asked about the case in which the records agree",
}


def _with_code(words: dict[str, str], code: str) -> str:
    """Plain words with the code in brackets; a code without words stands alone."""
    return f"{words[code]} ({code})" if code in words else f"({code})"


def cause_text(cause: str) -> str:
    """Why a case waits for a person."""
    return _with_code(_CAUSES, cause)


# Printing

# The euro sign, and typographic quotes, dashes, minus and dots.
_ASCII = str.maketrans(
    {
        "\u20ac": "EUR ",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u2026": "...",
    }
)
_ABSOLUTE_PATH = re.compile(r"\b[A-Za-z]:[\\/]|\\\\|(?<![\w./])/\w")


def plain(text: str) -> str:
    """The text on one line in printable ASCII, other characters replaced."""
    parts = []
    for character in unicodedata.normalize("NFKD", text.translate(_ASCII)):
        if " " <= character <= "~":
            parts.append(character)
        elif character.isspace() or unicodedata.category(character) == "Cc":
            parts.append(" ")
        elif not unicodedata.combining(character):
            parts.append("?")
    return " ".join("".join(parts).split())


def problem_text(text: str) -> str:
    """An error's text for a person: one short line without a path of this machine."""
    line = plain(text)
    path = _ABSOLUTE_PATH.search(line)
    if path is not None:
        line = line[: path.start()].rstrip() + " ..."
    return _cut(line, _PROBLEM_CHARS)


def _cut(text: str, length: int) -> str:
    """The text, cut at a word if it is longer."""
    if len(text) <= length:
        return text
    return text[: length - 4].rsplit(" ", 1)[0] + " ..."


def say(text: str = "") -> None:
    """Print a line of our own words, at once also into a pipe."""
    print(plain(text), flush=True)


def tell(label: str, text: str) -> None:
    """Print a label and its text; a long text goes on in indented lines."""
    lines = textwrap.wrap(
        plain(f"{label}: {text}"), _WIDTH, subsequent_indent=_INDENT, break_on_hyphens=False
    )
    print("\n".join(lines), flush=True)


def _euros(cents: int) -> str:
    """An amount."""
    return f"EUR {cents // 100}.{cents % 100:02d}"


def _dollars(nusd: int) -> str:
    """A cost, to a millionth of a dollar."""
    return f"${nusd / 1_000_000_000:.6f}"


def _count(number: int, one: str, more: str) -> str:
    """A number with its word."""
    return f"{number} {one if number == 1 else more}"


def _all_of(parts: Sequence[str]) -> str:
    """The parts in one sentence."""
    return " and ".join([", ".join(parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


# Reading


@dataclass(frozen=True)
class Kill:
    """What was seen when a worker was killed, and who came after it."""

    process_id: int
    exit_code: int
    workflow_id: str
    status: str | None  # of the workflow in DBOS, while no worker ran
    restarted: int


@dataclass(frozen=True)
class Told:
    """A case of the demo, with the crash point it was to meet and the kill, if there was one."""

    run_id: str
    case_id: str
    point: str | None = None
    kill: Kill | None = None


class Records:
    """Reads the three databases of one demo."""

    def __init__(self, settings: Settings) -> None:
        """Open the application database, which exists, and the telemetry."""
        self._settings = settings
        self._app = store.make_engine(settings.app_db_path)
        self._telemetry = open_store(settings.telemetry_db_path)

    def close(self) -> None:
        """Let the connections go."""
        self._app.dispose()
        self._telemetry.dispose()

    def rows(self, table: sa.Table, **where: object) -> list[dict[str, Any]]:
        """The rows with these values, oldest first."""
        query = sa.select(table).order_by(sa.text(f"{table.name}.rowid"))
        for column, value in where.items():
            query = query.where(table.c[column] == value)
        with store.read_session(self._app) as session:
            return [dict(row) for row in session.execute(query).mappings()]

    def case(self, run_id: str, case_id: str) -> dict[str, Any]:
        """The row of a case."""
        found = self.rows(store.cases, run_id=run_id, case_id=case_id)
        if not found:
            raise store.NotFound(f"no case {case_id}")
        return found[0]

    def names(self, told: Told) -> dict[str, str]:
        """What the placeholders of a case stand for."""
        with store.read_session(self._app) as session:
            return store.load_names(session, run_id=told.run_id, case_id=told.case_id)

    def attempts(self, told: Told) -> list[dict[str, Any]]:
        """The calls that were tried for a case, oldest first."""
        return self.rows(store.attempts, run_id=told.run_id, case_id=told.case_id)

    def entries(self, told: Told) -> list[dict[str, Any]]:
        """The ledger entries of a case in the book of its run."""
        books = {row["book_id"] for row in self.rows(store.runs, id=told.run_id)}
        entries = self.rows(store.ledger, case_id=told.case_id)
        return [entry for entry in entries if entry["book_id"] in books]

    def spans(self, told: Told) -> list[StoredSpan]:
        """Our own recorded steps of a case."""
        found = read_spans(self._telemetry, run_id=told.run_id, case_id=told.case_id)
        return [span for span in found if span.scope == tracing.TRACER_NAME]

    def workflows(self) -> dict[str, WorkflowStatus]:
        """Every workflow that DBOS has, by ID."""
        if not self._settings.dbos_db_path.exists():
            return {}  # looking would create it
        client = DBOSClient(
            system_database_url=dbos_url(self._settings),
            application_name=APPLICATION,
            retry_connection_errors=False,
        )
        try:
            found = client.list_workflows(load_input=False, load_output=False)
        finally:
            client.destroy()
        return {workflow.workflow_id: workflow for workflow in found}

    def finished(self, workflow_id: str) -> bool:
        """Whether DBOS has nothing left to do in a workflow."""
        workflow = self.workflows().get(workflow_id)
        return workflow is not None and workflow.status not in _UNFINISHED


def _trace_id(case: dict[str, Any]) -> str | None:
    """The trace ID that is saved with a case."""
    return None if case["traceparent"] is None else str(case["traceparent"]).split("-")[1]


# Telling

_INTRODUCTION = (
    "Each case is a cancelled booking whose refund may be wrong. A fast model, Jev, looks first. "
    "A slower one, System 2, looks into what is unclear. A correction needs an approval, and then "
    "becomes one entry in the ledger. In the first case, the worker (the program that does all "
    "this) is killed halfway. Another one goes on, and nothing may be lost or done twice."
)


def tell_start(*, live: bool, model: str, effort: str, budget_usd: object) -> None:
    """What the demo is about, and how it asks the models."""
    print(textwrap.fill(_INTRODUCTION, _WIDTH))
    say()
    if live:
        tell("Mode", f"live. Real models are asked and paid, up to a budget of ${budget_usd}.")
    else:
        tell("Mode", "replay. Saved model answers are used: no key, no network, nothing to pay.")
    tell("System 2", f"{model}, effort {effort}")


def tell_case(case: RefundCase) -> None:
    """The case as it came in."""
    paid = _euros(case.payment.amount_cents)
    refunds = [_euros(refund.amount_cents) for refund in case.refunds]
    text = f"{case.id}. The customer paid {paid} and got back {_all_of(refunds) or 'nothing'}"
    if case.chargebacks:
        text += f", and {_euros(sum(c.amount_cents for c in case.chargebacks))} through the bank"
    say()
    tell("Case", f"{text}.")
    for note in case.notes:
        tell("Note", f'"{note.text}"')


def tell_first_look(row: dict[str, Any]) -> None:
    """What Jev chose, and why System 2 was asked as well."""
    if row["s1_result"] is None:
        tell("Jev", "it gave no answer.")
    else:
        s1 = S1Result.model_validate(row["s1_result"])
        facts = Facts.model_validate(row["facts"])
        chosen = _candidate(row, first_choice(facts, s1.order_a))
        kind = "insufficient_evidence" if chosen is None else chosen.type
        sure = f"{min(s1.confidence_a, s1.confidence_b):.0%} sure"
        tell("Jev", f"{_with_code(_FINDINGS, kind)}, {sure}.")
    reasons = [_with_code(_REASONS, reason) for reason in row["reasons"] or ()]
    if reasons:
        tell("Went further", f"to System 2, because {_all_of(reasons)}.")
    elif row["s1_result"] is None:
        tell("Went further", "no, the work on the case stopped here.")
    else:
        tell("Went further", "no, there was no reason to ask System 2.")


def tell_kill(kill: Kill, point: str) -> None:
    """How the worker died, and what DBOS knew then."""
    tell(
        "Worker killed",
        f"process {kill.process_id}, exit code {kill.exit_code}, {_with_code(_MOMENTS, point)}. "
        f"DBOS, which keeps track of the work, had it as unfinished ({kill.status}).",
    )


_CALLS = {"system1": "Jev's first look", "check": "Jev's check of the proposal"}


def _call_name(attempt: dict[str, Any]) -> str:
    """What a call was for."""
    purpose = str(attempt["purpose"])
    if purpose == "system2":
        return f"call {attempt['turn'] + 1} to System 2"
    return _CALLS.get(purpose, "Jev's look at a text")


def _call_key(attempt: dict[str, Any]) -> tuple[Any, ...]:
    """What the attempts at one call have in common."""
    return tuple(attempt[name] for name in ("purpose", "turn", "revision", "output_try"))


def tell_calls(records: Records, told: Told, kill: Kill) -> None:
    """Which calls outlived the killed worker. Call it when the case has moved on."""
    attempts = records.attempts(told)
    before = [one for one in attempts if one["process_id"] == kill.process_id]
    tries = Counter(_call_key(one) for one in attempts)
    paid_again = {_call_key(one) for one in attempts if one["process_id"] == kill.restarted}

    saved = [one for one in before if one["status"] == "completed"]
    text = _count(len(saved), "saved answer", "saved answers")
    if saved:
        text += f": {_all_of([_call_name(one) for one in saved])}."
        if all(tries[_call_key(one)] == 1 for one in saved):
            text += " No model was asked again for that."
    tell("Reused", text)

    lost = [one for one in before if one["status"] == "started"]
    text = _count(len(lost), "call", "calls")
    if lost:
        text += f", cost unknown: {_all_of([_call_name(one) for one in lost])}."
        if all(_call_key(one) in paid_again for one in lost):
            text += " The new worker asked again."
    tell("Lost", text)


def _candidate(row: dict[str, Any], candidate_id: str | None) -> Candidate | None:
    """The candidate of that ID among the saved facts of a case."""
    if row["facts"] is None:
        return None
    found = Facts.model_validate(row["facts"]).candidates
    return next((one for one in found if one.id == candidate_id), None)


def tell_proposal(row: dict[str, Any], item: dict[str, Any], names: Mapping[str, str]) -> bool:
    """What a person is asked to approve, with the names back; says whether there is anything."""
    candidate = _candidate(row, item["proposed_candidate_id"])
    if candidate is None:
        return False
    action = _ACTIONS[candidate.type].format(_euros(candidate.amount_cents))
    text = f"{action}, because {_with_code(_FINDINGS, candidate.type)}."
    if item["cause"] != "approval":
        text += f" Take care: {cause_text(item['cause'])}."
    say()
    tell("Proposal", text)
    if item["proposal"] is not None:
        proposal = Proposal.model_validate(item["proposal"])
        if proposal.candidate_id == candidate.id:
            explanation = plain(restore(proposal.explanation, names))
            tell("Explanation", f'"{_cut(explanation, _EXPLANATION_CHARS)}"')
    return True


def tell_end(records: Records, told: Told, *, live: bool) -> None:
    """What the databases hold when a case has ended."""
    row = records.case(told.run_id, told.case_id)
    entries = records.entries(told)
    text = _count(len(entries), "entry", "entries")
    if entries:
        text += f": {_all_of([_euros(entry['amount_cents']) for entry in entries])}"
    tell("Ledger", f"{text}.")
    _tell_trace(records, told, _trace_id(row))
    _tell_cost(records.attempts(told), live=live)
    tell("Ended", f"{_with_code(_ENDS, row['state'])}.")


def _tell_trace(records: Records, told: Told, trace_id: str | None) -> None:
    """The ID under which the steps of a case are recorded, and how many are."""
    spans = records.spans(told)
    same = [span for span in spans if span.trace_id == trace_id]
    some = "" if len(same) == len(spans) else f"{len(same)} of "
    text = f"{trace_id}, the ID of {some}{_count(len(spans), 'recorded step', 'recorded steps')}"
    if told.kill is not None:
        workers = {told.kill.process_id, told.kill.restarted}
        if workers <= {span.attributes.get("process_id") for span in same}:
            text += ", by both workers"
    tell("Trace", f"{text}.")


def _tell_cost(attempts: Sequence[dict[str, Any]], *, live: bool) -> None:
    """The known cost of a case, and whether some of it is unknown."""
    known = _dollars(sum(one["cost_nusd"] or 0 for one in attempts))
    text = f"{known} spent" if live else f"{known}, replayed, not spent"
    if not attempts:
        text += "; no model was asked"
    unknown = sum(one["cost_nusd"] is None for one in attempts)
    if unknown:
        text += f"; the cost of {_count(unknown, 'more call', 'more calls')} is unknown"
    tell("Cost", f"{text}.")


# The expectations

_FIRST_SYSTEM2_CALL = ("system2", 0, 0, 0)
_ATTEMPTS = {
    "mid_model_call": ["started", "completed"],
    "after_response_before_save": ["started", "completed"],
    "after_save_before_checkpoint": ["completed"],
    LEDGER_CRASH_POINT: ["completed"],
}


def tell_check(records: Records, cases: Sequence[Told], *, clear: str) -> bool:
    """Print what holds and what does not, and say whether all does."""
    workflows = records.workflows()
    checks: dict[str, Iterator[tuple[Told, str]]] = {
        "killed": _check_killed(records, cases, workflows),
        "attempts": _check_attempts(records, cases),
        "states": _check_states(records, cases, workflows, clear),
        "decision": _check_decision(records, cases),
        "ledger": _check_ledger(records, cases),
        "trace": _check_trace(records, cases),
        "costs": _check_costs(records, cases),
        "no-model": _check_no_model(records, cases, clear),
    }
    say()
    say("Did all go as it should? This is what the databases have to show for every case:")
    for name, meaning in _CHECKS.items():
        say(f"- {name}: {meaning}")
    passed = True
    for name, problems in checks.items():
        found = list(problems)
        for told, what in found:
            tell("FAILED", f"{name}: {told.case_id}: {what}")
        if not found:
            tell("OK", name)
        passed = passed and not found
    tell("Result", "passed" if passed else "failed")
    return passed


def _check_killed(
    records: Records, cases: Sequence[Told], workflows: dict[str, WorkflowStatus]
) -> Iterator[tuple[Told, str]]:
    """The kill was real, and somebody else finished the case."""
    for told in cases:
        if told.point is None:
            continue
        points = records.rows(store.crash_points, name=told.point, case_id=told.case_id)
        if not points or any(point["cleared_at"] is None for point in points):
            yield told, f"the crash point {told.point} did not fire"
        kill = told.kill
        if kill is None:
            yield told, f"no worker was killed at {told.point}"
            continue
        if kill.exit_code == 0:
            yield told, "the worker ended with exit code 0"
        if kill.status != "PENDING":
            yield told, f"DBOS had the work as {kill.status} after the kill, not as PENDING"
        if kill.restarted == kill.process_id:
            yield told, f"process {kill.process_id} was not replaced"
        workflow = workflows.get(kill.workflow_id)
        if workflow is None or workflow.status != "SUCCESS":
            yield told, "the work that was cut off did not succeed later"
        elif (workflow.recovery_attempts or 0) < 2:
            yield told, "DBOS did not take the work up a second time"


def _check_attempts(records: Records, cases: Sequence[Told]) -> Iterator[tuple[Told, str]]:
    """The table of section 4, and no other call tried twice."""
    for told in cases:
        attempts = records.attempts(told)
        calls: dict[tuple[Any, ...], list[str]] = {}
        for one in attempts:
            calls.setdefault(_call_key(one), []).append(str(one["status"]))
        if told.point is not None:
            found, wanted = calls.pop(_FIRST_SYSTEM2_CALL, []), _ATTEMPTS[told.point]
            if found != wanted:
                yield (
                    told,
                    f"System 2, call 1, was tried as [{', '.join(found)}] and not as "
                    f"[{', '.join(wanted)}], with the kill at {told.point}",
                )
        for key, tries in calls.items():
            if len(tries) > 1:
                yield told, f"the call {key[0]}, turn {key[1]}, was tried {len(tries)} times"
        if told.point == LEDGER_CRASH_POINT and told.kill is not None:
            again = sum(one["process_id"] == told.kill.restarted for one in attempts)
            if again:
                yield told, f"{_count(again, 'call was', 'calls were')} made after the posting"


def _check_states(
    records: Records, cases: Sequence[Told], workflows: dict[str, WorkflowStatus], clear: str
) -> Iterator[tuple[Told, str]]:
    """Every case is where it should be, with nothing left to do."""
    for told in cases:
        state = str(records.case(told.run_id, told.case_id)["state"])
        wanted = ("closed_match",) if told.case_id == clear else ("posted", "closed_no_correction")
        if state not in wanted:
            unfinished = "" if state in FINAL_STATES else ", so it has not ended"
            yield told, f"its state is {state}{unfinished}"
        needed = [case_workflow_id(told.run_id, told.case_id)]
        needed += [decision_workflow_id(one["review_item_id"]) for one in _decisions(records, told)]
        for workflow_id in needed:
            workflow = workflows.get(workflow_id)
            if workflow is None or workflow.status != "SUCCESS":
                kind = workflow_id.partition(":")[0]
                status = "missing" if workflow is None else workflow.status
                yield told, f"the workflow of its {kind} is {status} in DBOS"


def _decisions(records: Records, told: Told) -> list[dict[str, Any]]:
    """The decisions on a case."""
    items = records.rows(store.review_items, run_id=told.run_id, case_id=told.case_id)
    return [
        decision
        for item in items
        for decision in records.rows(store.decisions, review_item_id=item["id"])
    ]


def _check_decision(records: Records, cases: Sequence[Told]) -> Iterator[tuple[Told, str]]:
    """One decision, carried out, where a person was needed."""
    for told in cases:
        found = [str(one["status"]) for one in _decisions(records, told)]
        items = records.rows(store.review_items, run_id=told.run_id, case_id=told.case_id)
        if len(found) != (1 if items else 0):
            yield told, f"it has {_count(len(found), 'decision', 'decisions')}"
        elif found and found != ["done"]:
            yield told, f"its decision is {found[0]}"


def _check_ledger(records: Records, cases: Sequence[Told]) -> Iterator[tuple[Told, str]]:
    """One entry for a posted case, and none for another."""
    for told in cases:
        state = records.case(told.run_id, told.case_id)["state"]
        found = len(records.entries(told))
        if found != (1 if state == "posted" else 0):
            yield told, f"it is {state} and has {_count(found, 'entry', 'entries')}"


def _check_trace(records: Records, cases: Sequence[Told]) -> Iterator[tuple[Told, str]]:
    """Every step is under the ID that is saved with the case."""
    for told in cases:
        saved = _trace_id(records.case(told.run_id, told.case_id))
        spans = records.spans(told)
        others = sum(span.trace_id != saved for span in spans)
        if saved is None or not spans:
            yield told, "its steps were not recorded"
        elif others:
            yield told, f"{others} of its {len(spans)} steps are under another ID"


def _check_costs(records: Records, cases: Sequence[Told]) -> Iterator[tuple[Told, str]]:
    """No cost is missing but that of a lost call."""
    for told in cases:
        for one in records.attempts(told):
            lost = one["status"] == "started"
            if lost != (one["cost_nusd"] is None):
                has = "a" if lost else "no"
                yield told, f"{_call_name(one)}, is {one['status']} and has {has} cost"


def _check_no_model(
    records: Records, cases: Sequence[Told], clear: str
) -> Iterator[tuple[Told, str]]:
    """Code alone closes the clear match."""
    for told in cases:
        if told.case_id == clear and (attempts := records.attempts(told)):
            yield told, f"{_count(len(attempts), 'call was', 'calls were')} made about it"
