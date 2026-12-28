"""`recon users` and `recon clients`, run through `recon.cli.main` (section 6)."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import sqlalchemy as sa
from t06_support import CHEAP, CLI, ROLES, rows

import recon.cli
from recon import identity, store
from recon.clients import Grant, TokenRefused, authorize
from recon.config import Settings
from recon.identity import SignedIn, SignInRefused, sign_in
from recon.store import read_session, write_session

DEMO = {
    "demo-viewer": "viewer",
    "demo-operator": "operator",
    "demo-approver": "approver",
    "demo-senior-approver": "senior_approver",
    "demo-admin": "admin",
}


class Console:
    """Runs commands against one data folder and keeps what they print."""

    def __init__(self, data_dir: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.data_dir = data_dir
        self.capsys = capsys
        self.err = ""

    def run(self, *argv: str) -> tuple[int, list[list[str]]]:
        """Exit code, and the fields of each line on standard output."""
        self.capsys.readouterr()
        try:
            code = recon.cli.main(argv)
        except SystemExit as stop:  # argparse
            code = stop.code if isinstance(stop.code, int) else 1
        captured = self.capsys.readouterr()
        self.err = captured.err
        return code, [line.split() for line in captured.out.splitlines()]

    def ok(self, *argv: str) -> list[list[str]]:
        """Run a command that must succeed."""
        code, lines = self.run(*argv)
        assert code == 0, self.err
        return lines

    def fails(self, *argv: str) -> None:
        """Run a command that must fail with a message, print nothing else and change nothing."""
        before = self.files()
        code, lines = self.run(*argv)
        assert code != 0
        assert lines == []
        assert self.err.strip()
        assert "Traceback" not in self.err
        assert self.files() == before

    def files(self) -> dict[str, list[str]]:
        """Everything in the database, or nothing if there is none."""
        if not self.database.exists():
            return {}
        return {name: list(map(repr, rows(self.engine, name))) for name in store.metadata.tables}

    @property
    def database(self) -> Path:
        """The application database the commands use."""
        return self.data_dir / Settings().app_db_path.name

    @property
    def engine(self) -> sa.Engine:
        """A new engine on that database. SQLite closes it with the process."""
        return store.make_engine(self.database)


@pytest.fixture
def console(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Iterator[Console]:
    """Commands on an empty data folder, with cheap hashes."""
    data_dir = tmp_path / "data"
    monkeypatch.setenv("RECON_DATA_DIR", str(data_dir))
    monkeypatch.setattr(identity, "DEFAULT_SCRYPT", CHEAP)
    yield Console(data_dir, capsys)


def enter(console: Console, username: str, password: str) -> SignedIn | SignInRefused:
    """Sign in to the database that the commands made."""
    with write_session(console.engine) as session:
        return sign_in(session, username=username, password=password)


def use(console: Console, token: str, interface: str) -> Grant:
    """Authorize with a token that a command printed."""
    with read_session(console.engine) as session:
        return authorize(session, token=token, interface=interface)


def make_client(console: Console, role: str = "operator") -> str:
    """Create an owner and a client, and give the client's ID."""
    console.ok("users", "create", "olivia", "--role", role)
    ((client_id,),) = console.ok("clients", "create", "helper", "--owner", "olivia")
    return client_id


# recon users


@pytest.mark.parametrize("role", ROLES)
def test_create_prints_a_password_that_works(console: Console, role: str) -> None:
    ((username, printed_role, password),) = console.ok("users", "create", "ada", "--role", role)
    assert (username, printed_role) == ("ada", role)
    assert len(password) >= 16
    result = enter(console, "ada", password)
    assert isinstance(result, SignedIn)
    assert result.user.role == role


@pytest.mark.parametrize(
    "argv",
    [
        ("users", "create", "ada", "--role", "viewer", "--password", "typed-by-mistake"),
        ("users", "demo", "typed-by-mistake"),
        ("clients", "list", "typed-by-mistake"),
    ],
)
def test_an_unexpected_argument_is_not_repeated(console: Console, argv: tuple[str, ...]) -> None:
    """It may be a password, and terminals keep their history."""
    console.fails(*argv)
    assert "typed-by-mistake" not in console.err


def test_no_command_takes_a_password(console: Console) -> None:
    secret = "chosen-by-me-1234"
    console.fails("users", "create", "ada", "--role", "viewer", "--password", secret)
    console.fails("users", "create", "ada", "--role", "viewer", f"--password={secret}")
    console.fails("users", "create", "ada", secret, "--role", "viewer")
    console.fails("users", "demo", "--password", secret)
    # The same command without the password is fine.
    ((_, _, password),) = console.ok("users", "create", "ada", "--role", "viewer")
    assert password != secret


def test_demo_makes_one_account_for_each_role(console: Console) -> None:
    lines = console.ok("users", "demo")
    assert {line[0]: line[1] for line in lines} == DEMO
    assert len(lines) == len(DEMO)
    assert len({line[2] for line in lines}) == len(DEMO)
    for username, role, password in lines:
        assert len(password) >= 16
        result = enter(console, username, password)
        assert isinstance(result, SignedIn)
        assert result.user.role == role


def test_a_second_demo_makes_only_what_is_missing(console: Console) -> None:
    console.ok("users", "create", "demo-operator", "--role", "viewer")
    first = console.ok("users", "demo")
    assert {line[0] for line in first} == set(DEMO) - {"demo-operator"}
    assert "demo-operator" in console.err
    console.ok("users", "disable", "demo-admin")
    before = console.files()

    assert console.ok("users", "demo") == []
    assert all(username in console.err for username in DEMO)
    assert console.files() == before
    passwords = {line[0]: line[2] for line in first}
    assert not any(password in console.err for password in passwords.values())
    assert isinstance(enter(console, "demo-viewer", passwords["demo-viewer"]), SignedIn)
    assert isinstance(enter(console, "demo-admin", passwords["demo-admin"]), SignInRefused)


def test_list_disable_and_role(console: Console) -> None:
    ((_, _, password),) = console.ok("users", "create", "ben", "--role", "viewer")
    console.ok("users", "create", "ada", "--role", "approver")
    console.ok("users", "role", "ben", "senior_approver")
    console.ok("users", "disable", "ada")
    assert console.ok("users", "list") == [
        ["ada", "approver", "disabled"],
        ["ben", "senior_approver", "active"],
    ]
    assert isinstance(enter(console, "ben", password), SignedIn)


def test_list_on_a_new_folder_is_empty(console: Console) -> None:
    assert console.ok("users", "list") == []
    assert console.ok("clients", "list") == []


@pytest.mark.parametrize(
    "argv",
    [
        ["users", "create", "ada", "--role", "viewer"],
        ["users", "create", "ben"],
        ["users", "create", "ben", "--role", "root"],
        ["users", "create", "Ben", "--role", "viewer"],
        ["users", "disable", "nobody"],
        ["users", "role", "nobody", "viewer"],
        ["users", "role", "ada", "root"],
        ["users"],
        ["clients", "create", "helper", "--owner", "nobody"],
        ["clients", "create", "helper"],
        ["clients", "issue", "nothing", "--interface", "mcp", "--scope", "cases:read"],
        ["clients", "revoke", "nothing"],
        ["clients"],
    ],
    ids=" ".join,
)
def test_a_bad_command_changes_nothing(console: Console, argv: list[str]) -> None:
    console.ok("users", "create", "ada", "--role", "admin")
    console.fails(*argv)


# recon clients


@pytest.mark.parametrize(("interface", "other"), [("mcp", "a2a"), ("a2a", "mcp")])
def test_issue_prints_a_token_that_works_on_one_interface(
    console: Console, interface: str, other: str
) -> None:
    client_id = make_client(console)
    ((token,),) = console.ok(
        "clients",
        "issue",
        client_id,
        "--interface",
        interface,
        "--scope",
        "cases:read",
        "--scope",
        "investigations:create",
    )
    grant = use(console, token, interface)
    assert grant.client_id == client_id
    assert grant.scopes == {"cases:read", "investigations:create"}
    with pytest.raises(TokenRefused):
        use(console, token, other)


@pytest.mark.parametrize(
    "options",
    [
        ["--interface", "both", "--scope", "cases:read"],
        ["--interface", "mcp", "--scope", "cases:decide"],
        ["--interface", "mcp"],
        ["--scope", "cases:read"],
    ],
    ids=["both", "bad-scope", "no-scope", "no-interface"],
)
def test_a_bad_token_request_issues_nothing(console: Console, options: list[str]) -> None:
    client_id = make_client(console)
    console.fails("clients", "issue", client_id, *options)


def test_revoke_and_list(console: Console) -> None:
    client_id = make_client(console)
    issue = ("clients", "issue", client_id, "--scope", "cases:read", "--interface")
    ((mcp,),) = console.ok(*issue, "mcp")
    ((a2a,),) = console.ok(*issue, "a2a")
    console.ok("clients", "revoke", client_id, "--interface", "mcp")
    with pytest.raises(TokenRefused):
        use(console, mcp, "mcp")
    assert use(console, a2a, "a2a").client_id == client_id
    console.ok("clients", "revoke", client_id)
    with pytest.raises(TokenRefused):
        use(console, a2a, "a2a")
    assert console.ok("clients", "list") == [[client_id, "helper", "olivia"]]


# Both


def test_every_change_is_made_by_the_command_line(console: Console) -> None:
    client_id = make_client(console)
    console.ok("clients", "issue", client_id, "--interface", "mcp", "--scope", "cases:read")
    console.ok("clients", "revoke", client_id)
    console.ok("users", "role", "olivia", "viewer")
    console.ok("users", "disable", "olivia")
    console.ok("users", "list")
    console.ok("clients", "list")
    found = [(row["actor"], row["action"]) for row in rows(console.engine, "audit")]
    assert found == [
        (CLI, "user.create"),
        (CLI, "client.create"),
        (CLI, "token.issue"),
        (CLI, "token.revoke"),
        (CLI, "user.role"),
        (CLI, "user.disable"),
    ]


def test_secrets_are_shown_once_and_never_saved(console: Console) -> None:
    ((_, _, password),) = console.ok("users", "create", "ada", "--role", "admin")
    assert password not in console.err
    client_id = make_client(console)
    issue = ("clients", "issue", client_id, "--interface", "mcp", "--scope", "cases:read")
    ((token,),) = console.ok(*issue)
    assert token not in console.err
    secrets = [password, token]
    secrets += [str(row["password_hash"]) for row in rows(console.engine, "users")]
    secrets += [str(row["token_hash"]) for row in rows(console.engine, "tokens")]
    assert len(secrets) == 5

    for argv in (
        ["users", "list"],
        ["clients", "list"],
        ["users", "role", "ada", "viewer"],
        ["users", "disable", "ada"],
        ["clients", "revoke", client_id],
    ):
        printed = repr(console.ok(*argv)) + console.err
        assert not any(secret in printed for secret in secrets)
    console.fails("users", "create", "ada", "--role", "viewer")
    assert not any(secret in console.err for secret in secrets)

    saved = [path.read_bytes() for path in console.data_dir.rglob("*") if path.is_file()]
    assert any(b"scrypt$" in content for content in saved)
    for secret in (password, token):
        assert not any(secret.encode() in content for content in saved)


def test_commands_read_the_env_file(
    console: Console, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The working folder is a temporary one, so this is never the real file."""
    monkeypatch.delenv("RECON_DATA_DIR")
    (tmp_path / ".env").write_text("RECON_DATA_DIR=elsewhere\n", encoding="utf-8")
    console.data_dir = tmp_path / "elsewhere"
    console.ok("users", "create", "ada", "--role", "viewer")
    assert [row["username"] for row in rows(console.engine, "users")] == ["ada"]
