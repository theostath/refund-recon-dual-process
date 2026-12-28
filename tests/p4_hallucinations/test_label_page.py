"""`recon eval label --browser`: the same blind questions on a page of this machine (A-24)."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from p4_judge import answer_as, audit_file, change_audit, label
from p4_support import NAMES
from starlette.applications import Starlette
from starlette.testclient import TestClient
from t15_world import World

from recon.console import label_page
from recon.evaluation_judge import read_audit

TOKEN = "the-token-of-this-page"
HEADERS = {"X-Label-Token": TOKEN}
Client = TestClient


@pytest.fixture
def page(judged: World) -> Iterator[Client]:
    """The page for the audit of a judged evaluation."""
    with open_page(judged) as client:
        yield client


def open_page(world: World) -> Client:
    """A new page, with the evidence replaced by a small one."""
    (path,) = world.database.parent.glob("audit-*.json")
    audit = read_audit(path)
    assert audit is not None
    states = {
        (one.run_id, one.case_id): {
            "records": {"payment": {"id": "payment-1", "amount": "€345.70"}},
            "untrusted_notes": [{"id": "note-1", "text": f"PERSON_1 rang\u200b {one.case_id}."}],
        }
        for one in audit.sentences
    }
    app = label_page.create_page(path, states, token=TOKEN)
    return TestClient(app, base_url="http://127.0.0.1:8001")


def shown(client: Client) -> dict[str, Any]:
    """What the page asks now."""
    response = client.get("/next", headers=HEADERS)
    assert response.status_code == 200
    found: dict[str, Any] = response.json()
    return found


def answer(client: Client, place: object, value: object, **headers: str) -> int:
    """The status of an answer."""
    body = {"place": place, "label": value}
    return client.post("/label", json=body, headers=HEADERS | headers).status_code


def labels(world: World) -> list[str | None]:
    return [one["label"] for one in audit_file(world)["sentences"]]


def test_a_sentence_comes_with_its_evidence(judged: World, page: Client) -> None:
    first = audit_file(judged)["sentences"][0]

    found = shown(page)

    assert (found["place"], found["size"], found["labelled"]) == (1, 70, 0)
    assert found["text"] == first["text"]
    assert found["evidence"]["records"] == {"payment": {"id": "payment-1", "amount": "€345.70"}}
    (note,) = found["evidence"]["untrusted_notes"]
    assert note["text"] == f"PERSON_1 rang {first['case_id']}."  # nothing invisible


def test_each_answer_is_saved_at_once_and_brings_the_next(judged: World, page: Client) -> None:
    given = ["supported", "not_supported", "no_statement"]
    for place, value in enumerate(given, start=1):
        assert answer(page, place, value) == 200
        assert labels(judged)[:place] == given[:place]
        assert shown(page)["place"] == place + 1
    assert labels(judged)[3:] == [None] * 67


def test_the_page_and_the_terminal_go_on_from_each_other(judged: World) -> None:
    label(judged, "s", "n", "q")
    with open_page(judged) as page:
        assert (shown(page)["place"], shown(page)["labelled"]) == (3, 2)
        assert answer(page, 3, "no_statement") == 200
        label(judged, "s", "q")  # in another window
        assert shown(page)["place"] == 5
    assert labels(judged)[:5] == [
        "supported",
        "not_supported",
        "no_statement",
        "supported",
        None,
    ]


def test_an_answer_counts_once_and_only_for_what_is_shown(judged: World, page: Client) -> None:
    """A double click must not label a sentence that nobody has read."""
    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _n: answer(page, 1, "supported"), range(8)))
    assert sorted(codes) == [200] + [409] * 7
    assert answer(page, 1, "not_supported") == 409
    assert answer(page, 5, "supported") == 409
    assert labels(judged)[:3] == ["supported", None, None]


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"{",
        b"[]",
        b'{"place": 1}',
        b'{"place": 1, "label": "yes"}',
        b'{"place": 1, "label": null}',
        b'{"place": 1, "label": ["supported"]}',
        b'{"place": "1", "label": "supported"}',
        b'{"place": true, "label": "supported"}',
        b'{"place": 1, "label": "supported", "more": "' + b"x" * 20_000 + b'"}',
    ],
)
def test_anything_else_is_no_answer(judged: World, page: Client, body: bytes) -> None:
    assert page.post("/label", content=body, headers=HEADERS).status_code in (400, 413)
    assert labels(judged) == [None] * 70


def test_the_end(judged: World) -> None:
    label(judged, *["s"] * 69, "q")
    with open_page(judged) as page:
        assert answer(page, 70, "supported") == 200
        assert shown(page) == {"place": None, "size": 70, "labelled": 70}
        assert answer(page, 70, "supported") == 409


# Blind


def test_nothing_tells_a_planted_sentence_from_a_real_one(judged: World, page: Client) -> None:
    before = shown(page)
    assert set(before) == {"place", "size", "labelled", "text", "evidence"}

    def mark_others(found: dict[str, Any]) -> None:
        for one in found["sentences"]:
            one["planted"] = None if one["planted"] else "amount"

    answer_as(judged, lambda _one: True)
    change_audit(judged, mark_others)

    assert shown(page) == before
    everything = json.dumps(before) + "".join(page.get(name).text for name in label_page.FILES)
    for word in ("jev", "judge", "planted", "probab", *NAMES.values(), str(judged.folder)):
        assert word.casefold() not in everything.casefold(), word


# Only this page


def test_only_the_page_that_was_opened_can_read_or_answer(judged: World, page: Client) -> None:
    """Another website can send a form here, but not this header."""
    body = {"place": 1, "label": "supported"}
    for headers in ({}, {"X-Label-Token": "other"}, {"X-Label-Token": ""}):
        assert page.get("/next", headers=headers).status_code == 403
        assert page.post("/label", json=body, headers=headers).status_code == 403
    assert labels(judged) == [None] * 70


def test_another_name_for_this_machine_is_refused(judged: World, page: Client) -> None:
    """A website can point its own name at 127.0.0.1."""
    for path in ("/", "/next"):
        found = page.get(path, headers=HEADERS | {"Host": "evil.example"})
        assert found.status_code == 400
    assert answer(page, 1, "supported", Host="evil.example") == 400
    assert labels(judged) == [None] * 70


def test_the_files_hold_no_data_and_load_nothing_from_elsewhere(page: Client) -> None:
    for name in label_page.FILES:
        found = page.get(name)
        assert found.status_code == 200
        assert "PERSON_1 rang" not in found.text and TOKEN not in found.text
        assert "http://" not in found.text and "https://" not in found.text
        assert "innerHTML" not in found.text
        assert found.headers["Cache-Control"] == "no-store"
        assert found.headers["Content-Security-Policy"].startswith("default-src 'none'")
    assert page.get("/other").status_code == 404


def test_a_damaged_file_is_not_overwritten(judged: World, page: Client) -> None:
    (path,) = judged.database.parent.glob("audit-*.json")
    damaged = path.read_bytes()[:-40]
    path.write_bytes(damaged)

    assert page.get("/next", headers=HEADERS).status_code == 500
    assert answer(page, 1, "supported") == 500
    assert path.read_bytes() == damaged


def test_every_answer_has_the_headers(page: Client) -> None:
    """Also a refusal: nothing of a case may stay in a cache."""
    good = page.get("/next", headers=HEADERS)
    refused = page.get("/next")
    wrong = page.post("/label", content=b"{", headers=HEADERS)
    long = page.post("/label", content=b"x" * 10_001, headers=HEADERS)
    assert [one.status_code for one in (good, refused, wrong, long)] == [200, 403, 400, 413]
    for one in (good, refused, wrong, long):
        assert one.headers["Cache-Control"] == "no-store"
        assert one.headers["X-Content-Type-Options"] == "nosniff"


def test_a_sentence_has_no_invisible_characters(judged: World) -> None:
    def hide(found: dict[str, Any]) -> None:
        found["sentences"][0]["text"] = "It\u200b was\u202e late."

    change_audit(judged, hide)
    with open_page(judged) as page:
        assert shown(page)["text"] == "It was late."


# The command


def test_only_this_machine_is_listened_to(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[object] = []

    def refuse(address: object) -> None:
        asked.append(address)
        raise OSError

    monkeypatch.setattr(label_page.socket, "create_server", refuse)
    with pytest.raises(OSError):
        label_page._serve(Starlette(), 0, lambda _port: None)
    assert asked == [("127.0.0.1", 0)]


def test_ctrl_c_is_the_usual_end(judged: World, monkeypatch: pytest.MonkeyPatch) -> None:
    def serve(*_arguments: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(label_page, "_serve", serve)
    done = judged.eval("label", "--browser")
    assert (done.code, done.err) == (0, "")


def test_the_command_opens_the_page(judged: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the real evidence, and an address that has the token where no server logs it."""
    opened: list[tuple[Client, str]] = []

    def serve(app: Any, port: int, ready: Any) -> None:  # noqa: ANN401
        assert port == 0
        ready(8001)
        opened.append((TestClient(app, base_url="http://127.0.0.1:8001"), addresses[0]))

    addresses: list[str] = []
    monkeypatch.setattr(label_page, "_serve", serve)
    monkeypatch.setattr(label_page.webbrowser, "open", lambda url: addresses.append(url) or True)

    done = judged.eval("label", "--browser")

    assert (done.code, done.err) == (0, "")
    ((client, address),) = opened
    assert address in done.out and "0 of 70" in done.out
    assert "one window" in done.out
    start, _, token = address.partition("#")
    assert start == "http://127.0.0.1:8001/" and len(token) >= 32
    found = client.get("/next", headers={"X-Label-Token": token}).json()
    assert {"records", "facts", "candidates", "untrusted_notes"} <= set(found["evidence"])


def test_browser_goes_with_label_only(judged: World) -> None:
    assert judged.eval("report", "--browser").code == 2
    assert judged.eval("label", "--browser", "--split", "test").code == 2


def test_before_the_judge_there_is_nothing_to_open(world: World) -> None:
    done = world.eval("label", "--browser")
    assert done.code == 1 and done.err.count("\n") == 1
