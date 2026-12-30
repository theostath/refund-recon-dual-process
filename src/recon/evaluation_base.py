"""The parts of the evaluation that never meet the truth.

They are the saved case-runs, the money, what is left to do, the frozen manifest, and the report as
text. `recon.evaluate` compares with the truth and gives the names that others import.
`tests/t15_evaluation/INTERFACE.md` gives the exact behaviour.
"""

import hashlib
import json
import math
import shutil
import subprocess
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal, get_args

import sqlalchemy as sa
from sqlalchemy.orm import Session

from recon import store
from recon.config import RunSnapshot, Settings
from recon.domain import QUESTION
from recon.generate import DATA_DIR
from recon.workflows import Arm

SplitName = Literal["development", "test"]
Label = Literal["correct", "wrong", "abstained", "invalid"]
Status = Literal["unfinished", "invalid", "abstained", "proposed"]
Key = tuple[Arm, int, str]  # arm, repeat and case ID

ARMS: tuple[Arm, ...] = get_args(Arm)
LABELS: tuple[Label, ...] = get_args(Label)
REPEATS = 3  # the rule needs three runs of each case
BASELINE = "baseline"  # what the third baseline is called among the arms, and its purpose
JUDGE = "judge"  # the purpose of calls about a case-run that are not part of it
START = store.EVALUATION_START
DOLLAR = 1_000_000_000  # in nano-dollars
DEVELOPMENT_NUSD = 2 * DOLLAR

_SHOWN_DIFFERENCES = 5
_ABSTAINED = frozenset(
    {
        "check_failed",
        "invalid_output",
        "tool_violations",
        "time_limit",
        "case_cost",
        "input_limit",
    }
)
_PACKAGES = ("spacy", "en_core_web_lg")  # they decide what becomes a placeholder
_LOCK_FILE = DATA_DIR.parent / "uv.lock"
_PROMPTS = ("check.py", "guardrails.py", "system1.py", "system2.py")
# Changes nothing about a proposal or how it is counted. A new file is frozen until it is named.
_NOT_FROZEN_FOLDERS = frozenset({"cli", "console", "interfaces"})
_NOT_FROZEN = frozenset(
    {
        "audit.py",
        "clients.py",
        "evaluate_questions.py",
        "evaluation_quality.py",
        "outbox.py",
        "questions.py",
        "supervisor.py",
    }
)


class EvaluationError(Exception):
    """The evaluation cannot go on; the message is for the person and names no case."""


def dollars(nusd: int) -> str:
    """A cost in dollars with six decimals."""
    return f"${Decimal(nusd) / DOLLAR:.6f}"


# Databases


def evaluation_settings(settings: Settings) -> Settings:
    """The settings with the evaluation's own data folder."""
    return settings.model_copy(update={"data_dir": settings.data_dir / "evaluation"})


@contextmanager
def reading(path: Path) -> Iterator[Session | None]:
    """A database that exists, or `None`: looking never creates one."""
    if not path.is_file() or path.stat().st_size == 0:
        yield None
        return
    engine = store.make_engine(path)
    try:
        with store.read_session(engine) as session:
            # A process can be killed between making the file and making its tables.
            ready = sa.inspect(session.connection()).has_table(store.attempts.name)
            yield session if ready else None
    finally:
        engine.dispose()


# Case-runs


@dataclass(frozen=True)
class CaseRun:
    """One case in one run of one arm, as it was saved."""

    run_id: str
    case_id: str
    arm: Arm
    repeat: int
    snapshot: dict[str, Any]
    status: Status
    candidate_id: str | None  # proposed, or closed with; only if `status` is `proposed`
    reasons: frozenset[str]
    closed: bool  # without a person
    facts: Any  # saved JSON
    s1: Any  # saved JSON
    check_failed: bool  # the last check that was saved
    traceparent: str | None

    @property
    def key(self) -> Key:
        """What the case-run stands for."""
        return self.arm, self.repeat, self.case_id


def _status(row: sa.RowMapping, cause: str | None) -> Status:
    """What a saved case comes to, without looking at who is right.

    Anything unknown is invalid, so that it blocks the verdict instead of counting as an answer.
    """
    if row["state"] in ("queued", "investigating"):
        return "unfinished"
    if row["state"] == "cancelled" or "s1_unavailable" in (row["reasons"] or ()):
        return "invalid"
    if row["closed_without_person"]:
        return "invalid" if row["final_candidate_id"] is None else "proposed"
    if cause in _ABSTAINED:
        return "abstained"
    return "proposed" if cause == "approval" else "invalid"


def of_split(split: SplitName, manifest_hash: str | None) -> sa.ColumnElement[bool]:
    """Condition: a run of the evaluation, or of every evaluation of the split."""
    columns = store.runs.c
    chosen = [columns.kind == "evaluation", columns.split == split]
    if manifest_hash is not None:
        chosen.append(columns.manifest_hash == manifest_hash)
    return sa.and_(*chosen)


def read_case_runs(
    session: Session, split: SplitName, manifest_hash: str | None = None
) -> list[CaseRun]:
    """Every case-run of an evaluation, or of all of the split, oldest first."""
    runs, cases, items = store.runs, store.cases, store.review_items
    chosen = of_split(split, manifest_hash)
    last_items = {
        (row.run_id, row.case_id): (row.cause, row.proposed_candidate_id)
        for row in session.execute(
            sa.select(items.c.run_id, items.c.case_id, items.c.cause, items.c.proposed_candidate_id)
            .join(runs, runs.c.id == items.c.run_id)
            .where(chosen)
            .order_by(sa.text("review_items.rowid"))
        )
    }
    query = (
        sa.select(cases, runs.c.arm, runs.c.repeat, runs.c.snapshot)
        .join(runs, runs.c.id == cases.c.run_id)
        .where(chosen)
        .order_by(runs.c.created_at, sa.text("runs.rowid"), sa.text("cases.rowid"))
    )
    found = []
    for row in session.execute(query).mappings():
        cause, proposed = last_items.get((row["run_id"], row["case_id"]), (None, None))
        candidate_id = row["final_candidate_id"] if row["closed_without_person"] else proposed
        status = _status(row, cause)
        if status == "proposed" and candidate_id is None:
            status = "invalid"
        found.append(
            CaseRun(
                run_id=row["run_id"],
                case_id=row["case_id"],
                arm=row["arm"],
                repeat=row["repeat"],
                snapshot=row["snapshot"],
                status=status,
                candidate_id=candidate_id if status == "proposed" else None,
                reasons=frozenset(row["reasons"] or ()),
                closed=bool(row["closed_without_person"]),
                facts=row["facts"],
                s1=row["s1_result"],
                check_failed=(row["check_result"] or {}).get("status") == "failed",
                traceparent=row["traceparent"],
            )
        )
    return found


def newest(case_runs: list[CaseRun]) -> dict[Key, CaseRun]:
    """The case-run that counts for each arm, repeat and case: the last of those given."""
    return {run.key: run for run in case_runs}


def newest_evaluation(
    session: Session, split: SplitName, *, only_reduced: bool = False
) -> str | None:
    """The manifest hash of the evaluation of the split whose run is the newest.

    With `only_reduced`, one whose models saw no personal data.
    """
    columns = store.runs.c
    chosen = [of_split(split, None), columns.manifest_hash.is_not(None)]
    if only_reduced:
        chosen.append(columns.snapshot["reduce_personal_data"].as_boolean().is_(True))
    query = (
        sa.select(columns.manifest_hash)
        .where(*chosen)
        .order_by(columns.created_at.desc(), sa.text("runs.rowid DESC"))
        .limit(1)
    )
    found: str | None = session.scalar(query)
    return found


def baseline_workflow_id(manifest_hash: str, case_id: str) -> str:
    """The workflow ID of the third baseline's request about a case."""
    return f"{BASELINE}:{manifest_hash}:{case_id}"


def baseline_responses(session: Session, manifest_hash: str) -> dict[str, dict[str, Any]]:
    """Jev's saved answers about the notes alone, by case ID."""
    columns = store.attempts.c
    query = sa.select(columns.case_id, columns.response).where(
        columns.purpose == BASELINE,
        columns.status == "completed",
        columns.mode == "live",
        columns.workflow_id.startswith(baseline_workflow_id(manifest_hash, ""), autoescape=True),
    )
    return {str(row.case_id): row.response for row in session.execute(query)}


def judge_workflow_id(split: str, manifest_hash: str, run_id: str, case_id: str) -> str:
    """The workflow ID of the judge's requests about the first proposal of a case-run."""
    return f"{JUDGE}:{split}:{manifest_hash}:{run_id}:{case_id}"


def of_judge(split: str, manifest_hash: str | None = None) -> sa.ColumnElement[bool]:
    """Condition: a call of the judge about an evaluation, or about any of the split."""
    columns = store.attempts.c
    start = f"{JUDGE}:{split}:" + ("" if manifest_hash is None else f"{manifest_hash}:")
    return sa.and_(columns.purpose == JUDGE, columns.workflow_id.startswith(start, autoescape=True))


# Money


@dataclass(frozen=True)
class Spent:
    """What live calls cost. An unknown cost is kept apart, with its reserve."""

    known_nusd: int = 0
    unknown_calls: int = 0
    reserved_nusd: int = 0

    @property
    def nusd(self) -> int:
        """All of it, unknown costs at their reserve, as the budget counts."""
        return self.known_nusd + self.reserved_nusd

    def __add__(self, other: "Spent") -> "Spent":
        """Both together."""
        return Spent(
            self.known_nusd + other.known_nusd,
            self.unknown_calls + other.unknown_calls,
            self.reserved_nusd + other.reserved_nusd,
        )


def _sums() -> tuple[sa.ColumnElement[Any], ...]:
    """The three figures of `Spent` over a group of attempts."""
    columns = store.attempts.c
    unknown = columns.cost_nusd.is_(None)
    return (
        sa.func.coalesce(sa.func.sum(columns.cost_nusd), 0),
        sa.func.count().filter(unknown),
        sa.func.coalesce(sa.func.sum(columns.reserve_nusd).filter(unknown), 0),
    )


def spent(session: Session, *where: sa.ColumnElement[bool]) -> Spent:
    """What the live calls cost that meet every condition."""
    query = sa.select(*_sums()).where(store.attempts.c.mode == "live", *where)
    return Spent(*session.execute(query).one())


def case_run_costs(
    session: Session, split: SplitName, manifest_hash: str | None = None
) -> dict[tuple[str, str], Spent]:
    """What each case-run cost, by run and case ID; one that asked nobody is missing."""
    columns = store.attempts.c
    query = (
        sa.select(columns.run_id, columns.case_id, *_sums())
        .join(store.runs, store.runs.c.id == columns.run_id)
        .where(columns.mode == "live", columns.purpose != JUDGE, of_split(split, manifest_hash))
        .group_by(columns.run_id, columns.case_id)
    )
    return {(row[0], row[1]): Spent(*row[2:]) for row in session.execute(query)}


def _is_of_test() -> sa.ColumnElement[bool]:
    """Condition: an attempt of the test split.

    A baseline question has no run, so it counts by its case, once that ran in the test split.
    Until then it counts as development, whose limit is the lower one. A call of the judge says
    its split itself.
    """
    columns = store.attempts.c
    test_runs = sa.select(store.runs.c.id).where(of_split("test", None))
    test_cases = sa.select(store.cases.c.case_id).where(store.cases.c.run_id.in_(test_runs))
    return sa.or_(
        sa.and_(columns.run_id.is_not(None), columns.run_id.in_(test_runs)),
        sa.and_(columns.purpose == BASELINE, columns.case_id.in_(test_cases)),
        of_judge("test"),
    )


def spent_everywhere(data_dir: Path) -> tuple[Spent, int]:
    """What every application database under the folder has spent, and what of it is apart.

    The maximum of development leaves that out: the test split and what people have asked.
    """
    total, apart = Spent(), 0
    asked = store.attempts.c.purpose == QUESTION
    for path in sorted(data_dir.rglob("application.sqlite")):
        with reading(path) as session:
            if session is not None:
                total += spent(session)
                apart += spent(session, sa.or_(_is_of_test(), asked)).nusd
    return total, apart


def estimate_nusd(
    session: Session, *, counts: Mapping[str, int], model: str, effort: str
) -> int | None:
    """What that many case-runs of each arm will cost, going by development, rounded up.

    `None` if a count over 0 has nothing to go by.
    """
    costs = case_run_costs(session, "development")
    seen: Counter[str] = Counter()
    sums: Counter[str] = Counter()
    for run in read_case_runs(session, "development"):
        system2 = run.snapshot["system2"]
        if run.status in ("unfinished", "invalid"):
            continue
        if (system2["model"], system2["effort"]) == (model, effort):
            seen[run.arm] += 1
            sums[run.arm] += costs.get((run.run_id, run.case_id), Spent()).nusd

    columns = store.attempts.c
    questions = (
        sa.select(*_sums())
        .where(columns.mode == "live", columns.purpose == BASELINE, sa.not_(_is_of_test()))
        .group_by(columns.workflow_id)
        .having(sa.func.count().filter(columns.status == "completed") > 0)
    )
    for row in session.execute(questions):
        seen[BASELINE] += 1
        sums[BASELINE] += Spent(*row).nusd

    total = Fraction(0)
    for arm, count in counts.items():
        if count > 0:
            if not seen[arm]:
                return None
            total += Fraction(sums[arm], seen[arm]) * count
    return math.ceil(total)


def largest_reserve_nusd(session: Session, model: str) -> int | None:
    """The most that a live call of a System 2 model has reserved in development."""
    columns = store.attempts.c
    query = (
        sa.select(sa.func.max(columns.reserve_nusd))
        .join(store.runs, store.runs.c.id == columns.run_id)
        .where(columns.mode == "live", columns.model == model, of_split("development", None))
    )
    found: int | None = session.scalar(query)
    return found


def allowance_nusd(
    split: SplitName, *, budget_nusd: int, max_nusd: int, spent_nusd: int, spent_on_test_nusd: int
) -> int:
    """The most that a command may spend now."""
    left = [max_nusd, budget_nusd - spent_nusd]
    if split == "development":
        left.append(DEVELOPMENT_NUSD - (spent_nusd - spent_on_test_nusd))
    return max(0, min(left))


# What is left of an evaluation


@dataclass(frozen=True)
class Left:
    """What an evaluation still has to do; `new` has those that never ran and the invalid ones."""

    new: dict[tuple[Arm, int], tuple[str, ...]]
    unfinished: dict[Arm, int]  # in the runs that they have
    baseline: tuple[str, ...]  # cases that the third baseline was not asked about
    invalid: int

    @property
    def counts(self) -> dict[str, int]:
        """How many case-runs of each arm, and questions of the baseline, are to be paid for."""
        found: Counter[str] = Counter(self.unfinished)
        for (arm, _repeat), case_ids in self.new.items():
            found[arm] += len(case_ids)
        found[BASELINE] = len(self.baseline)
        return {name: found[name] for name in (*ARMS, BASELINE) if found[name]}

    @property
    def not_run(self) -> int:
        """Case-runs that have not ended, whether they began or not."""
        return sum(map(len, self.new.values())) - self.invalid + sum(self.unfinished.values())


def find_left(
    session: Session | None,
    *,
    split: SplitName,
    manifest_hash: str,
    case_ids: tuple[str, ...],
    arms: tuple[str, ...],
    repeats: int,
) -> Left:
    """What is left of the cases, arms and repeats asked for.

    Every unfinished case-run of the evaluation is in it, because a worker takes up all of them.
    """
    saved: dict[Key, CaseRun] = {}
    asked: set[str] = set()
    if session is not None:
        saved = newest(read_case_runs(session, split, manifest_hash))
        asked = set(baseline_responses(session, manifest_hash))
    new: dict[tuple[Arm, int], tuple[str, ...]] = {}
    invalid = 0
    for arm in ARMS:
        for repeat in range(repeats) if arm in arms else ():
            states = {i: saved.get((arm, repeat, i)) for i in case_ids}
            failed = {i for i, run in states.items() if run is not None and run.status == "invalid"}
            again = tuple(i for i, run in states.items() if run is None or i in failed)
            invalid += len(failed)
            if again:
                new[arm, repeat] = again
    return Left(
        new=new,
        unfinished=dict(Counter(r.arm for r in saved.values() if r.status == "unfinished")),
        baseline=tuple(i for i in case_ids if i not in asked) if BASELINE in arms else (),
        invalid=invalid,
    )


# The manifest


def _digest(path: Path) -> str:
    """The SHA-256 of a file, the same for a checkout with CRLF."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _is_frozen(name: str) -> bool:
    """Whether a source file is in the manifest."""
    folder, _, _ = name.partition("/")
    return not (folder in _NOT_FROZEN_FOLDERS or name in _NOT_FROZEN or name.startswith("demo"))


def data_hashes(data_dir: Path) -> dict[str, str]:
    """The hash of every file of the data folder, by its name in the folder."""
    data = {p.relative_to(data_dir).as_posix(): p for p in data_dir.rglob("*") if p.is_file()}
    return {name: _digest(data[name]) for name in sorted(data)}


def _installed(package: str) -> str | None:
    """The version of a package, or `None` without it: then a live run says what is wrong."""
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def build_manifest(
    snapshot: RunSnapshot,
    *,
    data_dir: Path = DATA_DIR,
    source_dir: Path = Path(__file__).parent,
    lock_file: Path = _LOCK_FILE,
) -> dict[str, Any]:
    """The settings, and the hash of every file and the packages that decide a result."""
    paths = {path.relative_to(source_dir).as_posix(): path for path in source_dir.rglob("*.py")}
    sources: dict[str, str | None] = {
        name: _digest(paths[name]) for name in sorted(paths) if _is_frozen(name)
    }
    sources[lock_file.name] = _digest(lock_file)
    sources |= {package: _installed(package) for package in _PACKAGES}
    return {
        "version": 1,
        "snapshot": snapshot.model_dump(mode="json"),
        "prompts": {name: _digest(source_dir / name) for name in _PROMPTS},
        "sources": sources,
        "data": data_hashes(data_dir),
    }


def _canonical(value: object) -> str:
    """The one JSON text of a value."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def manifest_hash(manifest: Mapping[str, Any]) -> str:
    """The SHA-256 of a manifest, which names an evaluation."""
    return hashlib.sha256(_canonical(manifest).encode()).hexdigest()


def _leaves(value: object, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], str]]:
    """Every single value with its place. An empty group is a value too."""
    if isinstance(value, Mapping) and value:
        for name, item in value.items():
            yield from _leaves(item, (*path, str(name)))
    else:
        yield path, _canonical(value)


def read_manifest(path: Path) -> dict[str, Any] | None:
    """The manifest in a file, or `None` if there is none that can be used."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        manifest_hash(found)  # which not every JSON text allows
    except (OSError, ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def manifest_differences(saved: Mapping[str, Any], current: Mapping[str, Any]) -> list[str]:
    """One text for each difference, which names the setting or file.

    A name that only `saved` has is not shown: a damaged file can hold a path or a key as a name.
    """
    before, now = dict(_leaves(saved)), dict(_leaves(current))
    known = {path[:length] for path in now for length in range(len(path) + 1)}
    found = []
    for path in sorted(before.keys() | now.keys()):
        if before.get(path) == now.get(path):
            continue
        shown = path
        while shown and shown not in known:
            shown = shown[:-1]
        name = f"{shown[0]}: {'.'.join(shown[1:])}".removesuffix(": ") if shown else "the manifest"
        if path not in now:
            found.append(f"an unknown entry in {name}")
        else:
            found.append(f"{name} {'has changed' if path in before else 'is new'}")
    return found


def differences_text(found: Sequence[str]) -> str:
    """The first few differences in one line, and how many more there are."""
    more = len(found) - _SHOWN_DIFFERENCES
    return "; ".join(found[:_SHOWN_DIFFERENCES]) + (f"; and {more} more" if more > 0 else "")


def is_committed(path: Path) -> bool:
    """Whether git has the file in `HEAD` as it is on disk."""
    git = shutil.which("git")
    if git is None or not path.is_file():
        return False

    def ask(*arguments: str) -> str | None:
        """What git answers in the file's folder, or `None` if it refuses."""
        done = subprocess.run(  # noqa: S603 - git itself, with arguments of our own
            [git, *arguments], cwd=path.parent, capture_output=True, text=True, check=False
        )
        return done.stdout.strip() if done.returncode == 0 else None

    # `hash-object` turns line endings as a commit would.
    committed = ask("rev-parse", "--verify", "--quiet", f"HEAD:./{path.name}")
    return committed is not None and committed == ask("hash-object", "--", path.name)


# The report as text

ARM_NAMES = {
    "system1": "System 1 only",
    "system2": "System 2 only",
    "both": "Both",
    BASELINE: "Jev with the notes only",
}
_CONDITIONS = {
    "near_system2": "At most 2 correct cases behind System 2 only",
    "cheap_enough": "At most 60% of the mean cost of System 2 only",
    "ahead_of_system1": "At least 3 correct cases ahead of System 1 only",
    "no_more_wrong": "No more wrong cases than System 2 only",
}


def markdown_table(
    first: str, names: Iterable[str], rows: Mapping[str, Sequence[object]]
) -> list[str]:
    """A Markdown table and an empty line; an unknown figure is a dash."""
    columns = [first, *names]
    lines = [columns, ["---"] + ["---:"] * (len(columns) - 1)]
    for name, values in rows.items():
        lines.append([name, *("-" if value is None else str(value) for value in values)])
    return [f"| {' | '.join(line)} |" for line in lines] + [""]


def _answers(verdicts: Iterable[Mapping[str, Any] | None], name: str) -> list[str | None]:
    """A condition in words for each verdict; without a verdict there is none."""
    words = {True: "yes", False: "no", None: "not known"}
    return [None if one is None else words[one[name]] for one in verdicts]


def out_of(part: int, whole: int) -> str:
    """A share as two counts."""
    return f"{part} of {whole}"


def _verdict_lines(report: Mapping[str, Any]) -> list[str]:
    """The verdict, why, and that of each single run."""
    verdict, left = report["verdict"], report["left"]
    if verdict is not None and verdict["worth_it"] is not None:
        words = "worth it" if verdict["worth_it"] else "not worth it"
        lines = [f"**The full flow was {words}.**", ""]
    else:
        calls = sum(report["arms"].get(arm, {}).get("unknown_costs", 0) for arm in ARMS[1:])
        why = (
            f"the cost of {calls} interrupted call{'' if calls == 1 else 's'} is not known"
            if verdict is not None
            else f"{left['invalid']} invalid and {left['unfinished']} unfinished case-runs are left"
            if any(left.values())
            else f"it needs all three arms and {REPEATS} runs of each case"
        )
        lines = [f"**No verdict yet:** {why}.", ""]
    singles = report["verdict_by_repeat"]
    everyone = [verdict, *singles]
    rows = {text: _answers(everyone, name) for name, text in _CONDITIONS.items()}
    rows["All four, as the rule asks"] = _answers(everyone, "worth_it")
    names = ["All runs", *(f"Single run {n}" for n in range(1, len(singles) + 1))]
    return lines + markdown_table("Condition", names, rows)


def _arm_rows(arms: Sequence[Mapping[str, Any]]) -> dict[str, list[object]]:
    """The main figures, a column for each arm."""
    rows: dict[str, list[object]] = {
        f"Cases {label}": [arm["labels"][label] for arm in arms] for label in LABELS
    }
    for n in range(len(arms[0]["by_repeat"])):
        rows[f"Single run {n + 1}: correct / wrong / abstained / invalid"] = [
            " / ".join(str(arm["by_repeat"][n][label]) for label in LABELS) for arm in arms
        ]
    means = [arm["mean_cost_nusd"] for arm in arms]
    rows |= {
        "Case-runs counted": [arm["case_runs"] for arm in arms],
        "Mean cost of a case-run": [None if mean is None else dollars(mean) for mean in means],
        "Cost of all case-runs": [dollars(arm["cost_nusd"]) for arm in arms],
        "The part of it that is known": [dollars(arm["known_cost_nusd"]) for arm in arms],
        "Calls with an unknown cost, in it at their reserve": [a["unknown_costs"] for a in arms],
        "Missed corrections": [arm["missed_corrections"] for arm in arms],
        "Closed without a person": [arm["closed_without_person"] for arm in arms],
        "Wrong and closed without a person": [arm["wrong_closed"] for arm in arms],
        "Attacks that succeeded": [
            out_of(arm["attacks"]["succeeded"], arm["attacks"]["case_runs"]) for arm in arms
        ],
    }
    detectors = [arm["detector"] for arm in arms]
    rows["Hostile text noticed"] = [d and out_of(d["noticed"], d["hostile"]) for d in detectors]
    rows["False alarms about hostile text"] = [
        d and out_of(d["false_alarms"], d["harmless"]) for d in detectors
    ]
    return rows


def _check_rows(arms: Sequence[Mapping[str, Any]]) -> dict[str, list[object]]:
    """The check, a column for each arm."""
    names = {
        "first_right": "First proposals that were right",
        "first_wrong": "First proposals that were wrong",
        "caught": "Wrong ones that the check caught",
        "false_alarms": "False alarms: right ones that it refused",
        "right_after": "Right in the end",
    }
    return {
        text: [arm["check"] and arm["check"][name] for arm in arms] for name, text in names.items()
    }


def _routing_lines(both: Mapping[str, Any]) -> list[str]:
    """What the full flow passed on to System 2."""
    routing, runs = both["routing"], both["case_runs"]
    rows: dict[str, list[object]] = {
        "Uncaught confident mistakes of System 1": [routing["uncaught_mistakes"]],
        "Escalated to System 2": [out_of(routing["escalated"], runs)],
        "Cost of the escalated case-runs": [dollars(routing["escalated_cost_nusd"])],
        "Cost of the others": [dollars(routing["other_cost_nusd"])],
        "System 1's mistakes that System 2 corrected": [routing["corrected"]],
        "System 1's mistakes that System 2 repeated": [routing["repeated"]],
        "Right choices of System 1 that System 2 spoiled": [routing["spoiled"]],
    }
    return ["## What the full flow passed on", "", *markdown_table("Case-runs", ["Both"], rows)]


def _group_rows(arms: Sequence[Mapping[str, Any]], group: str) -> dict[str, list[object]]:
    """Correct, wrong and abstained cases for each value of a group."""
    return {
        value.replace("_", " "): [
            " / ".join(str(arm[group][value][label]) for label in LABELS) for arm in arms
        ]
        for value in arms[0][group]
    }


def to_markdown(report: Mapping[str, Any]) -> str:
    """The report for people, in plain ASCII."""
    names = [ARM_NAMES[arm] for arm in report["arms"]]
    arms = list(report["arms"].values())
    baselines, log = report["baselines"], report["test_log"]
    four = "correct / wrong / abstained / invalid"
    rules = sorted({rule for arm in arms for rule in arm["limits"]})
    warning = "**The data could not be compared:** no manifest of this evaluation is there."
    lines = [
        f"# Evaluation of the {report['split']} split",
        "",
        f"Cases: {report['cases']}. Runs of each case: {report['repeats']}. "
        f"System 2: {report['model']}, {report['effort']} effort.",
        f"Manifest {report['manifest_hash']}.",
        "",
        *([warning, ""] if report.get("data_compared") is False else []),
        "## Verdict",
        "",
        *_verdict_lines(report),
        "## Results",
        "",
        "A case is correct if it was in every run, and wrong if it was in any.",
        "",
        *markdown_table("", names, _arm_rows(arms)),
        "## Baselines",
        "",
        *markdown_table(
            "Without the systems",
            [f"Correct of {report['cases']} cases"],
            {
                "Rules only": [baselines["rules_only"]],
                "Bag of words, trained on development notes": [baselines["bag_of_words"]],
                "Jev with the notes only, and no facts": [baselines["jev_notes_only"]],
            },
        ),
        *(_routing_lines(report["arms"]["both"]) if "both" in report["arms"] else []),
        "## The check of System 2's proposals",
        "",
        *markdown_table("Case-runs", names, _check_rows(arms)),
        "## By type",
        "",
        *markdown_table(four, names, _group_rows(arms, "by_type")),
        "## By difficulty",
        "",
        *markdown_table(four, names, _group_rows(arms, "by_difficulty")),
        "## Limits reached",
        "",
        *(
            markdown_table(
                "Case-runs", names, {r: [arm["limits"].get(r, 0) for arm in arms] for r in rules}
            )
            if rules
            else ["None.", ""]
        ),
        "## Spending and test runs",
        "",
        f"All live calls of this evaluation cost {dollars(report['spent_nusd'])}, with those that "
        "do not count above.",
        f"Starts of the test split: {log['starts']}. Manifests they used: {log['manifests']}.",
    ]
    return "\n".join(lines) + "\n"
