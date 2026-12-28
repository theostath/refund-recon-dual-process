"""What the evaluation saved for counting and judging hallucinations, and the file of the audit.

The rules are in `recon.hallucinations`. This module reads System 2's outputs, Jev's answers and
the sentences that a person labels. `tests/p4_hallucinations/INTERFACE.md` gives the exact
behaviour.
"""

import json
import os
import tempfile
import time
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import Session

from recon import store
from recon._providers import BadResponse, jev_answers
from recon.config import Limits
from recon.evaluation_base import (
    CaseRun,
    EvaluationError,
    SplitName,
    _of_split,
    judge_workflow_id,
    newest,
    of_judge,
    read_case_runs,
)
from recon.facts import RefundCase
from recon.hallucinations import (
    MAX_SENTENCES,
    Explained,
    Label,
    Mistake,
    Outputs,
    draw,
    judge_request,
    read_outputs,
    split_sentences,
)
from recon.privacy import Reduced

JUDGED = "evaluation.judge"  # the audited action that begins a judging
RULES = "hallucinations.py"  # the file whose hash says by which rules it was judged

_WITHHELD = ("suspected_instruction", "screen_failed")
_TRIES = 10  # to replace a file that another program looks at
_PAUSE_SECONDS = 0.1


# System 2's outputs


@dataclass(frozen=True)
class Investigated:
    """A case-run in which System 2 answered. Without a reduced case nothing is known of it."""

    run: CaseRun
    case: RefundCase | None
    outputs: Outputs | None


def _by_case(rows: Iterable[Sequence[Any]]) -> dict[tuple[str, str], list[Any]]:
    """The third column of rows that begin with a run and a case ID."""
    found: defaultdict[tuple[str, str], list[Any]] = defaultdict(list)
    for run_id, case_id, value in rows:
        found[run_id, case_id].append(value)
    return found


def read_investigated(session: Session, split: SplitName, manifest_hash: str) -> list[Investigated]:
    """The newest case-runs of an evaluation that ended, are valid and have answers of System 2."""
    attempts, events = store.attempts.c, store.guardrail_events.c
    reductions = store.reductions
    in_evaluation = sa.select(store.runs.c.id).where(_of_split(split, manifest_hash))
    answers = _by_case(
        session.execute(
            sa.select(attempts.run_id, attempts.case_id, attempts.response)
            .where(
                attempts.purpose == "system2",
                attempts.status == "completed",
                attempts.run_id.in_(in_evaluation),
            )
            .order_by(
                attempts.revision, attempts.turn, attempts.output_try, attempts.attempt_number
            )
        )
    )
    withheld = _by_case(
        session.execute(
            sa.select(events.run_id, events.case_id, events.detail).where(
                events.place == "tools",
                events.rule.in_(_WITHHELD),
                events.run_id.in_(in_evaluation),
            )
        )
    )
    reduced: dict[tuple[str, str], list[Any]] = {}
    if sa.inspect(session.connection()).has_table(reductions.name):
        columns = reductions.c
        query = sa.select(columns.run_id, columns.case_id, columns.reduced_case)
        reduced = _by_case(session.execute(query.where(columns.run_id.in_(in_evaluation))))

    found = []
    for run in newest(read_case_runs(session, split, manifest_hash)).values():
        place = (run.run_id, run.case_id)
        if run.status in ("unfinished", "invalid") or place not in answers:
            continue
        case = outputs = None
        if place in reduced:
            case = RefundCase.model_validate(reduced[place][0])
            outputs = read_outputs(
                answers[place],
                case,
                limits=Limits.model_validate(run.snapshot["limits"]),
                withheld={
                    str(detail.get("record_id")) for detail in withheld.get(place, ()) if detail
                },
            )
        found.append(Investigated(run, case, outputs))
    return found


@dataclass(frozen=True)
class ToJudge:
    """A first explanation with at least one sentence, and how many are over the limit."""

    explained: Explained
    left_out: int


def first_explanations(investigated: Iterable[Investigated]) -> list[ToJudge]:
    """What the judge is asked about."""
    found = []
    for one in investigated:
        if one.case is None or one.outputs is None or one.outputs.first is None:
            continue
        sentences = split_sentences(one.outputs.first.proposal.explanation)
        if sentences:
            explained = Explained(
                run_id=one.run.run_id,
                case_id=one.run.case_id,
                case=one.case,
                opened=one.outputs.first.opened,
                sentences=sentences[:MAX_SENTENCES],
            )
            found.append(ToJudge(explained, max(0, len(sentences) - MAX_SENTENCES)))
    return found


# Jev's answers


def judge_responses(
    session: Session, split: SplitName, manifest_hash: str
) -> dict[tuple[str, int], tuple[str, Any]]:
    """The request hash and response of each finished call, by workflow ID and turn."""
    columns = store.attempts.c
    query = (
        sa.select(columns.workflow_id, columns.turn, columns.request_hash, columns.response)
        .where(
            of_judge(split, manifest_hash), columns.mode == "live", columns.status == "completed"
        )
        .order_by(columns.attempt_number)
    )
    return {(row[0], row[1]): (row[2], row[3]) for row in session.execute(query)}


def was_judged(session: Session, split: SplitName, manifest_hash: str) -> bool:
    """Whether the judge was asked anything about an evaluation."""
    query = sa.select(sa.exists().where(of_judge(split, manifest_hash)))
    return bool(session.scalar(query))


def read_probabilities(
    responses: Mapping[tuple[str, int], tuple[str, Any]],
    workflow_id: str,
    turn: int,
    explained: Explained,
) -> list[Mapping[str, float]] | None:
    """Jev's answer about each sentence, or `None` without a usable one."""
    _, response = responses.get((workflow_id, turn), ("", None))
    _, questions = judge_request(Reduced(explained.case, {}), explained.opened, explained.sentences)
    try:
        choices, _ = jev_answers(response or {}, questions)
    except BadResponse:
        return None
    found: list[Mapping[str, float]] = [choices[name].probabilities for name in questions]
    complete = all(one.keys() >= set(get_args(Label)) for one in found)
    return found if complete else None


# The audit


class _Model(BaseModel):
    """Base of the audit's file: unknown fields are errors."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class AuditSentence(_Model):
    """One sentence for the person, and the label that the person gave."""

    id: str
    run_id: str
    case_id: str
    number: int
    text: str
    planted: Mistake | None
    label: Label | None


class Audit(_Model):
    """The sentences of one evaluation of development, in the order they are shown."""

    manifest_hash: str
    rules: str
    sentences: tuple[AuditSentence, ...]


def audit_path(folder: Path, manifest_hash: str) -> Path:
    """Where the audit of an evaluation is; `folder` is the evaluation's data folder."""
    return folder / f"audit-{manifest_hash}.json"


def draw_audit(
    explained: Iterable[Explained],
    cancelled_by: Mapping[str, str | None],
    *,
    manifest_hash: str,
    rules: str,
) -> Audit:
    """A new audit without labels."""
    drawn = draw(explained, cancelled_by, seed=manifest_hash)
    return Audit(
        manifest_hash=manifest_hash,
        rules=rules,
        sentences=tuple(
            AuditSentence(
                id=str(place),
                run_id=one.run_id,
                case_id=one.case_id,
                number=one.number,
                text=one.text,
                planted=one.planted,
                label=None,
            )
            for place, one in enumerate(drawn, 1)
        ),
    )


def read_audit(path: Path) -> Audit | None:
    """The audit in a file, or `None` without the file. A damaged one is an error."""
    try:
        return Audit.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except ValidationError:
        raise EvaluationError(
            "the file with the labels of the audit is damaged; it is left as it is, so that it "
            "can be repaired"
        ) from None


def write_audit_file(path: Path, audit: Audit) -> None:
    """Write the file next to the old one and then replace that in one step."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(audit.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
    with tempfile.NamedTemporaryFile(
        "wb", dir=path.parent, prefix="new-", suffix=".tmp", delete=False
    ) as file:
        file.write(text.encode())
        file.flush()
        os.fsync(file.fileno())
    new = Path(file.name)
    try:
        for attempt in range(_TRIES):
            try:
                os.replace(new, path)
                return
            except PermissionError:  # Windows, while a virus scanner or an editor has the old one
                if attempt == _TRIES - 1:
                    raise
                time.sleep(_PAUSE_SECONDS)
    finally:
        new.unlink(missing_ok=True)


def save_label(path: Path, sentence_id: str, label: Label) -> Audit:
    """Add one label to what the file has now, and give the new content.

    The file is read again, so that a label from another window is not lost.
    """
    audit = read_audit(path)
    if audit is None:
        raise EvaluationError("the file with the labels of the audit is gone")
    sentences = tuple(
        one.model_copy(update={"label": label}) if one.id == sentence_id and not one.label else one
        for one in audit.sentences
    )
    audit = audit.model_copy(update={"sentences": sentences})
    write_audit_file(path, audit)
    return audit


def judged_rules(session: Session, split: SplitName, manifest_hash: str) -> str | None:
    """The hash of the rules by which an evaluation was judged last."""
    columns = store.audit.c
    query = (
        sa.select(columns.detail)
        .where(columns.action == JUDGED, columns.target == manifest_hash)
        .order_by(columns.id.desc())
    )
    for detail in session.scalars(query):
        if (detail or {}).get("split") == split:
            rules: str | None = detail.get("rules")
            return rules
    return None


def audited_workflow_id(audit: Audit, sentence: AuditSentence) -> str:
    """The workflow ID of the judge's request with a sentence of the audit."""
    return judge_workflow_id("development", audit.manifest_hash, sentence.run_id, sentence.case_id)
