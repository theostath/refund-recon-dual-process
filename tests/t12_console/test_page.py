"""The page's files: nothing in them can turn data into markup, and nothing comes from elsewhere.

These are rules about the text of the files, so they hold for comments too. What the page looks like
and does is checked in a browser.
"""

import mimetypes
import re
from collections.abc import Callable, Iterator
from html.parser import HTMLParser
from pathlib import Path

import pytest
from t12_support import Person, World

from recon import console

STATIC = Path(console.__file__).parent / "static"
SVG_NAMESPACE = "http://www.w3.org/2000/svg"
TYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
}

FORBIDDEN = {
    "markup from a string": r"innerHTML|outerHTML|insertAdjacentHTML|setHTML|srcdoc"
    r"|createContextualFragment|DOMParser",
    "a document that is written": r"\bdocument\s*\.\s*write",
    "code from a string": r"\beval\s*\(|new\s+Function\b|\bset(?:Timeout|Interval)\s*\(\s*[\"'`]",
    "an address that is code": r"(?i)javascript\s*:",
    "a handler or a style as an attribute": r"(?i)setAttribute\s*\(\s*[\"'`](?:on|style[\"'`])",
    "an address elsewhere": r"(?i)\b(?:https?|wss?|ftp):|[\"'`(=\s]//[a-z0-9]",
}
# Each is something that a rule must find, so that a rule cannot be empty.
SAMPLES = {
    "markup from a string": ["a.innerHTML = b", "a.insertAdjacentHTML('x', y)", "f.srcdoc=x"],
    "a document that is written": ["document.write(x)", "document.writeln(x)"],
    "code from a string": ["eval(x)", "new Function(x)", 'setTimeout("x()", 1)'],
    "an address that is code": ['a.href = "JavaScript:x()"'],
    "a handler or a style as an attribute": [
        'a.setAttribute("onclick", x)',
        "setAttribute('style', x)",
    ],
    "an address elsewhere": [
        '"https://cdn.example/x.js"',
        'src="//cdn.example"',
        "url(//x.example)",
    ],
}
HARMLESS = [
    "a.textContent = b; // a comment of ours",
    "setTimeout(() => poll(), 2000)",
    'node.setAttribute("aria-label", text)',
    "node.style.width = `${share}%`",
    f'createElementNS("{SVG_NAMESPACE}", "path")',
    "const evaluation = retrieval(x)",
]


def problems(text: str) -> set[str]:
    """The rules that a text breaks."""
    text = text.replace(SVG_NAMESPACE, "")
    return {name for name, pattern in FORBIDDEN.items() if re.search(pattern, text)}


def files() -> list[Path]:
    """Every file of the page."""
    found = sorted(path for path in STATIC.rglob("*") if path.is_file())
    assert STATIC / "index.html" in found, "there is no page yet"
    return found


class Page(HTMLParser):
    """The elements of `index.html`, with their attributes and text."""

    def __init__(self) -> None:
        super().__init__()
        self.elements: list[tuple[str, dict[str, str | None], list[str]]] = []
        self.feed((STATIC / "index.html").read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.elements.append((tag, dict(attrs), []))

    def handle_data(self, data: str) -> None:
        if self.elements:
            self.elements[-1][2].append(data)

    def named(self, name: str) -> tuple[str, dict[str, str | None], str]:
        """The only element with this ID."""
        found = [element for element in self.elements if element[1].get("id") == name]
        assert len(found) == 1, f"{len(found)} elements with the ID {name}"
        tag, attributes, text = found[0]
        return tag, attributes, " ".join("".join(text).split())


@pytest.fixture(scope="module")
def page() -> Page:
    """The parsed page."""
    files()
    return Page()


def test_the_rules_find_what_they_are_for() -> None:
    assert SAMPLES.keys() == FORBIDDEN.keys()
    for name, samples in SAMPLES.items():
        for sample in samples:
            assert name in problems(sample), sample
    for sample in HARMLESS:
        assert problems(sample) == set(), sample


def test_no_file_can_turn_data_into_markup_or_load_from_elsewhere() -> None:
    found = {path.name: problems(path.read_text(encoding="utf-8")) for path in files()}
    assert {name: broken for name, broken in found.items() if broken} == {}
    assert {path.suffix for path in files()} <= TYPES.keys()


def references() -> Iterator[tuple[Path, str]]:
    """Every file that a file of the page names."""
    for path in files():
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".js":
            pattern = r"(?:\bfrom|\bimport)\s*\(?\s*[\"']([^\"']+)[\"']"
        elif path.suffix == ".css":
            pattern = r"(?:url\(\s*|@import\s+)[\"']?([^\"')]+)"
        else:
            pattern = r"(?:src|href)\s*=\s*[\"']([^\"'#][^\"']*)[\"']"
        for name in re.findall(pattern, text):
            yield path, name


def test_every_file_that_is_named_exists() -> None:
    count = 0
    for path, name in references():
        start = STATIC if name.startswith("/static/") else path.parent
        target = start / name.removeprefix("/static/")
        assert name.startswith(("/static/", "./", "../")), f"{path.name} names {name}"
        assert target.is_file(), f"{path.name} names {name}"
        assert target.resolve().is_relative_to(STATIC.resolve())
        count += 1
    assert count >= 2, "the page has a script and a style sheet"


def test_the_html_has_no_code_and_no_styles(page: Page) -> None:
    scripts = [(attributes, text) for tag, attributes, text in page.elements if tag == "script"]
    assert scripts
    for attributes, text in scripts:
        assert attributes.get("type") == "module"
        assert str(attributes.get("src")).startswith("/static/")
        assert not "".join(text).strip()
    tags = {tag for tag, _, _ in page.elements}
    assert not tags & {"style", "iframe", "object", "embed", "base"}
    for tag, attributes, _ in page.elements:
        assert not [name for name in attributes if name.startswith("on") or name == "style"], tag


def test_the_page_has_what_people_and_tests_look_for(page: Page) -> None:
    assert page.named("sign-in")[0] == "form"
    fields = {attributes.get("name") for tag, attributes, _ in page.elements if tag == "input"}
    assert {"username", "password"} <= fields
    page.named("mode")
    truth = page.named("truth-note")[2].lower()
    assert "right" in truth
    assert "evaluation" in truth
    model = page.named("model-note")[2].lower()
    assert "evaluation" in model
    assert "default" in model
    root = page.elements[0]
    assert root[0] == "html"
    assert root[1].get("lang") == "en"


def test_the_page_offers_everything_the_api_can_do() -> None:
    text = "\n".join(path.read_text(encoding="utf-8") for path in files())
    paths = [
        "/api/sign-in",
        "/api/sign-out",
        "/api/me",
        "/api/options",
        "/api/summary",
        "/api/runs",
        "/api/cases",
        "/api/audit",
        "/api/books",
        "/api/crash-points",
        "/api/worker/kill",
        "/api/worker/restart",
        "/api/reviews/",
        "/decision",
        "/cancel",
        "/questions",
    ]
    assert [path for path in paths if path not in text] == []
    actions = [
        "start-run",
        "approve",
        "reject",
        "replace",
        "cancel-case",
        "open-book",
        "arm-crash-point",
        "kill-worker",
        "restart-worker",
        "sign-out",
        "ask-question",
    ]
    assert [action for action in actions if not re.search(rf"[\"'`]{action}[\"'`]", text)] == []
    fields = ["X-Recon-Action", "may_decide", "unknown_costs", "support_score", "claim_scores"]
    fields += ["clear_case_ids", "saved_case_ids"]
    fields += ["off_reason", "left_case", "left_today", "case_read_at"]
    fields += ["posted_cents", "closed_without_person", "steps_known", "uncertain"]
    assert [name for name in fields if name not in text] == []


def test_the_box_for_questions_says_what_not_to_type() -> None:
    text = "\n".join(path.read_text(encoding="utf-8") for path in files())
    assert "Do not type personal data that the case does not have." in text
    assert "It can be wrong, and it decides nothing." in text


# How the files are served


@pytest.fixture(scope="module")
def nobody(worlds: Callable[..., World]) -> Person:
    """Someone who has not signed in."""
    return Person(worlds())


def test_the_page_is_served_as_it_is(nobody: Person) -> None:
    index = nobody.get("/").response
    assert index.status_code == 200
    assert index.content == (STATIC / "index.html").read_bytes()
    for path in files():
        if path.suffix != ".html":
            name = path.relative_to(STATIC).as_posix()
            answer = nobody.get(f"/static/{name}").response
            assert (answer.status_code, answer.content) == (200, path.read_bytes()), name


def test_the_type_of_a_file_does_not_depend_on_the_machine(
    nobody: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    mimetypes.init()  # Windows reads its registry here, where another program can have been
    for suffix in TYPES:
        monkeypatch.setitem(mimetypes.types_map, suffix, "text/plain")
        monkeypatch.setitem(mimetypes._db.types_map[True], suffix, "text/plain")  # type: ignore[attr-defined]
    assert mimetypes.guess_type("x.js")[0] == "text/plain"
    served = [("/", ".html")] + [
        (f"/static/{path.relative_to(STATIC).as_posix()}", path.suffix)
        for path in files()
        if path.suffix != ".html"
    ]
    for path, suffix in served:
        found = nobody.get(path).response.headers["content-type"]
        assert found.split(";")[0] == TYPES[suffix], path


@pytest.mark.parametrize(
    "path",
    ["/static/../app.py", "/static/%2e%2e/app.py", "/static/..%2f__init__.py",
     "/static/..%5capp.py", "/static/", "/static", "/static/nothing.js", "/app.py"],
)  # fmt: skip
def test_nothing_else_is_served(nobody: Person, path: str) -> None:
    assert (STATIC / "index.html").is_file(), "there is no page yet"
    assert nobody.get(path).response.status_code in (404, 405)
