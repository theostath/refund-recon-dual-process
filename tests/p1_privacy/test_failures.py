"""D-8: whatever goes wrong in the detector, nothing of the text gets out."""

import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor

import pytest
from p1_support import Script, make_case

from recon.privacy import DetectorFailed, Token, reduce_case

SECRET = "Anton Sellerby wants his money"  # the tests look for each word of it
CASE_WITH_SECRET = make_case("A harmless note.", SECRET)


class SecretError(Exception):
    """An error that carries the note in every place an error has."""

    def __init__(self, text: str) -> None:
        super().__init__(f"cannot read {text!r}")
        self.text = text
        self.add_note(f"while reading {text}")


def _raises(text: str) -> Sequence[Token]:
    raise SecretError(text)


def _raises_with_a_cause(text: str) -> Sequence[Token]:
    try:
        raise SecretError(text)
    except SecretError as error:
        raise ValueError(text) from error


def _raises_its_own_kind(text: str) -> Sequence[Token]:
    raise DetectorFailed(text)


def _raises_while_read(text: str) -> Iterator[Token]:
    yield Token(start=0, end=1, person=False, proper=False, function_word=False)
    raise SecretError(text)


def _gives_nothing(text: str) -> None:
    del text


def _ends_after_the_text(text: str) -> list[Token]:
    size = len(text)
    return [Token(start=0, end=size + 1, person=True, proper=True, function_word=False)]


FAILING = [
    _raises,
    _raises_with_a_cause,
    _raises_its_own_kind,
    _raises_while_read,
    _gives_nothing,
    _ends_after_the_text,
]


def _failure(detector: Callable[[str], object]) -> DetectorFailed:
    """The error of a reduction with this detector."""
    with pytest.raises(DetectorFailed) as caught:
        reduce_case(CASE_WITH_SECRET, detector)  # type: ignore[arg-type]
    return caught.value


@pytest.mark.parametrize("detector", FAILING)
def test_the_error_holds_nothing_of_the_text(detector: Callable[[str], object]) -> None:
    error = _failure(detector)
    assert type(error) is DetectorFailed
    assert error.__cause__ is None
    assert error.__context__ is None
    shown = "".join(traceback.format_exception(error))
    shown += f"{error} {error!r} {error.args} {vars(error)}"
    for word in SECRET.split():
        assert word not in shown
    assert "SecretError" not in shown


def test_the_text_of_the_error_is_fixed() -> None:
    texts = {str(_failure(detector)) for detector in FAILING}
    assert len(texts) == 1
    assert texts != {""}


def test_a_failure_in_the_last_text_fails_the_whole_case() -> None:
    def fails_late(text: str) -> Sequence[Token]:
        if text == "last":
            raise SecretError(text)
        return []

    references = {"booking-508837bd": "last"}
    with pytest.raises(DetectorFailed):
        reduce_case(make_case("first", references=references), fails_late)


def test_the_detector_works_again_after_a_failure() -> None:
    _failure(_raises)
    with ThreadPoolExecutor(max_workers=1) as pool:
        # From another thread: a lock that was never given back would stop this one.
        result = pool.submit(reduce_case, make_case("Anton rang."), Script("Anton")).result(10)
    assert result.case.notes[0].text == "PERSON_1 rang."


def test_the_detector_is_given_one_text_at_a_time() -> None:
    busy = threading.Lock()
    overlaps: list[str] = []
    script = Script("Anton Kirsten")

    def slow(text: str) -> Sequence[Token]:
        if not busy.acquire(blocking=False):
            overlaps.append(text)
            return []
        try:
            time.sleep(0.002)
            return script(text)
        finally:
            busy.release()

    cases = [make_case(f"Anton rang {n} times.", "Kirsten did not.") for n in range(24)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda case: reduce_case(case, slow), cases))
    assert overlaps == []
    for n, result in enumerate(results):
        assert [note.text for note in result.case.notes] == [
            f"PERSON_1 rang {n} times.",
            "PERSON_2 did not.",
        ]
        assert result.names == {"PERSON_1": "Anton", "PERSON_2": "Kirsten"}


_WITHOUT_MODEL = """
import sys, traceback
sys.modules["en_core_web_lg"] = None  # importing it now raises ModuleNotFoundError
from recon.privacy import DetectorFailed, load_detector
try:
    load_detector()
except DetectorFailed as error:
    print("failed", error.__cause__, error.__context__)
    print("".join(traceback.format_exception(error)).count("Traceback"))
"""


def test_a_missing_model_is_the_same_error() -> None:
    # In a process of its own, because the model may be loaded already in this one.
    done = subprocess.run(
        [sys.executable, "-c", _WITHOUT_MODEL], capture_output=True, text=True, timeout=60
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == ["failed", "None", "None", "1"]
