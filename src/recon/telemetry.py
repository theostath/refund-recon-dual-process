"""Telemetry: every span is cleaned, stored whole and queued for Langfuse (contract section 8).

The store is its own SQLite file. A span and its outbox row are written in one transaction, on the
thread that ends the span. `tests/t09_telemetry/INTERFACE.md` gives the exact behaviour, and
`recon.outbox` sends what is queued here.
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TextIO, get_args

import sqlalchemy as sa
from google.protobuf.json_format import MessageToDict  # type: ignore[import-untyped]
from google.protobuf.message import Message  # type: ignore[import-untyped]
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.sdk.trace import ReadableSpan, Span, SpanProcessor, TracerProvider
from opentelemetry.trace import Status as SpanStatus
from opentelemetry.trace import StatusCode
from pydantic_core import to_jsonable_python
from sqlalchemy.dialects import sqlite
from sqlalchemy.orm import Session

from recon import store, tracing
from recon.config import Settings
from recon.domain import case_workflow_id

State = Literal["pending", "sending", "sent", "uncertain", "failed"]
ScoreName = Literal["check_passed", "escalated", "person_agreed", "outcome"]

DBOS_TRACER = "dbos-tracer"
_QUEUED_TRACERS = frozenset({tracing.TRACER_NAME, DBOS_TRACER})
_OUTCOMES = frozenset({"correct", "wrong", "abstained", "invalid"})
_REDACTED = "[redacted]"
_ATTEMPT_SPAN = "model call"
_SYSTEMS = {"typesafe": "system1", "openrouter": "system2"}

_log = logging.getLogger(__name__)


# Tables

_metadata = sa.MetaData()

span_table = sa.Table(
    "spans",
    _metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("scope", sa.Text, nullable=False),
    sa.Column("run_id", sa.Text, index=True),
    sa.Column("case_id", sa.Text),
    # For a span of DBOS, its `operationUUID`.
    sa.Column("workflow_id", sa.Text, index=True),
    sa.Column("attempt_id", sa.Text, index=True),
    # A serialized `ExportTraceServiceRequest` that holds this one span.
    sa.Column("body", sa.LargeBinary, nullable=False),
    sqlite_autoincrement=True,
)

outbox_table = sa.Table(
    "outbox",
    _metadata,
    sa.Column("span", sa.Integer, sa.ForeignKey("spans.id"), primary_key=True),
    sa.Column("state", sa.Text, nullable=False, index=True),
    sa.Column("claim", sa.Text),
)

score_table = sa.Table(
    "scores",
    _metadata,
    sa.Column("id", sa.Text, primary_key=True),
    sa.Column("trace_id", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    sa.Column("value", sa.Text, nullable=False),
    sa.Column("recorded_at", sa.Float, nullable=False),
    # `NULL`: stored, not queued.
    sa.Column("state", sa.Text),
    sa.Column("claim", sa.Text),
)

_meta_table = sa.Table(
    "meta",
    _metadata,
    sa.Column("name", sa.Text, primary_key=True),
    sa.Column("value", sa.Text, nullable=False),
)


def open_store(path: Path) -> sa.Engine:
    """Engine on the telemetry store, creating what is missing."""
    engine = store.make_engine(path)
    deadline = time.monotonic() + store.BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            with store.write_session(engine) as session:
                _metadata.create_all(session.connection())
            return engine
        except (sa.exc.OperationalError, sqlite3.OperationalError):
            # SQLite does not wait when two processes switch a new file to WAL at once.
            if time.monotonic() > deadline:
                engine.dispose()
                raise
            time.sleep(0.05)


def _set_meta(session: Session, name: str, value: str | None) -> None:
    """Save or remove one named value."""
    if value is None:
        session.execute(sa.delete(_meta_table).where(_meta_table.c.name == name))
        return
    insert = sqlite.insert(_meta_table).values(name=name, value=value)
    session.execute(
        insert.on_conflict_do_update(index_elements=["name"], set_={"value": insert.excluded.value})
    )


def _get_meta(session: Session, name: str) -> str | None:
    """One named value."""
    query = sa.select(_meta_table.c.value).where(_meta_table.c.name == name)
    value: str | None = session.scalar(query)
    return value


def set_last_error(session: Session, problem: str | None) -> None:
    """Save what went wrong last with Langfuse; `None` after a success."""
    _set_meta(session, "last_error", problem)


# Cleaning

_SECRET_NAME = re.compile(r"(?:^|_)(?:authorization|password|secret|cookie|api_?key|token)(?:$|_)")
_CREDENTIALS = re.compile(r"\b(bearer|basic)(\s+)[^\s\"']{16,}", re.IGNORECASE)
_WORD = r"[^\\/\s\"<>|:*?,;]+"
# A name with spaces or an apostrophe is recognised when a slash, a quote or the line's end
# follows it. This may take some words after a path along, which is better than leaving a surname.
_HOME = re.compile(
    r"(?:[A-Za-z]:[\\/]+(?i:users)|[\\/]+(?:home|Users))[\\/]+"
    rf"(?:{_WORD}(?: {_WORD}){{0,3}}(?<!')(?=[\\/\"'\r\n]|$)|[^\\/\s\"'<>|:*?,;)\]}}]+)"
)
_PEOPLE = {
    "user_id": "user",
    "client_id": "client",
    "actor": "user",
    "langfuse.user.id": "user",
    "authenticatedUser": "user",
    "dbos.user.name": "user",
}


def _encodable(text: str) -> str:
    """Text that protobuf takes: lone surrogates, which it refuses, are replaced."""
    return text.encode("utf-8", "replace").decode("utf-8")


def _is_secret(name: str) -> bool:
    """Whether an attribute of this name holds a secret."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()
    return _SECRET_NAME.search(re.sub(r"[-. ]", "_", words)) is not None


class _Cleaner:
    """Removes secrets, people and home directories from a span, in place."""

    def __init__(self, keys: Sequence[str], pseudonym: Callable[[str], str]) -> None:
        """Keep the keys to look for."""
        self._keys = tuple(keys)
        self._pseudonym = pseudonym

    def message(self, message: Message) -> None:
        """Clean every string of a protobuf message."""
        if isinstance(message, KeyValue):
            self._pair(message)
            return
        for field, value in message.ListFields():
            if isinstance(value, str):
                if (cleaned := self._text(value)) != value:
                    setattr(message, field.name, cleaned)
            elif isinstance(value, bytes):
                # Other byte fields are IDs.
                if field.name == "bytes_value":
                    text = value.decode("utf-8", "surrogateescape")
                    raw = self._text(text).encode("utf-8", "surrogateescape")
                    setattr(message, field.name, raw)
            elif isinstance(value, Message):
                self.message(value)
            elif not isinstance(value, int | float):
                for index, item in enumerate(value):
                    if isinstance(item, Message):
                        self.message(item)
                    elif isinstance(item, str):
                        value[index] = self._text(item)

    def _pair(self, pair: KeyValue) -> None:
        """Clean an attribute, whose name says what its value is."""
        name = pair.key
        if _is_secret(name):
            pair.value.CopyFrom(AnyValue(string_value=_REDACTED))
        elif name in _PEOPLE:
            self._person(_PEOPLE[name], pair.value)
        else:
            self.message(pair.value)
        pair.key = self._text(name)

    def _person(self, kind: str, value: AnyValue) -> None:
        """Replace an identity, or each of a list of them."""
        which = value.WhichOneof("value")
        if which == "array_value":
            for item in value.array_value.values:
                self._person(kind, item)
        elif which == "string_value" or which == "int_value":
            identity = str(getattr(value, which))
            if identity:
                value.string_value = self._identity(kind, identity)
        else:
            self.message(value)

    def _identity(self, kind: str, identity: str) -> str:
        """The pseudonym of an identity that may lack its kind."""
        known = identity.startswith(("user:", "client:", "system:", "agent:", "cli:"))
        return self._pseudonym(identity if known else f"{kind}:{identity}")

    def _text(self, text: str) -> str:
        """Clean a string, and the strings inside it if it is JSON."""
        if text.lstrip()[:1] in ("{", "[", '"'):
            repeated = False

            def pairs(found: list[tuple[str, object]]) -> dict[str, object]:
                nonlocal repeated
                kept = dict(found)
                repeated = repeated or len(kept) < len(found)
                return kept

            try:
                found = json.loads(text, object_pairs_hook=pairs)
                cleaned = self._json(found)
                # A repeated name hides its earlier value from the comparison.
                if repeated or cleaned != found:
                    return _encodable(json.dumps(cleaned, ensure_ascii=False))
            except ValueError:
                pass
            except RecursionError:
                # Too deeply nested to be looked through.
                return _REDACTED
        return self._plain(text)

    def _json(self, value: object) -> object:
        """Clean parsed JSON by the same rules as attributes."""
        if isinstance(value, str):
            return self._text(value)
        if isinstance(value, list):
            return [self._json(item) for item in value]
        if not isinstance(value, dict):
            return value
        cleaned: dict[str, object] = {}
        for name, item in value.items():
            if _is_secret(name):
                found: object = _REDACTED
            elif name in _PEOPLE:
                found = self._json_person(_PEOPLE[name], item)
            else:
                found = self._json(item)
            cleaned[self._text(name)] = found
        return cleaned

    def _json_person(self, kind: str, value: object) -> object:
        """Replace an identity in parsed JSON, or each of a list of them."""
        if isinstance(value, list):
            return [self._json_person(kind, item) for item in value]
        if isinstance(value, str | int) and value != "":
            return self._identity(kind, str(value))
        return self._json(value)

    def _plain(self, text: str) -> str:
        """Remove our keys, credentials and home directories from text."""
        for key in self._keys:
            text = text.replace(key, _REDACTED)
        text = _CREDENTIALS.sub(rf"\1\2{_REDACTED}", text)
        return _HOME.sub("~", text)


# Protobuf


def _value(value: AnyValue) -> Any:  # noqa: ANN401 - any attribute value
    """An attribute value as Python holds it."""
    which = value.WhichOneof("value")
    if which is None:
        return None
    if which == "array_value":
        return [_value(item) for item in value.array_value.values]
    if which == "kvlist_value":
        return _attributes(value.kvlist_value.values)
    return getattr(value, which)


def _attributes(pairs: Sequence[KeyValue]) -> dict[str, Any]:
    """Attributes as a dictionary."""
    return {pair.key: _value(pair.value) for pair in pairs}


def _hex_ids(value: object) -> object:
    """Protobuf's JSON mapping with the IDs in hex, as OTLP/JSON has them."""
    if isinstance(value, list):
        return [_hex_ids(item) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        name: base64.b64decode(item).hex()
        if name in ("traceId", "spanId", "parentSpanId")
        else _hex_ids(item)
        for name, item in value.items()
    }


# What every span of ours carries

_bound: ContextVar[Mapping[str, str] | None] = ContextVar("recon_bound", default=None)


@contextmanager
def bind(
    *,
    run_id: str | None = None,
    case_id: str | None = None,
    system: str | None = None,
    workflow_id: str | None = None,
) -> Iterator[None]:
    """Put these values on every span of ours that starts inside the block."""
    given = {
        "run_id": run_id,
        "langfuse.session.id": run_id,
        "case_id": case_id,
        "system": system,
        "workflow_id": workflow_id,
    }
    added = {name: value for name, value in given.items() if value is not None}
    token = _bound.set({**(_bound.get() or {}), **added})
    try:
        yield
    finally:
        _bound.reset(token)


class _Recorder(SpanProcessor):
    """Gives our spans their bound values, and stores every span that ends."""

    def __init__(self, write: Callable[[ReadableSpan], None]) -> None:
        """Keep the function that stores a span."""
        self._write = write

    def on_start(self, span: Span, parent_context: Context | None = None) -> None:  # noqa: ARG002
        """Add the bound values that the span was not given itself."""
        scope = span.instrumentation_scope
        if scope is None or scope.name != tracing.TRACER_NAME:
            return
        given = span.attributes or {}
        values: dict[str, str | int] = {**(_bound.get() or {}), "process_id": os.getpid()}
        for name, value in values.items():
            if name not in given:
                span.set_attribute(name, value)

    def on_end(self, span: ReadableSpan) -> None:
        """Store the span at once, on the thread that ended it."""
        self._write(span)


# The process's telemetry


class Telemetry:
    """The telemetry of one process; may be used from several threads."""

    def __init__(
        self, settings: Settings, engine: sa.Engine, clock: Callable[[], float] = time.time
    ) -> None:
        """Switch tracing on, storing into the engine."""
        self.engine = engine
        self.failed_writes = 0
        self._unsaved = 0
        self._clock = clock
        self._queue = settings.model_mode != "replay"
        keys = (
            settings.typesafe_api_key,
            settings.openrouter_api_key,
            settings.langfuse_public_key,
            settings.langfuse_secret_key,
        )
        found = [key.get_secret_value().strip() for key in keys if key is not None]
        self._cleaner = _Cleaner([key for key in found if key], self.pseudonym)
        self._pseudonym_key: bytes | None = None
        self._count_lock = threading.Lock()
        self._attempts_lock = threading.Lock()
        self._closed = False
        self.provider: TracerProvider = tracing.enable(_Recorder(self._store_span))

    def close(self) -> None:
        """Switch tracing off and let the store go."""
        if self._closed:
            return
        self._closed = True
        tracing.disable()
        if self._unsaved:
            with suppress(sa.exc.SQLAlchemyError), self._writing():
                pass
        self.engine.dispose()

    # Writing

    @contextmanager
    def _writing(self) -> Iterator[Session]:
        """A write transaction that also saves the count of earlier failures."""
        with self._count_lock:
            carried, self._unsaved = self._unsaved, 0
        try:
            with store.write_session(self.engine) as session:
                yield session
                if carried:
                    total = int(_get_meta(session, "failed_writes") or 0) + carried
                    _set_meta(session, "failed_writes", str(total))
        except BaseException:
            with self._count_lock:
                self._unsaved += carried
            raise

    def _failed(self, what: str, error: Exception) -> None:
        """Count a failed write, and log it without any content."""
        with self._count_lock:
            self.failed_writes += 1
            self._unsaved += 1
        _log.warning("telemetry: %s could not be stored (%s)", what, type(error).__name__)

    def _store_span(self, span: ReadableSpan) -> None:
        """Clean a span, and write it with its outbox row; never raises an `Exception`."""
        try:
            message = encode_spans([span])
            self._cleaner.message(message)
            found = message.resource_spans[0].scope_spans[0]
            scope = found.scope.name
            attributes = _attributes(found.spans[0].attributes)
            ours = scope == tracing.TRACER_NAME
            replayed = ours and "attempt_id" in attributes and attributes.get("mode") == "replay"
            queued = self._queue and scope in _QUEUED_TRACERS and not replayed
            workflow = attributes.get("operationUUID" if scope == DBOS_TRACER else "workflow_id")
            columns = {
                name: None if value is None else str(value)
                for name, value in (
                    ("run_id", attributes.get("run_id")),
                    ("case_id", attributes.get("case_id")),
                    ("workflow_id", workflow),
                    ("attempt_id", attributes.get("attempt_id")),
                )
            }
            with self._writing() as session:
                added = session.execute(
                    sa.insert(span_table)
                    .values(scope=scope, body=message.SerializeToString(), **columns)
                    .returning(span_table.c.id)
                ).scalar_one()
                if queued:
                    session.execute(sa.insert(outbox_table).values(span=added, state="pending"))
        except Exception as error:
            self._failed("a span", error)

    # Attempts

    def record_attempts(self, app: sa.Engine, *, workflow_id: str, prompt: object = None) -> int:
        """Emit one span for each attempt of a workflow that has none yet, and say how many."""
        count = 0
        try:
            with self._attempts_lock:
                columns = store.attempts.c
                query = (
                    sa.select(store.attempts)
                    .where(columns.workflow_id == workflow_id)
                    .order_by(columns.started_at, columns.attempt_number)
                )
                with store.read_session(app) as session:
                    rows = session.execute(query).mappings().all()
                with store.read_session(self.engine) as session:
                    stored = set(
                        session.scalars(
                            sa.select(span_table.c.attempt_id).where(
                                span_table.c.attempt_id.in_([row["id"] for row in rows])
                            )
                        )
                    )
                for row in rows:
                    if row["id"] not in stored:
                        self._emit_attempt(row, prompt)
                        count += 1
        except Exception as error:
            self._failed("an attempt", error)
        return count

    def _emit_attempt(self, row: sa.RowMapping, prompt: object) -> None:
        """End the span of one attempt, with the times of its row."""
        start = row["started_at"] * 1_000_000
        end = start if row["finished_at"] is None else row["finished_at"] * 1_000_000
        # The values are the row's, so nothing that is bound here may be added.
        token = _bound.set(None)
        try:
            span = self.provider.get_tracer(tracing.TRACER_NAME).start_span(
                _ATTEMPT_SPAN, attributes=_attempt_attributes(row, prompt), start_time=start
            )
            if row["status"] != "completed":
                span.set_status(SpanStatus(StatusCode.ERROR, row["error"]))
            span.end(end_time=end)
        finally:
            _bound.reset(token)

    # Scores

    def record_score(
        self, *, trace_id: str, name: ScoreName, value: bool | str, repeat: int = 0
    ) -> str:
        """Save a score of a trace, and give its ID; a new value is queued again."""
        if name == "outcome":
            valid = isinstance(value, str) and value in _OUTCOMES
        else:
            valid = name in get_args(ScoreName) and isinstance(value, bool)
        if not valid:
            raise ValueError(f"not a score or not a value of it: {name}={value!r}")
        found = score_id(trace_id, name, repeat)
        state = "pending" if self._queue else None
        insert = sqlite.insert(score_table).values(
            id=found,
            trace_id=trace_id,
            name=name,
            value=json.dumps(value),
            recorded_at=self._clock(),
            state=state,
        )
        try:
            with self._writing() as session:
                session.execute(
                    insert.on_conflict_do_update(
                        index_elements=["id"],
                        set_={"value": insert.excluded.value, "state": state, "claim": None},
                        where=score_table.c.value != insert.excluded.value,
                    )
                )
        except Exception as error:
            self._failed("a score", error)
        return found

    # People

    def pseudonym(self, identity: str) -> str:
        """The name under which a person or client appears in telemetry."""
        if identity.startswith(("system:", "agent:")) or identity == "cli:local":
            return identity
        if not identity.startswith(("user:", "client:")):
            identity = f"user:{identity}"
        kind = identity.partition(":")[0]
        digest = hmac.new(self._key(), identity.encode("utf-8", "surrogatepass"), hashlib.sha256)
        return f"{kind}:{digest.hexdigest()[:16]}"

    def _key(self) -> bytes:
        """The store's pseudonym key, made by whoever needs it first."""
        if self._pseudonym_key is None:
            with store.read_session(self.engine) as session:
                saved = _get_meta(session, "pseudonym_key")
            if saved is None:
                with store.write_session(self.engine) as session:
                    saved = _get_meta(session, "pseudonym_key")
                    if saved is None:
                        saved = secrets.token_hex(32)
                        _set_meta(session, "pseudonym_key", saved)
            self._pseudonym_key = bytes.fromhex(saved)
        return self._pseudonym_key


def _json_text(value: object) -> str:
    """JSON that a span can hold."""
    return _encodable(json.dumps(to_jsonable_python(value, fallback=str), ensure_ascii=False))


def _attempt_attributes(row: sa.RowMapping, prompt: object) -> dict[str, str | int]:
    """What the span of an attempt says about its row."""
    copied = (
        "attempt_number",
        "workflow_id",
        "purpose",
        "turn",
        "revision",
        "output_try",
        "request_hash",
        "provider",
        "model",
        "mode",
        "status",
        "run_id",
        "case_id",
        "process_id",
        "client_id",
        "cost_nusd",
    )
    found = {name: row[name] for name in copied}
    found["attempt_id"] = row["id"]
    found["langfuse.session.id"] = row["run_id"]
    found["system"] = _SYSTEMS.get(row["provider"])
    found["langfuse.observation.type"] = "generation"
    found["langfuse.observation.model.name"] = row["served_model"] or row["model"]
    tokens = {"input": row["input_tokens"], "output": row["output_tokens"]}
    usage = {name: count for name, count in tokens.items() if count is not None}
    if usage:
        found["langfuse.observation.usage_details"] = _json_text(usage)
    if row["cost_nusd"] is not None:
        found["langfuse.observation.cost_details"] = _json_text(
            {"total": row["cost_nusd"] / 1_000_000_000}
        )
    if prompt is not None:
        found["langfuse.observation.input"] = _json_text(prompt)
    if row["response"] is not None:
        found["langfuse.observation.output"] = _json_text(row["response"])
    return {name: value for name, value in found.items() if value is not None}


def start_telemetry(settings: Settings, *, clock: Callable[[], float] = time.time) -> Telemetry:
    """Open the telemetry store and switch tracing on for this process."""
    return Telemetry(settings, open_store(settings.telemetry_db_path), clock)


def save_traceparent(session: Session, *, run_id: str, case_id: str) -> str | None:
    """Keep the current trace with the case, unless one is kept, and give the one kept."""
    columns = store.cases.c
    where = (columns.run_id == run_id, columns.case_id == case_id)
    row = session.execute(sa.select(columns.traceparent).where(*where)).first()
    if row is None:
        raise store.NotFound(f"no case {case_id} in run {run_id}")
    saved: str | None = row[0]
    if saved is None and (saved := tracing.current_traceparent()) is not None:
        session.execute(sa.update(store.cases).where(*where).values(traceparent=saved))
    return saved


def score_id(trace_id: str, name: str, repeat: int) -> str:
    """The ID of a score: the same trace, name and repeat give the same one."""
    return f"{trace_id}-{name}-{repeat}"


# Reading


@dataclass(frozen=True)
class StoredSpan:
    """A span of the store; `state` is `None` for one that is not queued."""

    trace_id: str
    span_id: str
    parent_span_id: str | None
    name: str
    scope: str
    start_ns: int
    end_ns: int
    attributes: dict[str, Any]
    state: State | None


@dataclass(frozen=True)
class Status:
    """What the store holds, and what went wrong."""

    spans: int
    span_states: dict[State, int]
    score_states: dict[State, int]
    failed_writes: int
    last_error: str | None


def _stored_span(body: bytes, scope: str, state: State | None) -> StoredSpan:
    """A row of the store as a span."""
    span = ExportTraceServiceRequest.FromString(body).resource_spans[0].scope_spans[0].spans[0]
    return StoredSpan(
        trace_id=span.trace_id.hex(),
        span_id=span.span_id.hex(),
        parent_span_id=span.parent_span_id.hex() or None,
        name=span.name,
        scope=scope,
        start_ns=span.start_time_unix_nano,
        end_ns=span.end_time_unix_nano,
        attributes=_attributes(span.attributes),
        state=state,
    )


def _parents_first(spans: Sequence[StoredSpan]) -> list[StoredSpan]:
    """By start time, but each parent before its children, as clocks may tick coarsely."""
    waiting = {span.span_id: span for span in sorted(spans, key=lambda span: span.start_ns)}
    ordered: list[StoredSpan] = []
    for span_id in list(waiting):
        line: list[StoredSpan] = []
        found = waiting.pop(span_id, None)
        while found is not None:
            line.append(found)
            found = waiting.pop(found.parent_span_id or "", None)
        ordered.extend(reversed(line))
    return ordered


def read_spans(engine: sa.Engine, *, run_id: str, case_id: str | None = None) -> list[StoredSpan]:
    """Our spans of a run or case, and those of DBOS for its workflows."""
    columns = span_table.c
    ours = [columns.scope == tracing.TRACER_NAME, columns.run_id == run_id]
    if case_id is not None:
        ours.append(columns.case_id == case_id)
        of_the_case = columns.workflow_id == case_workflow_id(run_id, case_id)
    else:
        prefix = case_workflow_id(run_id, "")
        of_the_case = sa.func.substr(columns.workflow_id, 1, len(prefix)) == prefix
    named = sa.select(columns.workflow_id).where(*ours, columns.workflow_id.is_not(None))
    theirs = sa.and_(columns.scope == DBOS_TRACER, of_the_case | columns.workflow_id.in_(named))
    query = (
        sa.select(columns.body, columns.scope, outbox_table.c.state)
        .outerjoin(outbox_table)
        .where(sa.or_(sa.and_(*ours), theirs))
        .order_by(columns.id)
    )
    with store.read_session(engine) as session:
        rows = session.execute(query).all()
    return _parents_first([_stored_span(row.body, row.scope, row.state) for row in rows])


def export_spans(engine: sa.Engine, out: TextIO) -> int:
    """Write every span as one line of OTLP/JSON, in the order stored, and count them."""
    query = sa.select(span_table.c.body).order_by(span_table.c.id)
    count = 0
    with store.read_session(engine) as session:
        for body in session.scalars(query.execution_options(yield_per=500)):
            message = ExportTraceServiceRequest.FromString(body)
            line = _hex_ids(MessageToDict(message, use_integers_for_enums=True))
            # ASCII only, so that no character in a span can break a line.
            out.write(json.dumps(line, separators=(",", ":")) + "\n")
            count += 1
    return count


def read_status(engine: sa.Engine) -> Status:
    """Count the spans and scores in each state."""
    with store.read_session(engine) as session:

        def states(table: sa.Table) -> dict[State, int]:
            query = sa.select(table.c.state, sa.func.count()).group_by(table.c.state)
            found = Counter({state: count for state, count in session.execute(query)})
            return {state: found[state] for state in get_args(State)}

        return Status(
            spans=session.execute(sa.select(sa.func.count()).select_from(span_table)).scalar_one(),
            span_states=states(outbox_table),
            score_states=states(score_table),
            failed_writes=int(_get_meta(session, "failed_writes") or 0),
            last_error=_get_meta(session, "last_error"),
        )
