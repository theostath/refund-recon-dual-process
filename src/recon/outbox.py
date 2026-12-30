"""The outbox: the one place that talks to Langfuse (contract section 8).

Rows are claimed as `sending` and committed before a request, and no transaction is open during it.
A span that may have arrived is never sent again, because Langfuse would count its cost twice.
`tests/t09_telemetry/INTERFACE.md` gives the state after each answer.
"""

import json
import logging
import os
import ssl
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

import httpx2
import sqlalchemy as sa
import truststore
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceResponse
from pydantic import SecretStr

from recon import store
from recon.config import Settings
from recon.domain import QUESTION
from recon.telemetry import (
    State,
    StoredSpan,
    outbox_table,
    read_spans,
    score_table,
    set_last_error,
    span_table,
)

Delivery = Literal["on", "replay", "ci", "test", "not_configured"]

MAX_REQUEST_BYTES = 5_000_000
_BATCH_ROWS = 500
_FIRST_PAUSE = 5
_LONGEST_PAUSE = 300
_TIMEOUT_SECONDS = 30.0
_TRACES = "/api/public/otel/v1/traces"
_SCORES = "/api/public/scores"
_OBSERVATIONS = "/api/public/v2/observations"
_COST_TOLERANCE = Decimal("0.000001")

_log = logging.getLogger(__name__)


def delivery(settings: Settings, environ: Mapping[str, str] = os.environ) -> Delivery:
    """Whether this process may send to Langfuse, and if not, why."""
    if settings.model_mode == "replay":
        return "replay"
    if "CI" in environ:
        return "ci"
    if "PYTEST_CURRENT_TEST" in environ:
        return "test"
    if settings.langfuse_public_key is None or settings.langfuse_secret_key is None:
        return "not_configured"
    return "on"


def make_client(transport: httpx2.BaseTransport | None) -> httpx2.Client:
    """A client that uses the operating system's certificates and follows no redirect."""
    if transport is None:
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        transport = httpx2.HTTPTransport(verify=context)
    return httpx2.Client(transport=transport, timeout=_TIMEOUT_SECONDS, follow_redirects=False)


# Old spans


def withhold(
    engine: sa.Engine,
    *,
    runs: Collection[str],
    evaluations: Collection[str],
    questions: Collection[str] = (),
) -> None:
    """Never send what may have a text from before the reduction of personal data.

    A waiting span may go if it belongs to one of these runs. A model call without a run may go if
    its workflow ID names one of these evaluations by manifest hash or one of these questions.
    Other spans without a run, those of DBOS, have no text of a case.
    """

    def may_go(run_id: str | None, workflow_id: str | None, attempt_id: str | None) -> bool:
        if run_id is not None:
            return run_id in runs
        if attempt_id is None:
            return True
        parts = (workflow_id or "").split(":")
        if parts[0] == QUESTION:
            return ":".join(parts[1:]) in questions
        return any(part in evaluations for part in parts)

    columns = span_table.c
    query = (
        sa.select(outbox_table.c.span, columns.run_id, columns.workflow_id, columns.attempt_id)
        .join_from(outbox_table, span_table)
        .where(outbox_table.c.state.in_(("pending", "sending")))
    )
    with store.write_session(engine) as session:
        held = [
            {"held": row.span}
            for row in session.execute(query)
            if not may_go(row.run_id, row.workflow_id, row.attempt_id)
        ]
        if held:
            session.execute(
                sa.update(outbox_table)
                .where(outbox_table.c.span == sa.bindparam("held"))
                .values(state="failed"),
                held,
                execution_options={"synchronize_session": False},
            )


# Sending


@dataclass(frozen=True)
class _Outcome:
    """What an answer means for the rows of its request; a `problem` pauses the sender."""

    spans: State
    scores: State
    problem: str | None = None
    retry_after: int = 0


def _rejected_spans(response: httpx2.Response) -> int:
    """How many spans a successful answer says it rejected; raises if it cannot be read."""
    if not response.content:
        return 0
    if "protobuf" in response.headers.get("content-type", ""):
        answer = ExportTraceServiceResponse.FromString(response.content)
        return int(answer.partial_success.rejected_spans)
    partial = response.json().get("partialSuccess", {})
    return int(partial.get("rejectedSpans", 0))


def _rejected_scores(response: httpx2.Response) -> int:
    """How many scores a successful answer says it rejected; raises if it cannot be read."""
    if not response.content:
        return 0
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError("not an object")
    return int(body["rejected"]) if response.status_code == 207 else 0


def _score_body(row: sa.Row[Any]) -> bytes:
    """A score as Langfuse takes it, with the time it was first recorded."""
    value = json.loads(row.value)
    boolean = isinstance(value, bool)
    score = {
        "id": row.id,
        "traceId": row.trace_id,
        "name": row.name,
        "value": int(value) if boolean else value,
        "dataType": "BOOLEAN" if boolean else "CATEGORICAL",
        "timestamp": datetime.fromtimestamp(row.recorded_at, UTC).isoformat(),
    }
    return json.dumps(score).encode()


class Sender:
    """Sends what is pending to Langfuse; used by one thread of the worker."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        base_url: str,
        public_key: SecretStr,
        secret_key: SecretStr,
        transport: httpx2.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        max_request_bytes: int = MAX_REQUEST_BYTES,
    ) -> None:
        """Keep the connection; nothing is sent yet."""
        self._engine = engine
        self._base_url = base_url.rstrip("/")
        self._public_key = public_key
        self._secret_key = secret_key
        self._client = make_client(transport)
        self._clock = clock
        self._max_bytes = max_request_bytes
        self._failures = 0
        self._resume_at = 0.0

    def recover(self) -> None:
        """Settle what a killed sender left in `sending`; call once, before `send_due`."""
        with store.write_session(self._engine) as session:
            for table, state in ((outbox_table, "uncertain"), (score_table, "pending")):
                session.execute(
                    sa.update(table).where(table.c.state == "sending").values(state=state)
                )

    def send_due(self) -> int:
        """Send what is pending, spans first, and count what became `sent`."""
        sent = 0
        try:
            for send_batch in (self._send_spans, self._send_scores):
                while self._clock() >= self._resume_at:
                    count = send_batch()
                    if count is None:
                        break
                    sent += count
        except Exception as error:
            _log.warning("telemetry: sending stopped (%s)", type(error).__name__)
        return sent

    def close(self) -> None:
        """Close the connection; the engine stays open."""
        self._client.close()

    def _send_spans(self) -> int | None:
        """Send one batch of spans; `None` when nothing is pending."""
        query = (
            sa.select(outbox_table.c.span, span_table.c.body)
            .join_from(outbox_table, span_table)
            .where(outbox_table.c.state == "pending")
            .order_by(outbox_table.c.span)
        )
        # Serialized requests that follow each other read as one request with all their spans.
        claimed = self._claim(
            outbox_table, outbox_table.c.span, query, lambda row: bytes(row.body), framing=0
        )
        if claimed is None:
            return None
        token, bodies = claimed
        if not bodies:
            return 0
        outcome = self._post(
            _TRACES,
            b"".join(bodies),
            {"content-type": "application/x-protobuf", "x-langfuse-ingestion-version": "4"},
            len(bodies),
            _rejected_spans,
        )
        return self._settle(outbox_table, token, outcome.spans, outcome, len(bodies))

    def _send_scores(self) -> int | None:
        """Send one batch of scores; `None` when nothing is pending."""
        query = (
            sa.select(score_table)
            .where(score_table.c.state == "pending")
            .order_by(score_table.c.recorded_at, score_table.c.id)
        )
        claimed = self._claim(score_table, score_table.c.id, query, _score_body, framing=1)
        if claimed is None:
            return None
        token, bodies = claimed
        if not bodies:
            return 0
        outcome = self._post(
            _SCORES,
            b"[" + b",".join(bodies) + b"]",
            {"content-type": "application/json"},
            len(bodies),
            _rejected_scores,
        )
        return self._settle(score_table, token, outcome.scores, outcome, len(bodies))

    def _claim(
        self,
        table: sa.Table,
        key: sa.Column[Any],
        query: sa.Select[Any],
        encode: Callable[[sa.Row[Any]], bytes],
        *,
        framing: int,
    ) -> tuple[str, list[bytes]] | None:
        """Mark as many pending rows as fit one request as `sending`, and fail the too large.

        `framing` is the bytes around the list and after each item of it.
        """
        token = uuid.uuid4().hex
        chosen: list[Any] = []
        bodies: list[bytes] = []
        too_large: list[Any] = []
        size = framing
        with store.write_session(self._engine) as session:
            rows = session.execute(query.limit(_BATCH_ROWS)).all()
            if not rows:
                return None
            for row in rows:
                body = encode(row)
                added = len(body) + framing
                if framing + added > self._max_bytes:
                    too_large.append(row[0])
                    continue
                if size + added > self._max_bytes:
                    break
                size += added
                chosen.append(row[0])
                bodies.append(body)
            session.execute(
                sa.update(table).where(key.in_(chosen)).values(state="sending", claim=token)
            )
            if too_large:
                session.execute(sa.update(table).where(key.in_(too_large)).values(state="failed"))
                set_last_error(session, f"{len(too_large)} too large to send")
        return token, bodies

    def _post(
        self,
        path: str,
        content: bytes,
        headers: dict[str, str],
        count: int,
        rejected: Callable[[httpx2.Response], int],
    ) -> _Outcome:
        """Make one request. Nothing of an answer or an error is kept, as it may echo a key."""
        try:
            response = self._client.post(
                self._base_url + path,
                content=content,
                headers=headers,
                auth=(self._public_key.get_secret_value(), self._secret_key.get_secret_value()),
            )
        except (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout) as error:
            problem = f"no connection to Langfuse ({type(error).__name__})"
            return _Outcome("pending", "pending", problem)
        except Exception as error:
            problem = f"the request to Langfuse failed ({type(error).__name__})"
            return _Outcome("uncertain", "pending", problem)

        code = response.status_code
        problem = f"Langfuse answered {code}"
        retry_after = _retry_after(response)
        if response.is_success:
            try:
                refused = rejected(response)
            except Exception:
                problem += " with an unreadable body"
                return _Outcome("uncertain", "uncertain", problem, retry_after)
            if refused <= 0:
                return _Outcome("sent", "sent")
            state: State = "failed" if refused >= count else "uncertain"
            problem += f" and rejected {refused} of {count}"
            return _Outcome(state, state, problem, retry_after)
        if code in (401, 429):
            return _Outcome("pending", "pending", problem, retry_after)
        if response.is_server_error:
            return _Outcome("uncertain", "pending", problem, retry_after)
        return _Outcome("failed", "failed", problem, retry_after)

    def _settle(
        self, table: sa.Table, token: str, state: State, outcome: _Outcome, count: int
    ) -> int:
        """Save the outcome on the rows still claimed, pause after a problem, and count the sent."""
        if outcome.problem is None:
            self._failures = 0
        else:
            self._failures += 1
            pause = min(_FIRST_PAUSE * 2 ** (self._failures - 1), _LONGEST_PAUSE)
            self._resume_at = self._clock() + max(pause, outcome.retry_after)
            _log.warning("telemetry: %s", outcome.problem)
        with store.write_session(self._engine) as session:
            session.execute(
                sa.update(table)
                .where(table.c.claim == token, table.c.state == "sending")
                .values(state=state)
            )
            set_last_error(session, outcome.problem)
        return count if state == "sent" else 0


def _retry_after(response: httpx2.Response) -> int:
    """The seconds to wait that Langfuse asks for, or 0."""
    after = response.headers.get("retry-after", "")
    # More digits than any real pause has would not even parse.
    return int(after) if after.isdecimal() and len(after) <= 9 else 0


def make_sender(
    settings: Settings,
    engine: sa.Engine,
    *,
    environ: Mapping[str, str] = os.environ,
    transport: httpx2.BaseTransport | None = None,
    clock: Callable[[], float] = time.time,
) -> Sender | None:
    """The worker's sender, or `None` if this process may not send."""
    public_key, secret_key = settings.langfuse_public_key, settings.langfuse_secret_key
    if delivery(settings, environ) != "on" or public_key is None or secret_key is None:
        return None
    return Sender(
        engine,
        base_url=settings.langfuse_base_url,
        public_key=public_key,
        secret_key=secret_key,
        transport=transport,
        clock=clock,
    )


# Comparing (AC-9)

# Langfuse's free plan allows 30 of these requests a minute, and a run needs one for each case.
_BUSY_TRIES = 5  # in a row
_BUSY_SECONDS = 120  # the longest pause that is waited for


class CompareError(Exception):
    """There is no such run here, or Langfuse did not give an answer that can be read."""


@dataclass(frozen=True)
class Comparison:
    """Each queued span of a run in exactly one group, and the total costs."""

    doubled: tuple[StoredSpan, ...]
    uncertain: tuple[StoredSpan, ...]
    missing: tuple[StoredSpan, ...]
    cost_differs: tuple[StoredSpan, ...]
    matching: tuple[StoredSpan, ...]
    local_cost_nusd: int
    langfuse_cost_usd: Decimal


def _ask(
    client: httpx2.Client,
    url: str,
    params: Mapping[str, str],
    auth: tuple[str, str],
    sleep: Callable[[float], None],
) -> httpx2.Response:
    """One page. If there were too many requests, ask again after the pause Langfuse wants."""
    for _ in range(_BUSY_TRIES):
        response = client.get(url, params=params, auth=auth)
        pause = max(1, _retry_after(response))
        if response.status_code != 429 or pause > _BUSY_SECONDS:
            return response
        sleep(pause)
    return client.get(url, params=params, auth=auth)


def _observed_costs(
    client: httpx2.Client,
    url: str,
    auth: tuple[str, str],
    trace_id: str,
    sleep: Callable[[float], None],
) -> list[tuple[str, Decimal]]:
    """The ID and cost of every observation of a trace, from all pages."""
    found: list[tuple[str, Decimal]] = []
    params = {"traceId": trace_id, "fields": "core,usage", "limit": "1000"}
    while True:
        response = _ask(client, url, params, auth, sleep)
        if response.status_code != 200:
            raise CompareError(f"Langfuse answered {response.status_code}")
        page = json.loads(response.content, parse_float=Decimal)
        for one in page["data"]:
            if one["traceId"] == trace_id:
                found.append((one["id"], Decimal(one.get("totalCost") or 0)))
        cursor = page["meta"].get("cursor")
        if cursor is None:
            return found
        params["cursor"] = cursor


def compare_run(
    engine: sa.Engine,
    *,
    run_id: str,
    base_url: str,
    public_key: SecretStr,
    secret_key: SecretStr,
    transport: httpx2.BaseTransport | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> Comparison:
    """Compare the queued spans of a run with what Langfuse has; only reads."""
    local = [span for span in read_spans(engine, run_id=run_id) if span.state is not None]
    if not local:
        raise CompareError(f"no queued spans of run {run_id} here")
    url = base_url.rstrip("/") + _OBSERVATIONS
    auth = (public_key.get_secret_value(), secret_key.get_secret_value())
    there: defaultdict[tuple[str, str], list[Decimal]] = defaultdict(list)
    try:
        with make_client(transport) as client:
            for trace_id in dict.fromkeys(span.trace_id for span in local):
                for span_id, cost in _observed_costs(client, url, auth, trace_id, sleep):
                    there[trace_id, span_id].append(cost)
    except CompareError:
        raise
    except Exception as error:
        # The cause is dropped, as its text may hold a key.
        raise CompareError(f"Langfuse gave no readable answer ({type(error).__name__})") from None

    groups: defaultdict[str, list[StoredSpan]] = defaultdict(list)
    local_cost, there_cost = 0, Decimal(0)
    for span in local:
        costs = there.get((span.trace_id, span.span_id), [])
        cost_nusd = span.attributes.get("cost_nusd", 0)
        local_cost += cost_nusd
        there_cost += sum(costs, Decimal(0))
        if len(costs) > 1:
            group = "doubled"
        elif span.state == "uncertain":
            group = "uncertain"
        elif not costs:
            group = "missing"
        elif abs(costs[0] - Decimal(cost_nusd).scaleb(-9)) > _COST_TOLERANCE:
            group = "cost_differs"
        else:
            group = "matching"
        groups[group].append(span)
    return Comparison(
        doubled=tuple(groups["doubled"]),
        uncertain=tuple(groups["uncertain"]),
        missing=tuple(groups["missing"]),
        cost_differs=tuple(groups["cost_differs"]),
        matching=tuple(groups["matching"]),
        local_cost_nusd=local_cost,
        langfuse_cost_usd=there_cost,
    )
