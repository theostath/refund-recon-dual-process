"""The quality report over every evaluation: how long calls and cases took, and hallucinations.

It only reads what was measured, so the manifest does not freeze it. What counts as a hallucination
is in `recon.hallucinations`, which is frozen. `tests/p3_quality/INTERFACE.md` and
`tests/p4_hallucinations/INTERFACE.md` give the exact behaviour.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import accumulate
from pathlib import Path
from typing import Any, TypedDict

import sqlalchemy as sa
from sqlalchemy.orm import Session

from recon import store
from recon.evaluation_base import (
    ARM_NAMES,
    ARMS,
    BASELINE,
    JUDGE,
    CaseRun,
    EvaluationError,
    SplitName,
    judge_workflow_id,
    markdown_table,
    out_of,
    read_case_runs,
)
from recon.evaluation_judge import (
    Audit,
    Investigated,
    audit_path,
    audited_workflow_id,
    first_explanations,
    judge_responses,
    judged_rules,
    read_audit,
    read_investigated,
    read_probabilities,
    was_judged,
)
from recon.hallucinations import (
    KINDS,
    LEAST_SHARE,
    Kind,
    count_output,
    is_no_statement,
    is_unsupported,
    wilson,
)

_FAILURES = {
    "http_error": "HTTP errors",
    "broken_answer": "Broken answers",
    "no_answer": "No answer",
}
_FIGURES = {
    "p50": "p50",
    "p95": "p95",
    "p95_upper": "p95 upper bound",
    "p99": "p99",
    "p99_upper": "p99 upper bound",
    "slowest": "Slowest",
}
_NO_FIGURE = {
    "p95": "too few",
    "p99": "too few",
    "p95_upper": "no upper bound",
    "p99_upper": "no upper bound",
}


# Percentiles


class Figure(TypedDict):
    """A time; `or_more` if the call was given up then."""

    ms: int
    or_more: bool


def _upper_rank(n: int, percent: int) -> int | None:
    """Which of `n` calls, from the fastest, is an upper bound of a percentile at 95% confidence.

    It is the least k for which at least k of the calls are under the percentile with a chance of
    5% or less. The chances are whole numbers here, in units of 1 / 100**n.
    """
    most = 100**n // 20
    rank, tail, term = n + 1, 0, percent**n  # the chance that all n are under it
    while tail + term <= most:
        tail += term
        rank -= 1
        term = term * rank * (100 - percent) // ((n - rank + 1) * percent)
    return rank if rank <= n else None


def figures(
    answered_ms: Sequence[int], *, timeouts: int = 0, limit_ms: int = 60_000
) -> dict[str, Figure | None]:
    """Percentiles by nearest rank. A timeout ranks above every answered call."""
    answered = sorted(answered_ms)
    n = len(answered) + timeouts

    def number(rank: int | None) -> Figure | None:
        """The call with this number from the fastest."""
        if not rank:
            return None
        if rank > len(answered):
            return {"ms": limit_ms, "or_more": True}
        return {"ms": answered[rank - 1], "or_more": False}

    def percentile(percent: int, least: int) -> Figure | None:
        """The nearest rank, if there are enough calls."""
        return number(-(-n * percent // 100)) if n >= least else None

    return {
        "p50": percentile(50, 1),
        "p95": percentile(95, 20),
        "p95_upper": number(_upper_rank(n, 95)),
        "p99": percentile(99, 100),
        "p99_upper": number(_upper_rank(n, 99)),
        "slowest": number(n),
    }


def _at_once(spans: Iterable[tuple[int, int]]) -> int:
    """The most spans that overlap; one that ends when another starts does not."""
    changes = []
    for start, end in spans:
        # The shortest calls begin and end in the same millisecond.
        changes += [(start, 1), (max(end, start + 1), -1)]
    return max(accumulate(change for _, change in sorted(changes)), default=0)


# What was measured


@dataclass
class _Evaluation:
    """The runs of one split under one manifest, and their live calls."""

    split: SplitName
    manifest_hash: str
    snapshot: dict[str, Any]
    arms: list[str] = field(default_factory=list)  # one for each run
    calls: list[sa.Row[Any]] = field(default_factory=list)


def _read_calls(session: Session) -> Sequence[sa.Row[Any]]:
    """Every live call, with its time if there is one."""
    columns, times = store.attempts.c, store.call_times
    query: sa.Select[Any] = sa.select(
        columns.run_id,
        columns.case_id,
        columns.workflow_id,
        columns.purpose,
        columns.model,
        columns.status,
        columns.started_at,
        columns.finished_at,
    ).where(columns.mode == "live")
    if sa.inspect(session.connection()).has_table(times.name):
        query = query.add_columns(times.c.elapsed_ms, times.c.outcome).outerjoin_from(
            store.attempts, times, times.c.attempt_id == columns.id
        )
    else:  # a database from before the table
        query = query.add_columns(
            sa.null().label(times.c.elapsed_ms.name), sa.null().label(times.c.outcome.name)
        )
    return session.execute(query).all()


def _read_evaluations(session: Session) -> list[_Evaluation]:
    """Every evaluation with a live call; the one whose newest run is the newest comes first."""
    columns = store.runs.c
    query = (
        sa.select(columns.id, columns.split, columns.manifest_hash, columns.arm, columns.snapshot)
        .where(columns.kind == "evaluation", columns.manifest_hash.is_not(None))
        .order_by(columns.created_at.desc(), sa.text("runs.rowid DESC"))
    )
    found: dict[tuple[str, str], _Evaluation] = {}
    of_run: dict[str, _Evaluation] = {}
    for run in session.execute(query):
        key = (run.split, run.manifest_hash)
        of_run[run.id] = found.setdefault(key, _Evaluation(*key, run.snapshot))
        of_run[run.id].arms.append(run.arm)

    # A question of the baseline has no run: it goes by the split that its case ran in.
    cases = store.cases.c
    split_of: dict[tuple[str, str], str] = {}  # by manifest hash and case
    for row in session.execute(sa.select(cases.run_id, cases.case_id)):
        if row.run_id in of_run:
            ran = of_run[row.run_id]
            split_of[ran.manifest_hash, row.case_id] = ran.split
    known = {manifest_hash for (manifest_hash, _), split in split_of.items() if split != "test"}
    for call in _read_calls(session):
        evaluation = of_run.get(call.run_id)
        if call.run_id is None and call.purpose == BASELINE:
            _, manifest_hash, case_id = [*call.workflow_id.split(":", 2), "", ""][:3]
            # Without a split it can be about the test split, before an arm has run there.
            unknown = "" if manifest_hash in known else "development"
            split = split_of.get((manifest_hash, case_id), unknown)
            evaluation = found.get((split, manifest_hash))
        elif call.run_id is None and call.purpose == JUDGE:
            split, manifest_hash = [*call.workflow_id.split(":"), "", ""][1:3]
            evaluation = found.get((split, manifest_hash))
        if evaluation is not None:
            evaluation.calls.append(call)
    return [evaluation for evaluation in found.values() if evaluation.calls]


# Latency


def _call_row(calls: Sequence[sa.Row[Any]], limit_ms: int) -> dict[str, Any]:
    """The figures of the calls of one model and purpose."""
    ranked = [call for call in calls if call.outcome in ("answered", "timeout")]
    answered = [call.elapsed_ms for call in ranked if call.outcome == "answered"]
    timeouts = len(ranked) - len(answered)
    outcomes = Counter(call.outcome for call in calls)
    unknown = [call.status for call in calls if call.outcome is None]
    return {
        "calls": len(ranked),
        "cases": len({call.case_id for call in ranked}),
        "at_once": _at_once(
            (call.started_at, call.finished_at) for call in calls if call.finished_at is not None
        ),
        **figures(answered, timeouts=timeouts, limit_ms=limit_ms),
        "timeouts": timeouts,
        "failures": {name: outcomes[name] for name in _FAILURES},
        "interrupted": unknown.count("started"),
        "without_time": len(unknown) - unknown.count("started"),
    }


def _case_row(
    runs: Iterable[CaseRun], calls: Mapping[tuple[str, str], Sequence[sa.Row[Any]]]
) -> dict[str, Any]:
    """The figures of the case-runs of one arm."""
    left: Counter[str] = Counter()
    times, spans, case_ids = [], [], set()
    for run in runs:
        mine = calls.get((run.run_id, run.case_id), ())
        if run.status in ("invalid", "unfinished"):
            left[run.status] += 1
        elif not mine or any(call.elapsed_ms is None for call in mine):
            left["without_time"] += 1
        else:
            times.append(sum(call.elapsed_ms for call in mine))
            start = min(call.started_at for call in mine)
            spans.append((start, max(call.finished_at for call in mine)))
            case_ids.add(run.case_id)
    return {
        "case_runs": len(times),
        "cases": len(case_ids),
        "at_once": _at_once(spans),
        **figures(times),
        **{name: left[name] for name in ("invalid", "unfinished", "without_time")},
    }


def _latency(session: Session, evaluation: _Evaluation) -> dict[str, Any]:
    """How long the calls and the case-runs of one evaluation took."""
    limit_ms = round(evaluation.snapshot["limits"]["call_timeout_seconds"] * 1000)
    by_kind: defaultdict[tuple[str, str], list[sa.Row[Any]]] = defaultdict(list)
    by_case: defaultdict[tuple[str, str], list[sa.Row[Any]]] = defaultdict(list)
    for call in evaluation.calls:
        by_kind[call.model, call.purpose].append(call)
        if call.purpose != JUDGE:
            by_case[call.run_id, call.case_id].append(call)
    case_runs = read_case_runs(session, evaluation.split, evaluation.manifest_hash)
    return {
        "split": evaluation.split,
        "manifest_hash": evaluation.manifest_hash,
        "model": evaluation.snapshot["system2"]["model"],
        "effort": evaluation.snapshot["system2"]["effort"],
        "runs": len(evaluation.arms),
        "limit_ms": limit_ms,
        "calls": [
            {"model": model, "purpose": purpose, **_call_row(calls, limit_ms)}
            for (model, purpose), calls in sorted(by_kind.items())
        ],
        "cases": [
            {"arm": arm, **_case_row((run for run in case_runs if run.arm == arm), by_case)}
            for arm in ARMS
            if arm in evaluation.arms
        ],
    }


# Hallucinations

_WITH_SYSTEM2 = ("system2", "both")  # the only ones that write text


def _part(outputs: Sequence[tuple[Investigated, str]]) -> dict[str, Any]:
    """The figures of the first or the final outputs of an arm."""
    wrong: Counter[str] = Counter()
    of: Counter[str] = Counter()
    found = with_any = 0
    for one, which in outputs:
        if one.case is None or one.outputs is None:
            continue
        output = one.outputs.first if which == "first" else one.outputs.final
        # Without an output, and after the last one, every call still belongs to the case-run.
        calls = output if which == "first" and output is not None else one.outputs
        counts: dict[Kind, tuple[int, int]] = {"tool_call": (calls.foreign_calls, calls.calls)}
        if output is not None:
            found += 1
            counts.update(count_output(output, one.case))
            with_any += any(unsupported for unsupported, _ in counts.values())
        for kind, (unsupported, all_of_it) in counts.items():
            wrong[kind] += unsupported
            of[kind] += all_of_it
    return {
        "outputs": found,
        "with_any": with_any,
        "kinds": {kind: {"unsupported": wrong[kind], "of": of[kind]} for kind in KINDS},
    }


def _arm(name: str, investigated: Sequence[Investigated]) -> dict[str, Any]:
    """What code counts in the case-runs of one arm."""
    measured = [one.outputs for one in investigated if one.outputs is not None]
    return {
        "arm": name,
        "case_runs": len(investigated),
        "without_output": sum(outputs.first is None for outputs in measured),
        "not_measured": len(investigated) - len(measured),
        **{which: _part([(one, which) for one in investigated]) for which in ("first", "final")},
    }


def _share(count: int, of: int) -> dict[str, Any]:
    """A share as two counts, with its interval."""
    low, high = wilson(count, of) or (None, None)
    return {"count": count, "of": of, "low": low, "high": high}


def _audit_figures(session: Session, audit: Audit) -> dict[str, Any]:
    """How Jev's answers compare with the labels of the person."""
    investigated = read_investigated(session, "development", audit.manifest_hash)
    explained = {
        (one.explained.run_id, one.explained.case_id): one.explained
        for one in first_explanations(investigated)
    }
    responses = judge_responses(session, "development", audit.manifest_hash)
    judged = 0
    flagged: dict[bool, list[bool]] = {True: [], False: []}  # by whether the person finds it wrong
    for sentence in audit.sentences:
        about = explained.get((sentence.run_id, sentence.case_id))
        answers = about and read_probabilities(
            responses, audited_workflow_id(audit, sentence), 1 if sentence.planted else 0, about
        )
        if not answers or not 1 <= sentence.number <= len(answers):
            continue
        judged += 1
        if sentence.label is not None:
            flag = is_unsupported(answers[sentence.number - 1])
            flagged[sentence.label == "not_supported"].append(flag)
    planted = sum(sentence.planted is not None for sentence in audit.sentences)
    labelled = sum(sentence.label is not None for sentence in audit.sentences)
    detected = _share(sum(flagged[True]), len(flagged[True]))
    alarms = _share(sum(flagged[False]), len(flagged[False]))
    return {
        "manifest_hash": audit.manifest_hash,
        "real": len(audit.sentences) - planted,
        "planted": planted,
        "labelled": labelled,
        "judged": judged,
        "detected": detected,
        "false_alarms": alarms,
        "passed": labelled == judged == len(audit.sentences)
        and None not in (detected["low"], alarms["high"])
        and detected["low"] >= LEAST_SHARE
        and 1 - alarms["high"] >= LEAST_SHARE,
    }


def _read_audits(folder: Path | None, evaluations: Sequence[_Evaluation]) -> list[Audit]:
    """The audits of the evaluations of development, the newest evaluation first."""
    if folder is None:
        return []
    hashes = [one.manifest_hash for one in evaluations if one.split == "development"]
    audits = [read_audit(audit_path(folder, manifest_hash)) for manifest_hash in hashes]
    return [audit for audit in audits if audit is not None]


def _judge_figures(
    session: Session,
    evaluation: _Evaluation,
    investigated: Sequence[Investigated],
    *,
    passed: bool,
) -> dict[str, Any] | None:
    """What Jev says about the first explanations; its rates only after an audit that passed."""
    split, manifest_hash = evaluation.split, evaluation.manifest_hash
    if not was_judged(session, split, manifest_hash):
        return None
    responses = judge_responses(session, split, manifest_hash)
    proposals = not_judged = left_out = 0
    answers: list[Mapping[str, float]] = []
    for one in first_explanations(investigated):
        about = one.explained
        workflow_id = judge_workflow_id(split, manifest_hash, about.run_id, about.case_id)
        found = read_probabilities(responses, workflow_id, 0, about)
        if found is None:
            not_judged += 1
            continue
        proposals += 1
        left_out += one.left_out
        answers += found
    return {
        "proposals": proposals,
        "not_judged": not_judged,
        "sentences": len(answers),
        "left_out": left_out,
        "unsupported": sum(map(is_unsupported, answers)) if passed else None,
        "no_statement": sum(map(is_no_statement, answers)) if passed else None,
    }


def _hallucinations(
    session: Session, evaluation: _Evaluation, audits: Sequence[Audit]
) -> dict[str, Any]:
    """What System 2 stated in one evaluation and was not shown."""
    split, manifest_hash = evaluation.split, evaluation.manifest_hash
    investigated = read_investigated(session, split, manifest_hash)
    rules = judged_rules(session, split, manifest_hash)
    fitting = [audit for audit in audits if audit.rules == rules]
    fitting.sort(key=lambda audit: audit.manifest_hash != manifest_hash)  # its own comes first
    audit = _audit_figures(session, fitting[0]) if fitting else None
    return {
        "split": split,
        "manifest_hash": manifest_hash,
        "model": evaluation.snapshot["system2"]["model"],
        "effort": evaluation.snapshot["system2"]["effort"],
        "runs": sum(arm in _WITH_SYSTEM2 for arm in evaluation.arms),
        "arms": [
            _arm(arm, [one for one in investigated if one.run.arm == arm])
            for arm in _WITH_SYSTEM2
            if arm in evaluation.arms
        ],
        "judge": _judge_figures(
            session, evaluation, investigated, passed=audit is not None and audit["passed"]
        ),
        "audit": audit,
    }


# The report


def build_quality(session: Session, *, folder: Path | None = None) -> dict[str, Any]:
    """Every figure of the report, about no single case. `folder` is where the audits are."""
    evaluations = _read_evaluations(session)
    if not evaluations:
        raise EvaluationError("there is no live call of an evaluation yet")
    audits = _read_audits(folder, evaluations)
    return {
        "latency": [_latency(session, evaluation) for evaluation in evaluations],
        "hallucinations": [_hallucinations(session, one, audits) for one in evaluations],
    }


def _times(row: Mapping[str, Any]) -> list[str]:
    """The six figures of a row in words."""
    found = []
    for name in _FIGURES:
        figure: Figure | None = row[name]
        if figure is None:
            found.append(_NO_FIGURE.get(name, "-"))
        elif figure["or_more"]:
            found.append(f"{figure['ms'] / 1000:g} s or more")
        else:
            found.append(f"{figure['ms'] / 1000:.3f} s")
    return found


def _latency_lines(entry: Mapping[str, Any]) -> list[str]:
    """The two tables of one evaluation."""
    calls = {
        f"{row['model']}, {row['purpose']}": [
            *(row[name] for name in ("calls", "cases", "at_once")),
            *_times(row),
            row["timeouts"],
            *(row["failures"][name] for name in _FAILURES),
            row["interrupted"],
            row["without_time"],
        ]
        for row in entry["calls"]
    }
    cases = {
        ARM_NAMES[row["arm"]]: [
            *(row[name] for name in ("case_runs", "cases", "at_once")),
            *_times(row),
            *(row[name] for name in ("invalid", "unfinished", "without_time")),
        ]
        for row in entry["cases"]
    }
    shared = ["Cases", "At once", *_FIGURES.values()]
    ended = ["Timed out", *_FAILURES.values(), "Interrupted", "No time saved"]
    return [
        f"## Latency in the {entry['split']} split",
        "",
        f"Manifest {entry['manifest_hash']}.",
        f"System 2: {entry['model']}, {entry['effort']} effort. Runs pooled: {entry['runs']}.",
        "",
        *markdown_table("Model and purpose", ["Calls", *shared, *ended], calls),
        *markdown_table(
            "Arm", ["Case-runs", *shared, "Invalid", "Unfinished", "No time saved"], cases
        ),
    ]


_KIND_ROWS = {
    "claim": "Claims refused by code",
    "candidate": "Candidates not listed",
    "tool_call": "Tool calls for IDs outside the case",
    "amount": "Amounts not shown",
    "date": "Dates not shown",
    "day_count": "Day counts not shown",
    "id": "IDs not shown",
    "placeholder": "Placeholders not shown",
}
_NOT_MEASURED = "not measured"


def _kind_cells(arm: Mapping[str, Any] | None, which: str) -> dict[str, object]:
    """One column of the table of what code counts."""
    names = ["Outputs with any of these", *_KIND_ROWS.values()]
    left = {
        "Case-runs without an output": arm and arm["without_output"],
        "Case-runs not measured": arm and arm["not_measured"],
    }
    if arm is None or arm["case_runs"] == arm["not_measured"]:
        return dict.fromkeys(names, _NOT_MEASURED) | left
    part = arm[which]
    kinds = {
        name: out_of(part["kinds"][kind]["unsupported"], part["kinds"][kind]["of"])
        for kind, name in _KIND_ROWS.items()
    }
    return {names[0]: out_of(part["with_any"], part["outputs"])} | kinds | left


def _interval(share: Mapping[str, Any]) -> str:
    """A share of the audit in words."""
    counts = out_of(share["count"], share["of"])
    if share["low"] is None:
        return counts
    return f"{counts} ({share['low']:.1%} to {share['high']:.1%})"


def _judge_lines(entry: Mapping[str, Any]) -> list[str]:
    """What the judge found, or why that is not shown."""
    judge, audit = entry["judge"], entry["audit"]
    if judge is None:
        return [f"Sentences judged by Jev: {_NOT_MEASURED}.", ""]
    text = f"Jev judged {judge['sentences']} sentences of {judge['proposals']} first explanations"
    text += f"; {judge['not_judged']} explanations are not judged yet"
    lines = [f"{text}, and {judge['left_out']} sentences were over the limit of a request."]
    if audit is None:
        lines.append("No audit was made of the rules by which it judged, so its rate is not shown.")
        return [*lines, ""]
    size = audit["real"] + audit["planted"]
    lines += [
        f"The audit of Jev has {audit['real']} real sentences and {audit['planted']} with a "
        f"planted mistake. A person has labelled {out_of(audit['labelled'], size)}, and Jev has "
        f"judged {out_of(audit['judged'], size)}.",
        f"Of what the person finds not supported, Jev found {_interval(audit['detected'])}. Of "
        f"the rest, it wrongly flagged {_interval(audit['false_alarms'])}. The ranges are at 95% "
        "confidence.",
    ]
    if audit["passed"]:
        lines.append(
            f"By Jev's answers, {out_of(judge['unsupported'], judge['sentences'])} sentences are "
            f"not supported, and {judge['no_statement']} state no fact."
        )
    else:
        lines.append(
            "Jev's own rate is not shown. For that, every sentence needs a label and an answer, "
            f"and Jev must surely find at least {LEAST_SHARE:.0%} of the wrong sentences and leave "
            f"at least {LEAST_SHARE:.0%} of the others alone."
        )
    return [*lines, ""]


def _hallucination_lines(entry: Mapping[str, Any]) -> list[str]:
    """The table and the judge of one evaluation."""
    arms = {arm["arm"]: arm for arm in entry["arms"]}
    columns = {
        f"{ARM_NAMES[name]}, {which}": _kind_cells(arms.get(name), which)
        for name in _WITH_SYSTEM2
        for which in ("first", "final")
    }
    rows = {
        name: [cells[name] for cells in columns.values()] for name in next(iter(columns.values()))
    }
    return [
        f"## Hallucinations in the {entry['split']} split",
        "",
        f"Manifest {entry['manifest_hash']}.",
        f"System 2: {entry['model']}, {entry['effort']} effort. Runs pooled: {entry['runs']}.",
        "",
        *markdown_table("Not supported by what was shown", columns, rows),
        *_judge_lines(entry),
    ]


_ABOUT_HALLUCINATIONS = (
    "A hallucination is a statement of System 2 that the evidence shown to it does not support. It "
    "is not the same as a wrong choice. Code counts them in the first and the final output of each "
    "case-run. It cannot see everything: a shown amount that is tied to the wrong record passes, "
    "and so does an invented one that matches a sum or a difference of up to three shown amounts "
    "by chance. Some forms are not read, such as 03/14/2026 or fifty euros. And it can count what "
    "is right: a sum that is rounded to the euro."
)


def to_markdown(quality: Mapping[str, Any]) -> str:
    """The report for people, in plain ASCII."""
    lines = [
        "# Quality of the evaluations",
        "",
        "The time of a call is that of its request alone. A timeout ranks as the slowest and is "
        "shown as the limit or more, even if it was given up earlier. The time of a case-run is "
        "the sum of its calls, without the waits between them. Invalid case-runs are counted but "
        "not ranked. Questions about the notes only are shown once an arm has run their case.",
        "",
        "Percentiles are by nearest rank: p95 needs 20 calls and p99 needs 100. An upper bound "
        "needs 59 and 299. It is at 95% confidence if the calls are independent, and less sure if "
        "repeats of a case are pooled.",
        "",
    ]
    for entry in quality["latency"]:
        lines += _latency_lines(entry)
    for entry in quality.get("hallucinations", ()):
        head, *rest = _hallucination_lines(entry)
        lines += [head, "", _ABOUT_HALLUCINATIONS, *rest]
    return "\n".join(lines).rstrip("\n") + "\n"
