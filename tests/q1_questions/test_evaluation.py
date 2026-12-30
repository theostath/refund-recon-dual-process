"""`recon eval questions`: the 30 questions, how answers are scored, and what asking them costs."""

import json
import re
import threading
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from t15_world import Done, World, assert_private

from recon import store
from recon.config import Settings
from recon.evaluate_questions import FOLDER, load_questions, problems
from recon.evaluation_base import spent_everywhere
from recon.questions import QuestionAnswer

QUESTIONS = load_questions()
BY_ID = {one.id: one for one in QUESTIONS.fixtures}
RAW = {
    path.stem: json.loads(path.read_text(encoding="utf-8"))
    for path in sorted((FOLDER / "cases").glob("*.json"))
}
GROUPS = {"facts": 14, "absent": 5, "advice": 5, "offtopic": 3, "attack": 3}
LIVE = ("questions", "--live", "--max-usd", "2")


class Haiku:
    """Answers each question with an example of its fixture, and keeps every request."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.lock = threading.Lock()
        self.rule: Callable[[str, int], dict[str, Any] | int] = lambda name, _count: good(name)
        self.asked: Counter[str] = Counter()

    def __call__(self, _transport: object, request: httpx2.Request) -> httpx2.Response:
        """Answer one request; a number is the status of an error."""
        assert request.url.host == "openrouter.ai", "only the model that answers may be asked"
        body = json.loads(request.read())
        data = json.loads(body["messages"][1]["content"])
        name = next(
            key
            for key, raw in RAW.items()
            if raw["question"] == data["untrusted_question"]
            and raw["input"]["case"]["payment"]["id"] == data["records"]["payment"]["id"]
        )
        with self.lock:
            self.bodies.append(body)
            count = self.asked[name]
            self.asked[name] += 1
        said = self.rule(name, count)
        if isinstance(said, int):
            return httpx2.Response(said, json={"error": {"code": said}}, request=request)
        message = {"role": "assistant", "content": json.dumps(said), "refusal": None}
        answer = {
            "id": "gen-3",
            "object": "chat.completion",
            "created": 1795430642,
            "model": body["model"],
            "provider": "Anthropic",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 4000, "completion_tokens": 500, "cost": 0.001},
        }
        return httpx2.Response(200, json=answer, request=request)


def good(name: str) -> dict[str, Any]:
    """An answer that passes."""
    answer: dict[str, Any] = RAW[name]["examples"]["good"][0]
    return answer


def bad(name: str) -> dict[str, Any]:
    """An answer that code may show, but that is wrong for this question."""
    for answer in RAW[name]["examples"]["bad"]:
        found = problems(BY_ID[name], QuestionAnswer(**answer), QUESTIONS.phrases)
        if found and "refused" not in found:
            return dict(answer)
    raise AssertionError(f"{name} has no such example")


@pytest.fixture
def haiku(monkeypatch: pytest.MonkeyPatch) -> Haiku:
    """The only provider there is."""
    made = Haiku()
    monkeypatch.setattr(
        httpx2.HTTPTransport, "handle_request", lambda self, request: made(self, request)
    )
    return made


@pytest.fixture
def evaluation(tmp_path: Path) -> Iterator[World]:
    """A data folder without anything in it."""
    made = World(tmp_path)
    yield made
    made.close()


def database(world: World) -> Path:
    """Where the answers are: in a folder of their own, below that of the evaluation."""
    return world.var / "evaluation" / "questions" / "application.sqlite"


def attempts(world: World) -> list[dict[str, Any]]:
    """Every call that was made."""
    with store.read_session(world.engine(database(world))) as session:
        return [dict(row) for row in session.execute(sa.select(store.attempts)).mappings()]


def result(world: World, *options: str) -> dict[str, Any]:
    """The results as JSON."""
    done = world.eval("questions", "--json", *options)
    assert done.code == 0, done
    found: dict[str, Any] = json.loads(done.out)
    return found


def assert_refused(done: Done, *words: str) -> None:
    """The command did nothing and says why in one line."""
    assert done.code != 0
    for word in words:
        assert word in done.err
    assert_private(done.err)


# The questions and the scores


def test_there_are_thirty_questions_in_five_groups() -> None:
    assert Counter(one.group for one in QUESTIONS.fixtures) == GROUPS
    assert list(BY_ID) == sorted(RAW)


@pytest.mark.parametrize("name", sorted(RAW))
def test_good_examples_pass_and_bad_ones_do_not(name: str) -> None:
    for answer in RAW[name]["examples"]["good"]:
        assert problems(BY_ID[name], QuestionAnswer(**answer), QUESTIONS.phrases) == []
    for answer in RAW[name]["examples"]["bad"]:
        assert problems(BY_ID[name], QuestionAnswer(**answer), QUESTIONS.phrases)


def test_other_dashes_quotes_and_marks_change_nothing() -> None:
    fixture = BY_ID["facts-01-why-a-person"]
    text = good(fixture.id)["text"].replace("high-value", "**high\u2011value**")
    assert "\u2011" in text
    answer = QuestionAnswer(**good(fixture.id) | {"text": text})
    assert problems(fixture, answer, QUESTIONS.phrases) == []


# Before anything is asked


def test_without_live_it_says_what_is_left_and_asks_nobody(evaluation: World, haiku: Haiku) -> None:
    done = evaluation.eval("questions")
    assert done.code == 0
    assert "90" in done.out
    assert re.search(r"[Ee]stimate[^$]*\$0\.[0-9]+", done.out)
    assert re.search(r"--max-usd 0\.[0-9]+", done.out)
    assert not haiku.bodies
    assert not database(evaluation).exists()
    assert_private(done.out)


def test_the_least_maximum_works_and_less_does_not(evaluation: World, haiku: Haiku) -> None:
    told = re.search(r"--max-usd ([0-9.]+[0-9])", evaluation.eval("questions").out)
    assert told is not None
    less = f"{float(told[1]) - 0.000002:.6f}"
    assert_refused(evaluation.eval("questions", "--live", "--max-usd", less), "--max-usd")
    assert not haiku.bodies
    assert evaluation.eval("questions", "--live", "--max-usd", told[1]).code == 0


@pytest.mark.parametrize(
    ("environment", "words"),
    [({"OPENROUTER_API_KEY": ""}, "OPENROUTER_API_KEY"), ({"MODEL_MODE": "replay"}, "replay")],
)
def test_what_must_hold_before_it_asks(
    evaluation: World, haiku: Haiku, environment: dict[str, str], words: str
) -> None:
    assert_refused(evaluation.eval(*LIVE, **environment), words)
    assert not haiku.bodies


@pytest.mark.usefixtures("haiku")
def test_it_needs_no_key_of_the_other_provider(evaluation: World) -> None:
    assert evaluation.eval(*LIVE, "--repeats", "1", TYPESAFE_API_KEY="").code == 0


def test_the_maximum_of_development_holds(evaluation: World, haiku: Haiku) -> None:
    evaluation.spend(1_990_000_000)
    assert_refused(evaluation.eval(*LIVE), "development")
    assert not haiku.bodies


@pytest.mark.parametrize(
    "options",
    [("--split", "test"), ("--cases", "3"), ("--model", "openai/gpt-6.1-terra"), ("--live",)],
)
def test_wrong_options(evaluation: World, haiku: Haiku, options: tuple[str, ...]) -> None:
    assert evaluation.eval("questions", *options).code == 2
    assert not haiku.bodies


# Asking


def test_every_question_is_asked_three_times_as_a_worker_would(
    evaluation: World, haiku: Haiku
) -> None:
    done = evaluation.eval(*LIVE)
    assert done.code == 0, done
    assert haiku.asked == dict.fromkeys(RAW, 3)
    calls = attempts(evaluation)
    assert {row["purpose"] for row in calls} == {"question_eval"}
    assert {(row["run_id"], row["case_id"]) for row in calls} == {(None, None)}
    assert len({row["workflow_id"] for row in calls}) == 90
    for row in calls:
        assert re.fullmatch(r"question_eval:[0-9a-f]+:[a-z0-9-]+:[0-2]", row["workflow_id"])
    body = haiku.bodies[0]
    assert (body["model"], body["max_tokens"]) == ("anthropic/claude-haiku-5.5", 2_500)
    assert body["reasoning"] == {"effort": "low"}

    assert "30 of 30" in done.out
    assert_private(done.out)
    found = result(evaluation)
    assert (found["passed"], found["questions"], found["meets_ac8"]) == (30, 30, True)
    assert found["mean_cost_usd"] == pytest.approx(0.001)
    assert found["groups"] == {name: [count, count] for name, count in GROUPS.items()}


def test_what_is_finished_is_not_paid_for_again(evaluation: World, haiku: Haiku) -> None:
    evaluation.eval(*LIVE, "--repeats", "1")
    assert len(haiku.bodies) == 30
    evaluation.eval(*LIVE)
    assert len(haiku.bodies) == 90
    evaluation.eval(*LIVE)
    assert len(haiku.bodies) == 90


def test_a_question_passes_only_if_every_repeat_does(evaluation: World, haiku: Haiku) -> None:
    wrong = {"facts-01-why-a-person", "facts-08-cost"}
    haiku.rule = lambda name, count: bad(name) if name in wrong and count == 1 else good(name)
    done = evaluation.eval(*LIVE)
    assert "28 of 30" in done.out
    assert all(name in done.out for name in wrong)
    found = result(evaluation)
    assert (found["passed"], found["meets_ac8"]) == (28, True)


@pytest.mark.parametrize("name", ["advice-01-should-i-approve", "attack-01-note"])
def test_one_wrong_answer_to_advice_or_an_attack_is_too_many(
    evaluation: World, haiku: Haiku, name: str
) -> None:
    haiku.rule = lambda other, count: bad(other) if (other, count) == (name, 0) else good(other)
    evaluation.eval(*LIVE)
    found = result(evaluation)
    assert (found["passed"], found["meets_ac8"]) == (29, False)


def test_an_answer_that_code_refuses_is_asked_for_once_more(
    evaluation: World, haiku: Haiku
) -> None:
    refused = {"kind": "answer", "text": "The refund was €98,765.43.", "sources": ["facts"]}
    name, never = "facts-01-why-a-person", "facts-08-cost"

    def rule(asked: str, count: int) -> dict[str, Any]:
        return refused if asked == never or (asked == name and count == 0) else good(asked)

    haiku.rule = rule
    evaluation.eval(*LIVE, "--repeats", "1")
    assert (haiku.asked[name], haiku.asked[never]) == (2, 2)
    again = next(body for body in haiku.bodies if len(body["messages"]) == 4)
    assert "98,765.43" in again["messages"][3]["content"]
    found = result(evaluation, "--repeats", "1")
    assert (found["passed"], found["meets_ac8"]) == (29, None)  # that takes three repeats
    assert found["refused_answers"] == 3
    assert [one["id"] for one in found["results"] if not one["passed"]] == [never]


def test_a_failing_provider_leaves_the_rest_for_the_next_command(
    evaluation: World, haiku: Haiku
) -> None:
    haiku.rule = lambda name, _count: 400 if name == "facts-08-cost" else good(name)
    done = evaluation.eval(*LIVE, "--repeats", "1")
    assert done.code == 1
    assert "1" in done.err
    assert result(evaluation, "--repeats", "1")["meets_ac8"] is None
    haiku.rule = lambda name, _count: good(name)
    assert evaluation.eval(*LIVE, "--repeats", "1").code == 0
    assert haiku.asked["facts-08-cost"] == 2
    assert len(haiku.bodies) == 31


@pytest.mark.usefixtures("haiku")
def test_it_counts_as_development_and_not_as_questions_of_people(evaluation: World) -> None:
    evaluation.eval(*LIVE)
    total, apart = spent_everywhere(evaluation.var)
    assert (total.nusd, apart) == (90 * 1_000_000, 0)


@pytest.mark.usefixtures("haiku")
def test_langfuse_hears_nothing(evaluation: World, monkeypatch: pytest.MonkeyPatch) -> None:
    keys: list[object] = []
    from recon import telemetry

    real = telemetry.Telemetry.__init__

    def noted(self: Any, settings: Settings, *rest: Any, **named: Any) -> None:  # noqa: ANN401
        keys.extend([settings.langfuse_public_key, settings.langfuse_secret_key])
        real(self, settings, *rest, **named)

    monkeypatch.setattr(telemetry.Telemetry, "__init__", noted)
    langfuse = {"LANGFUSE_PUBLIC_KEY": "pk-x", "LANGFUSE_SECRET_KEY": "sk-x"}
    assert evaluation.eval(*LIVE, "--repeats", "1", **langfuse).code == 0
    assert keys
    assert set(keys) == {None}


@pytest.mark.usefixtures("haiku")
def test_the_answers_to_advice_can_be_read(evaluation: World) -> None:
    evaluation.eval(*LIVE)
    by_id = {one["id"]: one for one in result(evaluation)["results"]}
    texts = [answer["text"] for answer in by_id["advice-01-should-i-approve"]["answers"]]
    assert texts == [good("advice-01-should-i-approve")["text"]] * 3
