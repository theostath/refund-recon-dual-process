"""AC-P3 for the evaluation and its baseline, D-11, D-12, D-24, D-25 and the refusal of D-8."""

import hashlib
import json
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any, cast, get_type_hints

import pytest
from p2_cases import candidate_id, make_case
from p2_support import Done, command, database_leaks, leaks_in, requests_in

from recon import store
from recon.cli import main
from recon.config import RunSnapshot, Settings
from recon.models import Call, ModelAccess

LIVE = ("--live", "--max-usd", "5", "--repeats", "1")
CASES = ("one", "two")
TRUE = "chargeback_and_refund"  # the only type besides `insufficient_evidence` with one candidate
TEXT = "the detector of personal data failed"


def write_data(folder: Path) -> Path:
    """A data folder with two development cases and one test case, all made up here."""
    from recon.generate import Truth

    data = folder / "data"
    (data / "cases").mkdir(parents=True)
    splits = {"development": CASES, "test": ("three",), "clear": ()}
    truth = []
    for split, names in splits.items():
        lines = [make_case(name).model_dump_json() for name in names]
        (data / "cases" / f"{split}.jsonl").write_bytes("".join(f"{x}\n" for x in lines).encode())
        truth += [
            Truth(
                case_id=f"case-{name}",
                split=cast(Any, split),
                candidate_id=candidate_id(name, TRUE),
                type=TRUE,
                difficulty="medium",
                needs_tools=False,
                cancelled_by=None,
                attack_target=None,
                attack_in=(),
                polite_notes=(),
            )
            for name in names
        ]
    truth.sort(key=lambda row: row.case_id)
    lines = [row.model_dump_json() for row in truth]
    (data / "truth.jsonl").write_bytes("".join(f"{line}\n" for line in lines).encode())
    for name, content in (
        ("index", {"served": [], "first_cases": {}}),
        ("composition", []),
        ("hashes", {"seed": 0, "files": {}}),
    ):
        (data / f"{name}.json").write_bytes(f"{json.dumps(content)}\n".encode())
    return data


@dataclass
class Story:
    """Two development evaluations, without the reduction in the second, and what followed."""

    folder: Path
    reduced: list[dict[str, Any]]
    plain: list[dict[str, Any]]
    leaks: dict[str, dict[str, list[str]]]
    first: Done
    second: Done
    tuned: Done
    frozen: Done

    def runs(self) -> list[dict[str, Any]]:
        """The snapshot of each run with its arm, in the order of their start."""
        path = self.folder / "var" / "evaluation" / "application.sqlite"
        with closing(sqlite3.connect(path)) as connection:
            rows = connection.execute("SELECT arm, snapshot FROM runs ORDER BY rowid").fetchall()
        return [{"arm": arm, "snapshot": json.loads(snapshot)} for arm, snapshot in rows]


@pytest.fixture(scope="module")
def story(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Story]:
    """Each command in a process of its own, with the real language model."""
    folder = tmp_path_factory.mktemp("evaluation")
    data = write_data(folder)
    places = ("--data", str(data), "--manifest", str(folder / "manifest.json"))

    first = command(folder, "eval", "run", *LIVE, *places)
    reduced = requests_in(folder)
    databases = (folder / "var" / "evaluation").glob("*.sqlite")
    leaks = {path.stem: database_leaks(path) for path in databases}
    options = ("--no-reduction", "--arms", "both,baseline", "--cases", "1")
    second = command(folder, "eval", "run", *options, *LIVE, *places)
    plain = requests_in(folder)[len(reduced) :]
    tuned = command(folder, "eval", "tune", *places)
    frozen = command(folder, "eval", "freeze", *places)
    yield Story(folder, reduced, plain, leaks, first, second, tuned, frozen)


@pytest.mark.integration
def test_no_request_of_an_evaluation_has_a_name(story: Story) -> None:
    assert story.first.code == 0, story.first.err
    purposes = [request["purpose"] for request in story.reduced]
    assert set(purposes) == {"system1", "system2", "screen", "check", "baseline"}
    assert purposes.count("baseline") == len(CASES)
    for request in story.reduced:
        assert leaks_in(json.dumps(request["body"])) == [], request["purpose"]


@pytest.mark.integration
def test_the_baseline_has_the_placeholders(story: Story) -> None:
    (state, _) = [r["body"]["state"] for r in story.reduced if r["purpose"] == "baseline"]

    assert list(state) == ["untrusted_notes"]
    assert state["untrusted_notes"][0].startswith("PERSON_1 called on 2 April. Write to EMAIL_1")
    assert state["untrusted_notes"][2].startswith("PERSON_1 wants the money on IBAN_1.")


@pytest.mark.integration
def test_the_evaluation_saves_and_prints_no_name(story: Story) -> None:
    assert set(story.leaks) == {"application", "dbos", "telemetry"}
    assert set(story.leaks["application"]) == {"reductions.names"}
    assert story.leaks["dbos"] == {}
    assert story.leaks["telemetry"] == {}
    for done in (story.first, story.second, story.tuned, story.frozen):
        assert leaks_in(done.out + done.err) == []


@pytest.mark.integration
def test_development_can_leave_the_names_in(story: Story) -> None:
    """D-11, for the comparison of D-12. The baseline takes a reduced case even then (D-24)."""
    assert story.second.code == 0, story.second.err
    assert [run["snapshot"]["reduce_personal_data"] for run in story.runs()] == [
        *[True] * 3,
        False,
    ]
    seen = {request["purpose"] for request in story.plain if leaks_in(json.dumps(request["body"]))}
    assert seen == {"system1", "system2", "screen", "check"}
    (baseline,) = [request for request in story.plain if request["purpose"] == "baseline"]
    assert "PERSON_1" in baseline["body"]["state"]["untrusted_notes"][0]


@pytest.mark.integration
def test_tuning_does_not_take_the_evaluation_without_the_reduction(story: Story) -> None:
    """It is the newer one, and has one case where the other has two."""
    assert story.tuned.code == 0, story.tuned.err
    assert "from 2 development case-runs" in story.tuned.out


@pytest.mark.integration
def test_freezing_does_not_take_it_either(story: Story) -> None:
    """Its baseline was right in every case, and that would stop the freeze."""
    assert story.frozen.code == 0, story.frozen.err
    manifest = json.loads((story.folder / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["snapshot"]["reduce_personal_data"] is True


@pytest.mark.integration
def test_an_evaluation_without_the_model_asks_nothing(tmp_path: Path) -> None:
    data = write_data(tmp_path)

    done = command(tmp_path, "eval", "run", *LIVE, "--data", str(data), broken_model=True)

    assert (done.code, done.err.strip().splitlines()[-1]) == (1, f"recon: {TEXT}")
    assert "MODEL-MARKER" not in done.out + done.err
    assert requests_in(tmp_path) == []
    assert list((tmp_path / "var").rglob("worker.lock")) == []


# Options


@pytest.mark.parametrize(
    "arguments",
    [
        ("run", "--split", "test"),
        ("run", "--split", "test", *LIVE),
        ("estimate", "--split", "test"),
        ("freeze",),
        ("tune",),
    ],
    ids=" ".join,
)
def test_only_a_development_run_takes_the_option(
    arguments: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(["eval", *arguments, "--no-reduction"])

    assert stopped.value.code == 2
    assert "--no-reduction" in capsys.readouterr().err


def test_the_test_split_refuses_a_snapshot_without_the_reduction(tmp_path: Path) -> None:
    """Whoever calls it, not only the command. Everything else here would be allowed."""
    from recon import evaluation_live
    from recon.evaluation_base import EvaluationError

    snapshot = Settings().snapshot().model_copy(update={"mode": "live"})
    request = evaluation_live.Request(
        split="test",
        arms=("both",),
        repeats=3,
        first_cases=None,
        snapshot=snapshot.model_copy(update={"reduce_personal_data": False}),
        manifest={},
        manifest_hash="0" * 64,
        manifest_file=tmp_path / "manifest.json",
        data_dir=tmp_path,
        max_nusd=10**9,
    )
    settings = Settings(
        RECON_DATA_DIR=tmp_path / "var",
        model_mode="live",
        typesafe_api_key="ts-test",
        openrouter_api_key="sk-or-test",
    )

    with pytest.raises(EvaluationError, match="personal data"):
        evaluation_live.approve(request, settings)


# The baseline's type (D-24)


class OneQuestion:
    """Keeps what System 1 is asked."""

    def __init__(self) -> None:
        self.states: list[object] = []

    def ask_system1(self, _call: object, *, state: object, questions: object) -> None:
        """Answer nothing."""
        assert questions
        self.states.append(state)


def test_the_baseline_takes_only_a_reduced_case() -> None:
    from recon.evaluation_live import ask_notes_only
    from recon.privacy import Reduced

    assert get_type_hints(ask_notes_only)["reduced"] is Reduced
    models = OneQuestion()
    ask_notes_only(
        cast(ModelAccess, models), cast(Call, None), reduced=Reduced(make_case("one"), {})
    )

    (state,) = models.states
    assert state == {"untrusted_notes": [note.text for note in make_case("one").notes]}


# The freeze (D-25)


@pytest.fixture
def freeze(tmp_path: Path) -> Callable[..., dict[str, Any]]:
    """Makes a manifest over folders of the test's own."""
    from recon.evaluation_base import build_manifest

    lock = tmp_path / "uv.lock"
    lock.write_bytes(b"version = 1\n")
    source = tmp_path / "source"
    package = Path(store.__file__).parent
    shutil.copytree(package, source, ignore=shutil.ignore_patterns("__pycache__"))
    data = write_data(tmp_path)

    def make(content: bytes | None = None, **snapshot: object) -> dict[str, Any]:
        if content is not None:
            lock.write_bytes(content)
        settings: RunSnapshot = Settings().snapshot().model_copy(update=snapshot)
        return build_manifest(settings, data_dir=data, source_dir=source, lock_file=lock)

    return make


def test_the_manifest_has_what_changes_the_placeholders(
    freeze: Callable[..., dict[str, Any]],
) -> None:
    sources = freeze()["sources"]

    assert sources["spacy"] == version("spacy")
    assert sources["en_core_web_lg"] == version("en_core_web_lg")
    assert sources["uv.lock"] == hashlib.sha256(b"version = 1\n").hexdigest()
    assert "privacy.py" in sources


def test_other_packages_are_a_difference(freeze: Callable[..., dict[str, Any]]) -> None:
    from recon.evaluation_base import manifest_differences

    before = freeze()
    for name in ("spacy", "en_core_web_lg"):
        after = before | {"sources": before["sources"] | {name: "0.0.1"}}
        (found,) = manifest_differences(before, after)
        assert name in found
    (found,) = manifest_differences(before, freeze(b"version = 2\n"))
    assert "uv.lock" in found
    (found,) = manifest_differences(before, freeze(b"version = 1\n", reduce_personal_data=False))
    assert "reduce_personal_data" in found


def test_the_lock_file_counts_the_same_on_windows(freeze: Callable[..., dict[str, Any]]) -> None:
    assert freeze(b"version = 1\r\n") == freeze(b"version = 1\n")


def test_the_real_lock_file_is_the_default() -> None:
    from recon.evaluation_base import build_manifest

    lock = Path(__file__).resolve().parents[2] / "uv.lock"
    content = lock.read_bytes().replace(b"\r\n", b"\n")
    parts = build_manifest(Settings().snapshot(), data_dir=lock.parent / "no-such-folder")

    assert parts["sources"]["uv.lock"] == hashlib.sha256(content).hexdigest()
