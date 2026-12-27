"""Writes what an evaluation leaves in its database, without a worker.

The rows are those that a real worker with fake providers wrote for each arm; INTERFACE.md says how
they were looked at. Cases change through the store's own functions. Attempts have the bodies that
the providers send, because System 2's first proposal is saved nowhere else.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import sqlalchemy as sa
from sqlalchemy.orm import Session
from t15_cases import Item

from recon import store
from recon.config import RunSnapshot, Settings
from recon.domain import (
    CheckResult,
    CorrectionType,
    Proposal,
    Reason,
    RecordExists,
    S1Result,
    case_workflow_id,
)

ArmName = Literal["system1", "system2", "both"]
WORKER = "system:worker"
SNAPSHOT: RunSnapshot = Settings().snapshot()
MANIFEST = "a" * 64
EXPLANATION = "EXPLANATION-MARKER"
JEV_COST = 10_000
ASK_COST = 100_000
RESERVE = 5_000_000


@dataclass(frozen=True)
class Offer:
    """One proposal of System 2, and what its check says."""

    kind: CorrectionType
    support: float = 0.9  # Jev's answer; under 0.5 the check fails
    true_claim: bool = True  # false: the records refute the claim, so code refuses it


@dataclass(frozen=True)
class Flow:
    """What happened to one case-run."""

    s1: CorrectionType | None = None  # System 1's choice in both orders; None: no answer
    s1_other: CorrectionType | None = None  # its choice in the second order, if another
    confidence: float = 0.95
    reasons: tuple[Reason, ...] = ()
    offers: tuple[Offer, ...] = ()  # the first, then the revision
    tool_turns: int = 0
    cause: str = "approval"
    closed: bool = False  # without a person
    guardrails: tuple[str, ...] = ()  # "place/rule", a row for each
    lost_nusd: int = 0  # the reserve of a first attempt whose cost is unknown
    lost_ask_nusd: int = 0  # the same for the first call of System 2
    bad_outputs: tuple[str, ...] = ()  # rejected answers before the first proposal
    error: str | None = None
    unfinished: bool = False


class Rows:
    """Writes runs of one evaluation, each in a book of its own, one millisecond apart."""

    def __init__(
        self,
        session: Session,
        *,
        split: str = "test",
        manifest_hash: str = MANIFEST,
        snapshot: RunSnapshot = SNAPSHOT,
        ask_cost: int = ASK_COST,
        ask_reserve: int = RESERVE,
        prefix: str = "",
    ) -> None:
        self.session = session
        self.split = split
        self.manifest_hash = manifest_hash
        self.snapshot = snapshot
        self.ask_cost = ask_cost
        self.ask_reserve = ask_reserve
        self.prefix = prefix or f"{split}-{manifest_hash[:4]}"
        self.number = 0

    def start(self, *, arms: Sequence[str] = ("system1", "system2", "both")) -> None:
        """The audit row of one command that was allowed to start."""
        store.write_audit(
            self.session,
            actor="cli:local",
            action="evaluation.start",
            target=self.manifest_hash,
            detail={"split": self.split, "arms": list(arms)},
        )

    def run(self, arm: ArmName, repeat: int, flows: Sequence[tuple[Item, Flow]]) -> str:
        """One run with its cases; gives its ID."""
        self.number += 1
        run_id = f"{self.prefix}-{self.number}"
        book = store.open_book(self.session, actor="cli:local")
        store.create_run(
            self.session,
            run_id=run_id,
            kind="evaluation",
            started_by="cli:local",
            snapshot=self.snapshot,
            case_ids=[item.id for item, _ in flows],
            book_id=book,
            on_unavailable="refuse",
        )
        self.session.execute(
            sa.update(store.runs)
            .where(store.runs.c.id == run_id)
            .values(
                arm=arm,
                repeat=repeat,
                split=self.split,
                manifest_hash=self.manifest_hash,
                created_at=1_790_000_000_000 + self.number,
            )
        )
        for item, flow in flows:
            self._case(run_id, arm, item, flow)
        return run_id

    def baseline(self, item: Item, answers: dict[CorrectionType, float], cost: int = 1_000) -> None:
        """Jev's answer about a case of which it saw only the notes."""
        chosen = max(answers, key=lambda kind: answers[kind])
        self._attempt(
            f"baseline:{self.manifest_hash}:{item.id}",
            None,
            item,
            purpose="baseline",
            cost=cost,
            response=_jev(
                {
                    "type": {
                        "type": "choice",
                        "choice": chosen,
                        "confidence": 0.5,
                        "probabilities": answers,
                    }
                }
            ),
        )

    def _case(self, run_id: str, arm: ArmName, item: Item, flow: Flow) -> None:
        keys = {"run_id": run_id, "case_id": item.id}
        store.start_investigating(self.session, **keys, actor=WORKER)
        store.save_findings(self.session, **keys, facts=item.facts)
        s1 = self._system1(run_id, arm, item, flow)
        proposals = self._system2(run_id, arm, item, flow)
        proposal, check = proposals[-1] if proposals else (None, None)
        if s1 is not None or proposals or flow.reasons:
            store.save_findings(
                self.session, **keys, s1=s1, reasons=flow.reasons, proposal=proposal, check=check
            )
        for place_and_rule in flow.guardrails:
            place, rule = place_and_rule.split("/")
            self.session.execute(
                sa.insert(store.guardrail_events).values(
                    **keys, place=place, rule=rule, action="stopped", detail={}, created_at=1
                )
            )
        if flow.unfinished:
            return
        chosen = proposal.candidate_id if proposal else None
        if (
            proposal is None
            and flow.s1 is not None
            and arm != "system2"
            and flow.cause == "approval"
        ):
            chosen = item.candidate(flow.s1)
        if flow.closed:
            store.close_without_person(
                self.session,
                **keys,
                state="closed_no_correction",
                candidate_id=chosen,
                actor=WORKER,
            )
        else:
            store.send_to_review(
                self.session,
                **keys,
                cause=flow.cause,
                reasons=flow.reasons,
                proposed_candidate_id=chosen,
                proposal=proposal,
                check=check,
                actor=WORKER,
            )
        if flow.error is not None:
            self.session.execute(
                sa.update(store.cases)
                .where(store.cases.c.run_id == run_id, store.cases.c.case_id == item.id)
                .values(error=flow.error)
            )

    def _system1(self, run_id: str, arm: ArmName, item: Item, flow: Flow) -> S1Result | None:
        if arm == "system2" or flow.s1 is None:
            return None
        if flow.lost_nusd:
            self._attempt(
                case_workflow_id(run_id, item.id),
                run_id,
                item,
                purpose="system1",
                cost=None,
                reserve=flow.lost_nusd,
                response=None,
            )
        first = _probabilities(item, flow.s1)
        second = _probabilities(item, flow.s1_other or flow.s1)
        result = S1Result(
            order_a=first,
            order_b=second,
            confidence_a=flow.confidence,
            confidence_b=flow.confidence,
            notes_contradict=0.0,
            suspected_instruction=0.0,
            enough_evidence=0.97,
        )
        self._attempt(
            case_workflow_id(run_id, item.id),
            run_id,
            item,
            purpose="system1",
            number=2 if flow.lost_nusd else 1,
            cost=JEV_COST,
            response=_jev({"notes_contradict": {"type": "noul", "noul": 0.0}}),
        )
        return result

    def _system2(
        self, run_id: str, arm: ArmName, item: Item, flow: Flow
    ) -> list[tuple[Proposal, CheckResult]]:
        workflow_id = case_workflow_id(run_id, item.id)

        lost = flow.lost_ask_nusd

        def ask(message: dict[str, Any], finish: str, **numbers: int) -> None:
            nonlocal lost
            again = bool(lost)
            if lost:  # the call was cut off, and is made again
                self._attempt(
                    workflow_id,
                    run_id,
                    item,
                    purpose="system2",
                    cost=None,
                    reserve=lost,
                    response=None,
                    **numbers,
                )
                lost = 0
            self._attempt(
                workflow_id,
                run_id,
                item,
                purpose="system2",
                cost=self.ask_cost,
                reserve=self.ask_reserve,
                number=2 if again else 1,
                response=_chat(message, finish),
                **numbers,
            )

        for turn in range(flow.tool_turns):
            call = {"name": "get_record", "arguments": '{"record_id": "x"}'}
            tools = [{"id": f"call-{turn}", "type": "function", "function": call}]
            ask({"content": None, "tool_calls": tools}, "tool_calls", turn=turn)
            if arm == "both":
                self._attempt(
                    workflow_id,
                    run_id,
                    item,
                    purpose="screen",
                    turn=turn,
                    cost=JEV_COST,
                    response=_jev({"suspected_instruction": {"type": "noul", "noul": 0.1}}),
                )
        for number, content in enumerate(flow.bad_outputs):
            finish = "length" if content.startswith("CUT") else "stop"
            text = content.removeprefix("CUT")
            ask({"content": text}, finish, turn=flow.tool_turns, output_try=number)
        found = []
        for revision, offer in enumerate(flow.offers):
            claim = RecordExists(
                record_id=f"payment-{item.name}" if offer.true_claim else "payment-of-nobody"
            )
            proposal = Proposal(
                candidate_id=item.candidate(offer.kind), claims=(claim,), explanation=EXPLANATION
            )
            ask(
                {"content": proposal.model_dump_json()},
                "stop",
                turn=flow.tool_turns,
                revision=revision,
                output_try=len(flow.bad_outputs) if revision == 0 else 0,
            )
            supports = offer.support >= 0.5 if arm == "both" else None
            if arm == "both":
                self._attempt(
                    workflow_id,
                    run_id,
                    item,
                    purpose="check",
                    turn=flow.tool_turns,
                    revision=revision,
                    cost=JEV_COST,
                    response=_jev({"supports_candidate": {"type": "noul", "noul": offer.support}}),
                )
            passed = offer.true_claim and supports is not False
            check = CheckResult(
                status="passed" if passed else "failed",
                failed_claims=() if offer.true_claim else (claim,),
                supports_candidate=supports,
            )
            found.append((proposal, check))
        return found

    def _attempt(
        self,
        workflow_id: str,
        run_id: str | None,
        item: Item,
        *,
        purpose: str,
        cost: int | None,
        response: dict[str, Any] | None,
        turn: int = 0,
        revision: int = 0,
        output_try: int = 0,
        number: int = 1,
        reserve: int = RESERVE,
    ) -> None:
        jev = purpose != "system2"
        key = f"{workflow_id}/{purpose}/{turn}/{revision}/{output_try}"
        self.session.execute(
            sa.insert(store.attempts).values(
                id=f"{key}/{number}",
                workflow_id=workflow_id,
                purpose=purpose,
                turn=turn,
                revision=revision,
                output_try=output_try,
                request_hash=key,
                attempt_number=number,
                run_id=run_id,
                case_id=item.id,
                process_id=1,
                mode="live",
                status="completed" if response else "failed",
                provider="typesafe" if jev else "openrouter",
                model="jev-1.16.0" if jev else self.snapshot.system2.model,
                reserve_nusd=reserve,
                cost_nusd=cost,
                response=response,
                started_at=1_790_000_000_000,
                finished_at=1_790_000_000_500,
            )
        )


def _probabilities(item: Item, kind: CorrectionType) -> dict[str, float]:
    """The chosen candidate at 0.9, and the others together at 0.1."""
    ids = [c.id for c in item.facts.candidates]
    chosen = item.candidate(kind)
    return {i: 0.9 if i == chosen else 0.1 / (len(ids) - 1) for i in ids}


def _jev(answers: dict[str, Any]) -> dict[str, Any]:
    """A response of Jev."""
    usage = {"input_tokens": 1_000, "output_tokens": 12}
    return {"model": "jev-1.16.0", "answers": answers, "usage": usage}


def _chat(message: dict[str, Any], finish: str) -> dict[str, Any]:
    """A response of OpenRouter."""
    return json.loads(
        json.dumps(
            {
                "id": "gen-1",
                "object": "chat.completion",
                "model": "anthropic/claude-haiku-5.5",
                "provider": "Anthropic",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": finish,
                        "message": {"role": "assistant", "refusal": None, **message},
                    }
                ],
                "usage": {"prompt_tokens": 326, "completion_tokens": 57, "cost": 6.11e-05},
            }
        )
    )
