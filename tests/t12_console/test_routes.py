"""Every route with every kind of caller, and the rules for all requests (AC-13, AC-28)."""

from collections.abc import Callable, Iterator

import pytest
from fastapi.routing import iter_route_contexts
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from t12_routes import RULES, VIEW, Rule
from t12_support import ACTION, HOST, ORIGIN, ROLES, Person, World

from recon import permissions, store

BODY_LIMIT = 65_536
CREDENTIALS = b'{"username": "nobody", "password": "wrong"}'


@pytest.fixture(scope="module")
def shared(worlds: Callable[..., World]) -> World:
    """One console for all the tests of this file."""
    return worlds("one", "two")


@pytest.fixture(scope="module")
def strangers(shared: World) -> dict[str, tuple[Person, dict[str, str | None]]]:
    """Callers without a session, with what they send instead."""
    mcp, a2a = shared.make_token("mcp"), shared.make_token("a2a")
    nobody = Person(shared)
    return {
        "nothing": (nobody, {}),
        "an MCP token": (nobody, {"Authorization": f"Bearer {mcp}"}),
        "an A2A token": (nobody, {"Authorization": f"Bearer {a2a}"}),
        "an MCP token as the cookie": (Person(shared, mcp), {}),
        "an A2A token as the cookie": (Person(shared, a2a), {}),
        "an invented session": (Person(shared, "x" * 43), {}),
        "an empty cookie": (Person(shared, ""), {}),
    }


def test_every_route_has_a_rule(shared: World) -> None:
    """A new route fails here until `t12_routes.py` says who may use it."""
    found = set()
    for route in iter_route_contexts(shared.app.routes):
        path = str(route.path_format or route.path)
        if path.startswith("/static"):
            found.add(("GET", "/static/{path}"))
            continue
        found |= {(method, path) for method in route.methods or {"?"} if method != "HEAD"}
    assert found == set(RULES)


@pytest.mark.parametrize("name", RULES, ids=lambda name: " ".join(name))
def test_each_route_with_each_caller(
    shared: World,
    strangers: dict[str, tuple[Person, dict[str, str | None]]],
    name: tuple[str, str],
) -> None:
    rule: Rule = RULES[name]
    method = name[0]
    shared.stub.process_id = None
    shared.stub.asked.clear()
    if rule.roles is None:
        for who, (person, headers) in strangers.items():
            status = person.request(method, rule.path, rule.json, headers).status
            assert status in (200, 401 if rule.json else 404), who
        return

    changes = len(shared.rows(store.audit))
    for who, (person, headers) in strangers.items():
        answer = person.request(method, rule.path, rule.json, headers)
        assert answer.outcome == (401, "signed_out"), who
    assert len(shared.rows(store.audit)) == changes
    for role, username in ROLES.items():
        if role in rule.roles:
            continue
        person = shared.sign_in(username)
        changes = len(shared.rows(store.audit))
        answer = person.request(method, rule.path, rule.json)
        assert answer.outcome == (403, "role"), role
        assert len(shared.rows(store.audit)) == changes
    assert shared.stub.asked == []
    for role in rule.roles:
        shared.stub.process_id = None
        answer = shared.sign_in(ROLES[role]).request(method, rule.path, rule.json)
        assert answer.outcome == rule.outcome, role


def test_every_read_asks_for_the_right_to_view(
    shared: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every role may view today, so the table has to change for this to be seen."""
    viewer = shared.sign_in("viewer")
    monkeypatch.setitem(permissions._ALLOWED, "view", frozenset({"admin"}))
    reads = [
        rule.path
        for (method, _), rule in RULES.items()
        if method == "GET" and rule.roles == VIEW and rule.path != "/api/me"
    ]
    assert len(reads) == 6
    for path in reads:
        assert viewer.get(path).outcome == (403, "role"), path


# Host and Origin


@pytest.fixture(scope="module")
def operator(shared: World) -> Person:
    """An operator who is signed in."""
    return shared.sign_in("operator")


FOREIGN_HOSTS = [
    "evil.example",
    "127.0.0.1",
    "127.0.0.1:8001",
    "evil.example:8000",
    "127.0.0.1.evil.example:8000",
    "localhost.evil.example:8000",
    "",
]


@pytest.mark.parametrize("host", FOREIGN_HOSTS)
@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/"), ("GET", "/static/none.js"), ("GET", "/api/me"), ("GET", "/other"),
     ("POST", "/api/books"), ("POST", "/api/sign-in")],
)  # fmt: skip
def test_an_unexpected_host_is_refused(
    shared: World, operator: Person, host: str, method: str, path: str
) -> None:
    books = len(shared.rows(store.books))
    headers: dict[str, str | None] = {"Host": host}
    if method == "POST":
        headers["Origin"] = f"http://{host}"  # as a page of that host would send it
    answer = operator.request(method, path, {}, headers)
    assert answer.response.status_code == 400
    if path.startswith("/api"):
        assert answer.code == "host"
    assert len(shared.rows(store.books)) == books


FOREIGN_ORIGINS = [
    "http://evil.example",
    "http://127.0.0.1",
    "http://127.0.0.1:8001",
    "https://127.0.0.1:8000",
    "http://localhost:8000",  # not the host of the request
    "http://127.0.0.1:8000.evil.example",
    "http://127.0.0.1:8000/",
    "null",
    "",
]


@pytest.mark.parametrize("origin", [None, *FOREIGN_ORIGINS])
def test_a_write_needs_its_own_origin(shared: World, operator: Person, origin: str | None) -> None:
    books = len(shared.rows(store.books))
    for path in ("/api/books", "/api/sign-in", "/api/sign-out", "/api/worker/kill"):
        answer = operator.request("POST", path, {}, {"Origin": origin})
        assert answer.outcome == (403, "origin"), path
    assert len(shared.rows(store.books)) == books
    assert operator.get("/api/me").status == 200, "it was signed out"


@pytest.mark.parametrize("origin", FOREIGN_ORIGINS)
def test_a_foreign_origin_cannot_read_either(operator: Person, origin: str) -> None:
    assert operator.get("/api/me", Origin=origin).outcome == (403, "origin")
    assert operator.get("/", Origin=origin).response.status_code == 403


def test_both_names_of_this_machine_work(operator: Person) -> None:
    by_name = {"Host": "localhost:8000", "Origin": "http://localhost:8000"}
    assert operator.get("/api/me", Host="localhost:8000").status == 200
    assert operator.request("POST", "/api/books", {}, by_name).status == 200
    assert operator.get("/api/me", Origin=ORIGIN).status == 200
    answer = operator.request("POST", "/api/books", {}, {"Host": "localhost:8000"})
    assert answer.outcome == (403, "origin")


# The body


@pytest.mark.parametrize(
    "content_type",
    [None, "", "text/plain", "application/x-www-form-urlencoded", "multipart/form-data",
     "text/plain; application/json", "application/jsonp"],
)  # fmt: skip
def test_a_write_must_be_json(shared: World, operator: Person, content_type: str | None) -> None:
    books = len(shared.rows(store.books))
    for path in ("/api/books", "/api/sign-in"):
        answer = operator.request("POST", path, {}, {"Content-Type": content_type})
        assert answer.outcome == (415, "content_type"), path
    assert len(shared.rows(store.books)) == books


def test_json_with_a_character_set_is_json(operator: Person) -> None:
    headers: dict[str, str | None] = {"Content-Type": "Application/JSON; charset=utf-8"}
    assert operator.request("POST", "/api/books", {}, headers).status == 200


def pieces(content: bytes) -> Iterator[bytes]:
    """Send a body in parts, so that it is announced without a length."""
    for start in range(0, len(content), 10_000):
        yield content[start : start + 10_000]


def test_the_size_of_a_body_is_limited(shared: World) -> None:
    nobody = Person(shared)
    largest = CREDENTIALS + b" " * (BODY_LIMIT - len(CREDENTIALS))
    refusals = len(shared.rows(store.audit, action="session.refused"))
    for content in (largest, pieces(largest)):
        assert nobody.request("POST", "/api/sign-in", content=content).outcome == (401, "refused")
    for content in (largest + b" ", pieces(largest + b" ")):
        answer = nobody.request("POST", "/api/sign-in", content=content)
        assert answer.outcome == (413, "too_large")
    assert len(shared.rows(store.audit, action="session.refused")) == refusals + 2


# Errors


def test_what_does_not_exist(operator: Person) -> None:
    assert operator.get("/api/nothing").outcome == (404, "not_found")
    assert operator.request("GET", "/api/books").outcome == (405, "method")
    assert operator.request("DELETE", "/api/runs", {}).outcome == (405, "method")
    for path in ("/docs", "/redoc", "/openapi.json", "/api/openapi.json"):
        assert operator.get(path).response.status_code == 404, path


@pytest.mark.parametrize(
    "body",
    [b"", b"{", b"[]", b"null", b'"text"', b'{"username": "viewer"}',
     b'{"username": "viewer", "password": ["MY-OWN-SECRET"]}',
     b'{"username": "viewer", "password": "MY-OWN-SECRET", "MY-OWN-SECRET": 1}',
     b'{"username": 7, "password": "MY-OWN-SECRET"}',
     b'{"username": "viewer", "password": "MY-OWN-SECRET'],
)  # fmt: skip
def test_an_invalid_body_is_refused_and_not_repeated(shared: World, body: bytes) -> None:
    answer = Person(shared).request("POST", "/api/sign-in", content=body)
    assert answer.outcome == (422, "invalid")
    assert "MY-OWN-SECRET" not in answer.response.text


def test_an_unexpected_error_says_nothing(shared: World, operator: Person) -> None:
    """`check_answer` also sees that this answer has every header."""
    shared.stub.error = RuntimeError(f"broken in {shared.folder}")
    try:
        answer = operator.post("/api/worker/restart")
    finally:
        shared.stub.error = None
    assert answer.outcome == (500, "internal")
    assert "broken" not in answer.response.text


# F-22


def test_the_console_leaves_no_spans_of_the_framework(
    shared: World, operator: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(seen))
    monkeypatch.setattr(trace, "get_tracer_provider", lambda: provider)
    parent = {"traceparent": f"00-{'a' * 32}-{'b' * 16}-01"}
    assert operator.get("/api/me", **ACTION, **parent).status == 200
    with provider.get_tracer("the test itself").start_as_current_span("one"):
        pass
    assert [span.name for span in seen.get_finished_spans()] == ["one"]
    assert shared.settings.telemetry_db_path.exists()


# Interfaces


class Interface:
    """What a module of `recon.interfaces` gives."""

    def __init__(self, name: str, log: list[str], *, runs: bool) -> None:
        self.name, self.log, self.runs = name, log, runs

    def mount(self, app: object, shared: object) -> "Interface | None":
        """Add a route, and give something for the lifespan if it `runs`."""
        self.log.append(f"mount {self.name}")
        self.shared = shared

        async def answer() -> dict[str, str]:
            return {"interface": self.name}

        app.add_api_route(f"/{self.name}", answer, methods=["GET", "POST"])  # type: ignore[attr-defined]
        return self if self.runs else None

    async def __aenter__(self) -> "Interface":
        self.log.append(f"enter {self.name}")
        return self

    async def __aexit__(self, *_error: object) -> None:
        self.log.append(f"leave {self.name}")


def test_other_interfaces_are_mounted_on_the_same_app(
    worlds: Callable[..., World],
) -> None:
    log: list[str] = []
    first, second = Interface("first", log, runs=True), Interface("second", log, runs=False)
    world = worlds("one", interfaces=(first, second))
    assert log == ["mount first", "mount second", "enter first"]
    given = first.shared
    assert given.hosts == {HOST, "localhost:8000"}  # type: ignore[attr-defined]
    assert given.settings is world.settings  # type: ignore[attr-defined]
    with store.read_session(given.engine) as session:  # type: ignore[attr-defined]
        assert store.current_book(session) == 1
    view = given.service.start_run  # type: ignore[attr-defined]
    assert view(actor=world.people["operator"], case_ids=["case-one"]).queued == ("case-one",)

    nobody = Person(world)
    # Its own rules for a missing Origin, the content type and the token; ours for the rest.
    plain: dict[str, str | None] = {"Origin": None, "Content-Type": "text/plain"}
    assert nobody.request("POST", "/first", {}, plain).response.json() == {"interface": "first"}
    for headers, status in (
        ({"Origin": "http://evil.example"}, 403),
        ({"Host": "evil.example"}, 400),
    ):
        answer = nobody.request("POST", "/second", {}, plain | headers)
        assert answer.response.status_code == status
    world.reopen()
    assert log[3:] == ["leave first", "mount first", "mount second", "enter first"]


def test_the_modules_of_the_interfaces_folder_are_the_default(
    shared: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from recon import interfaces
    from recon.console import app

    log: list[str] = []
    found = (Interface("found", log, runs=False),)
    monkeypatch.setattr(interfaces, "load_interfaces", lambda: found)
    monkeypatch.setattr(app, "load_interfaces", lambda: found, raising=False)
    app.create_app(shared.settings, supervisor=shared.stub, cases=[])
    assert log == ["mount found"]
