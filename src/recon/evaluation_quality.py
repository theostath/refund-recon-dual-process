"""The quality report over every evaluation: so far, how long calls and cases took.

It only reads what was measured, so the manifest does not freeze it.
`tests/p3_quality/INTERFACE.md` gives the exact behaviour.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import accumulate
from typing import Any, TypedDict

import sqlalchemy as sa
from sqlalchemy.orm import Session

from recon import store
from recon.evaluation_base import (
    ARM_NAMES,
    ARMS,
    BASELINE,
    CaseRun,
    EvaluationError,
    SplitName,
    _table,
    baseline_workflow_id,
    read_case_runs,
)

JUDGE = "judge"  # the purpose of calls about a case-run that are not part of it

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
    in_test = {
        baseline_workflow_id(of_run[row.run_id].manifest_hash, row.case_id)
        for row in session.execute(sa.select(cases.run_id, cases.case_id))
        if row.run_id in of_run and of_run[row.run_id].split == "test"
    }
    for call in _read_calls(session):
        evaluation = of_run.get(call.run_id)
        if call.run_id is None and call.purpose == BASELINE:
            split = "test" if call.workflow_id in in_test else "development"
            manifest_hash = call.workflow_id.split(":")[1]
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


# The report


def build_quality(session: Session) -> dict[str, Any]:
    """Every figure of the report, about no single case."""
    evaluations = _read_evaluations(session)
    if not evaluations:
        raise EvaluationError("there is no live call of an evaluation yet")
    return {"latency": [_latency(session, evaluation) for evaluation in evaluations]}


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
        *_table("Model and purpose", ["Calls", *shared, *ended], calls),
        *_table("Arm", ["Case-runs", *shared, "Invalid", "Unfinished", "No time saved"], cases),
    ]


def to_markdown(quality: Mapping[str, Any]) -> str:
    """The report for people, in plain ASCII."""
    lines = [
        "# Quality of the evaluations",
        "",
        "The time of a call is that of its request alone, and a call that was given up ranks as "
        "the slowest. The time of a case-run is the sum of its calls, without the waits between "
        "them. Percentiles are by nearest rank: p95 needs 20 calls and p99 needs 100. An upper "
        "bound is at 95% confidence, and needs 59 and 299.",
        "",
    ]
    for entry in quality["latency"]:
        lines += _latency_lines(entry)
    return "\n".join(lines).rstrip("\n") + "\n"
