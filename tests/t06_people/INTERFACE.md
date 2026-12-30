# T6 interface

What the T6 tests assume of `identity.py`, `permissions.py`, `clients.py`, `audit.py`, `cli/users.py`
and `cli/clients.py` in `src/recon/`. `§n` is a section of
`specs/contract-refund-reconciliation.md`. **[C]** marks something the contract does not say; the
reason is under [Choices made here](#choices-made-here). Tables, actors, `Role`, `Scope` and
`write_audit` are in `tests/t02_contracts/INTERFACE.md`.

## Rules for every function

- A `Session` first, keywords after it. No function begins, commits or rolls back. Except where
  noted, the caller's transaction holds the write lock (`store.write_session`).
- `now_ms: int | None = None` is the clock, in milliseconds since 1970 UTC; `None` is the system
  clock. The audit column `at` comes from `store.write_audit` and always uses the system clock.
- A period of N is over once N has passed: still running at N minus 1 ms, over at N [C].
- An unknown ID raises `store.NotFound`. A bad value raises `ValueError`, and an unknown role is named
  in the message. Neither writes anything.
- New user and client IDs are `uuid4().hex`. Any string is accepted where a name, password or token is
  checked, even one that is not valid Unicode: it is simply wrong.
- Functions that manage accounts or clients take `actor` and check it first, as `require` does.
- No password, token or hash appears in an error, a `repr`, a log record or the audit log. The field
  `token` of a result is left out of its `repr`.

## `recon.permissions` (§6)

```python
Action = Literal["view", "ask", "start_run", "open_book", "cancel_case", "kill_worker", "restart_worker",
                 "arm_crash_point", "decide", "decide_senior", "manage_users", "manage_clients",
                 "read_audit"]

class PermissionDenied(Exception)       # .code; str() is a sentence for the console; survives pickling

def role_allows(action: str, role: str) -> bool                       # pure; unknown means False
def require(session, *, actor: str, action: str) -> None              # or PermissionDenied
def require_decision(session, *, actor: str, review_item_id: str) -> None   # or PermissionDenied
```

`require` and `require_decision` only read, so a read session is enough. They read the account every
time. `cli:local` has the admin's three management actions and nothing else [C]. Every other actor
that is not `user:<id>` is refused everything.

`require_decision` is the whole rule for deciding; `decide` alone is not enough. It does not look at
the state of the case, so T10 can call it again inside the posting transaction and then void the
decision there. The first line that applies gives the code:

| `code` | When |
|---|---|
| `inactive` | the account does not exist or is disabled |
| `role` | the role, or the kind of actor, does not include the action |
| `own_run` | `runs.started_by` is the actor |
| `own_client` | the actor owns the client that started the run, named by `runs.client_id` or by `runs.started_by` |
| `needs_senior` | not a senior approver, and one of: the amount at stake is at or over the run snapshot's `high_value_cents` [C]; the case has no saved facts [C]; the item's reasons include `suspected_instruction`; the item, or an earlier one it replaces, has the cause `book_limit` [C] |

Two further codes come from other functions: `scope` from `clients.authorize`, and `own_role` from
`identity.change_role`.

`cancel_case` is for operators only. The table in §6 does not list it; the coordinator settled it.

## `recon.identity` (§6)

```python
@dataclass(frozen=True)
class ScryptParams:  n: int; r: int; p: int
DEFAULT_SCRYPT: ScryptParams            # where `params` is None, this is read at call time

def hash_password(password: str, params: ScryptParams | None = None) -> str
def verify_password(password: str, stored: str) -> bool     # uses the stored parameters

@dataclass(frozen=True)
class User:  id: str; username: str; role: Role; created_at: int; disabled_at: int | None
@dataclass(frozen=True)
class SignedIn:  user: User; token: str; expires_at: int
@dataclass(frozen=True)
class SignInRefused:  message: str      # always the same
class UserExists(Exception)

def create_user(session, *, username, password, role, actor, params=None, now_ms=None) -> User
def find_user(session, *, username) -> User | None          # read session is enough
def list_users(session) -> tuple[User, ...]                 # by username; read session is enough
def disable_user(session, *, user_id, actor, now_ms=None) -> None
def change_role(session, *, user_id, role, actor, now_ms=None) -> None
def sign_in(session, *, username, password, params=None, now_ms=None) -> SignedIn | SignInRefused
def check_session(session, *, token, touch=True, now_ms=None) -> User | None
def sign_out(session, *, token, now_ms=None) -> None        # unknown or ended: does nothing
```

- **Hashes.** `scrypt$<n>$<r>$<p>$<salt>$<key>`, salt and key in standard base64, at least 16 and 32
  bytes. Every hash is computed by calling `hashlib.scrypt` through the module, so tests can count.
  The defaults are at least as strong as one of OWASP's scrypt settings [C].
- **Usernames** match `[a-z0-9][a-z0-9._-]{0,63}` in full; **passwords** have 12 or more characters
  [C]. A taken name raises `UserExists`.
- **`sign_in` returns a refusal and does not raise**, because an error would roll back the failure
  count and the audit row. It calls scrypt exactly once in every case: with the account's stored
  parameters, or with `params` for an unknown name.
- **Lock.** The fifth failure in a row locks the account for 15 minutes from that failure. Attempts
  during the lock are refused, are not counted and do not extend it. After it, the count starts at
  zero [C].
- **Sessions.** `token` is at least 32 random bytes, stored as its SHA-256 in lowercase hex. A
  session ends after 30 minutes without a check, or 8 hours after sign-in. `touch=False` does not
  count as activity and needs only a read session; it is for polling and open streams [C].
- **Nobody changes their own role**, not even to the one they have. `change_role` first checks
  `manage_users` as usual, so anyone but an admin gets `role` or `inactive`; an admin whose target is
  their own account gets `PermissionDenied` with the code `own_role`. `cli:local` can change any role.
- `disable_user` and `change_role` end all the account's sessions for good. Repeating them with
  nothing to change does nothing and writes no audit row [C].

## `recon.clients` (§7)

```python
Interface = Literal["mcp", "a2a"]

@dataclass(frozen=True)
class Client:  id: str; name: str; owner_id: str; created_at: int; disabled_at: int | None
@dataclass(frozen=True)
class NewToken:  client_id: str; interface: Interface; scopes: frozenset[Scope]; expires_at: int; token: str
@dataclass(frozen=True)
class Grant:  client_id: str; owner_id: str; interface: Interface; scopes: frozenset[Scope]
class TokenRefused(Exception)           # always the same message; survives pickling

def create_client(session, *, name, owner_id, actor, now_ms=None) -> Client
def list_clients(session) -> tuple[Client, ...]             # by name, then ID; read session is enough
def issue_token(session, *, client_id, interface, scopes: Collection[str], actor, now_ms=None) -> NewToken
def revoke_tokens(session, *, client_id, actor, interface=None, now_ms=None) -> int
def authorize(session, *, token: str | None, interface, scope=None, now_ms=None) -> Grant
```

- **`authorize`** only reads, and is called for every request and stream event. A missing, unknown,
  expired, revoked or wrong-interface token, a disabled client and a disabled owner all raise the same
  `TokenRefused`. With a `scope`, it then raises `PermissionDenied`: `scope` if the token lacks it,
  `role` if the owner's current role does not allow it. `Grant.scopes` holds only the scopes that work
  at this moment, so do not keep a grant.
- Tokens are made and stored like session tokens, and last 30 days. `scopes` must not be empty.
- `revoke_tokens` ends every live token of a client, or those for one interface, and returns how many.
- Client names follow the rule for usernames and may repeat. The owner must be active [C].

## `recon.audit` (§6)

```python
@dataclass(frozen=True)
class AuditEntry:  id: int; at: int; actor: str; action: str; target: str; detail: dict[str, Any] | None

def read_audit(session, *, actor, limit: int = 100, before_id: int | None = None) -> tuple[AuditEntry, ...]
```

Newest first. Needs the action `read_audit`; a read session is enough. `before_id` gives the next page.

One row for each of these, and none for anything else in T6:

| Action | Actor | Target | Detail |
|---|---|---|---|
| `user.create` | caller | `user:<id>` | `{"role": …}` |
| `user.role` | caller | `user:<id>` | `{"from": …, "to": …}` |
| `user.disable` | caller | `user:<id>` | |
| `session.sign_in` | `user:<id>` | `user:<id>` | |
| `session.refused` | `system:identity` | `user:<id>`, or `user:unknown` | `{"cause": "unknown_name" \| "wrong_password" \| "locked" \| "disabled"}` |
| `session.sign_out` | `user:<id>` | `user:<id>` | |
| `client.create` | caller | `client:<id>` | `{"owner": "user:<id>"}` |
| `token.issue` | caller | `client:<id>` | `{"interface": …, "scopes": [sorted], "expires_at": …}` |
| `token.revoke` | caller | `client:<id>` | `{"count": …}`; no row if the count is 0 |

## Commands

They use `load_settings(Path(".env")).app_db_path`, create the database if it is missing, and act as
`cli:local`. Success gives exit code 0. A failure gives a non-zero code and a message on stderr,
without a traceback, and changes nothing.

| Command | Standard output |
|---|---|
| `recon users create NAME --role ROLE` | one line: `NAME ROLE PASSWORD` |
| `recon users demo` | the same line for each account it makes |
| `recon users list` | one line each: `NAME ROLE active` or `NAME ROLE disabled` |
| `recon users disable NAME` | free, no secret |
| `recon users role NAME ROLE` | free, no secret |
| `recon clients create NAME --owner USERNAME` | one line: the client's ID |
| `recon clients issue CLIENT_ID --interface mcp\|a2a --scope SCOPE` (`--scope` may be repeated) | one line: the token |
| `recon clients revoke CLIENT_ID [--interface mcp\|a2a]` | free, no secret |
| `recon clients list` | one line each: `ID NAME OWNER_USERNAME` |

- Fields are separated by spaces. Anything else a command wants to say goes to stderr.
- `create` makes a random password. No command takes one, as an option or otherwise [C].
- `demo` makes `demo-viewer`, `demo-operator`, `demo-approver`, `demo-senior-approver` and
  `demo-admin`. **A second run** makes only those that are missing. It leaves the others exactly as
  they are, names them on stderr, prints no password for them and exits with 0 [C].

## Choices made here

1. **One rule for the end of a period**, for the lock, sessions and tokens.
2. **`cli:local`** can do what §6 says a shell can do, manage accounts, plus read the audit log. It
   cannot decide or start runs through the permission check.
3. **The €500 line comes from the run's snapshot**, where §4 puts limits, so the router and the
   permission check use one number.
4. **No facts means a senior approver**: a workflow error can come before the amount is known.
5. **`book_limit` is inherited**: otherwise voiding a senior's decision for another reason would let an
   approver decide the case.
6. **Hashing happens inside the write transaction.** This holds the write lock for one hash, and is
   what makes the failure count exact under parallel attempts.
7. **OWASP's settings** set the minimum cost, and 12 characters the minimum password.
8. **An unknown name is not recorded**, because people type passwords into the name field.
9. **The typed name is not the actor** of a refused sign-in: nobody has proved who they are.
10. **A refused management action writes no audit row**: it raises, and the caller rolls back.
11. **Tokens are revoked by client**, not one at a time: a token has no ID that could be shown.
12. **A token may carry a scope that its owner's role does not allow yet.** The check refuses it, and
    the role can change either way. A role change ends sessions but not tokens.
13. **No password reset and no re-enabling**: the contract names neither.
14. **`touch=False`**, so that a page that polls does not keep a session alive for 8 hours.
