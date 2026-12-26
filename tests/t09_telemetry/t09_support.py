"""A fake Langfuse and builders for the T9 tests.

The fake replaces the HTTP transport. Sources of its shapes, read on 2026-12-26:

- Traces, scores and observations: https://cloud.langfuse.com/generated/api/openapi.yml, with
  https://langfuse.com/integrations/native/opentelemetry.md and
  https://langfuse.com/docs/api-and-data-platform/features/public-api.md.
- Resending a score: https://langfuse.com/faq/all/tracing-data-updates.md.
- Limits and Retry-After: https://langfuse.com/faq/all/api-limits.md.
- OTLP/JSON and partial success: the OTLP specification, docs/specification.md in
  https://github.com/open-telemetry/opentelemetry-proto.
"""

import base64
import gzip
import io
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa
from google.protobuf.json_format import ParseDict
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.trace.v1.trace_pb2 import Span as ProtoSpan
from pydantic import SecretStr

from recon import outbox, store, telemetry, tracing
from recon.config import Settings

BASE_URL = "https://langfuse.example"
PUBLIC_KEY = "pk-lf-5d1c77aa-public"
SECRET_KEY = "sk-lf-0b9e42cc-secret"
OPENROUTER_KEY = "sk-or-v1-77ab10-openrouter"
TYPESAFE_KEY = "ts-91fe03-typesafe"
BASIC = base64.b64encode(f"{PUBLIC_KEY}:{SECRET_KEY}".encode()).decode()

START = 1_780_315_200.0  # 2026-06-01 12:00 UTC
RUN = "run-1"
CASE = "case-1"
HAIKU = "anthropic/claude-haiku-5.5"
STATES = ("pending", "sending", "sent", "uncertain", "failed")

type Answer = httpx2.Response | Exception | Callable[[httpx2.Request], httpx2.Response]


@dataclass
class Clock:
    """A clock that moves only when told to."""

    now: float = START

    def __call__(self) -> float:
        return self.now


@dataclass
class Stored:
    """Langfuse keeps what it was sent, and then gives this answer."""

    answer: Answer


# OTLP


def _with_binary_ids(value: Any) -> Any:  # noqa: ANN401 - any JSON
    """OTLP/JSON with its hex IDs in base64, as protobuf's own JSON mapping wants them."""
    if isinstance(value, list):
        return [_with_binary_ids(item) for item in value]
    if not isinstance(value, dict):
        return value
    found = {}
    for name, item in value.items():
        if name in ("traceId", "spanId", "parentSpanId") and item:
            assert re.fullmatch(r"[0-9a-fA-F]{16}([0-9a-fA-F]{16})?", item), f"{name} is not hex"
            found[name] = base64.b64encode(bytes.fromhex(item)).decode()
        else:
            assert name not in ("kind", "code") or isinstance(item, int), f"{name} is not a number"
            found[name] = _with_binary_ids(item)
    return found


def parse_otlp_json(text: str | bytes) -> ExportTraceServiceRequest:
    """Read OTLP/JSON strictly; an unknown field is an error."""
    return ParseDict(_with_binary_ids(json.loads(text)), ExportTraceServiceRequest())


def spans_in(message: ExportTraceServiceRequest) -> list[ProtoSpan]:
    """The spans of a message."""
    return [
        span
        for resource in message.resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]


def attributes_of(span: ProtoSpan) -> dict[str, Any]:
    """The plain attributes of a span."""
    return {
        item.key: getattr(item.value, item.value.WhichOneof("value")) for item in span.attributes
    }


def exported(engine: sa.Engine) -> list[ExportTraceServiceRequest]:
    """The export, parsed; each line holds one span."""
    out = io.StringIO()
    count = telemetry.export_spans(engine, out)
    text = out.getvalue()
    lines = text.splitlines()
    assert count == len(lines)
    assert text.endswith("\n") or not lines
    messages = [parse_otlp_json(line) for line in lines]
    assert all(len(spans_in(message)) == 1 for message in messages)
    return messages


def exported_spans(engine: sa.Engine) -> dict[str, ProtoSpan]:
    """The exported spans, by name."""
    return {span.name: span for message in exported(engine) for span in spans_in(message)}


# Langfuse


def _iso(nanoseconds: int) -> str:
    return datetime.fromtimestamp(nanoseconds / 1e9, UTC).isoformat().replace("+00:00", "Z")


def observation(span: ProtoSpan) -> dict[str, Any]:
    """A span as the Observations API v2 gives it back, with the core and usage groups."""
    attributes = attributes_of(span)
    cost = json.loads(attributes.get("langfuse.observation.cost_details", "null"))
    usage = json.loads(attributes.get("langfuse.observation.usage_details", "null"))
    return {
        "id": span.span_id.hex(),
        "traceId": span.trace_id.hex(),
        "startTime": _iso(span.start_time_unix_nano),
        "endTime": _iso(span.end_time_unix_nano),
        "projectId": "project-1",
        "parentObservationId": span.parent_span_id.hex() or None,
        "type": attributes.get("langfuse.observation.type", "span").upper(),
        "modelId": None,
        "inputPrice": None,
        "outputPrice": None,
        "totalPrice": None,
        "sessionId": attributes.get("langfuse.session.id"),  # basic group; removed below
        "usageDetails": usage or {},
        "costDetails": cost or {},
        "totalCost": cost["total"] if cost else None,
        "usagePricingTierName": None,
    }


_BASIC = ("sessionId",)
_USAGE = ("usageDetails", "costDetails", "totalCost", "usagePricingTierName")


@dataclass
class FakeLangfuse:
    """Answers with `answers` in order, and then accepts everything."""

    answers: list[Answer | Stored] = field(default_factory=list)
    requests: list[httpx2.Request] = field(default_factory=list)
    batches: list[list[str]] = field(default_factory=list)  # span IDs of every trace request
    score_batches: list[list[dict[str, Any]]] = field(default_factory=list)
    observations: list[dict[str, Any]] = field(default_factory=list)
    page_size: int = 1000
    empty_first_page: bool = False
    protobuf_answers: bool = False

    @property
    def transport(self) -> httpx2.MockTransport:
        """The transport to give to a sender."""
        return httpx2.MockTransport(self.handle)

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        """Answer a request. A wrong one fails the test, even inside a sender that never raises."""
        self.requests.append(request)
        try:
            return self._route(request)
        except (AssertionError, KeyError, ValueError) as error:
            pytest.fail(f"not as documented: {error!r}")

    def _route(self, request: httpx2.Request) -> httpx2.Response:
        """Check a request against the documentation, and answer it."""
        if request.headers.get("authorization") != f"Basic {BASIC}":
            pytest.fail("the request has no Basic auth with the two keys")
        where = (request.method, str(request.url.copy_with(query=None)))
        if where == ("GET", f"{BASE_URL}/api/public/v2/observations"):
            return self._answer(lambda: None, lambda: self._page(request))
        if where == ("POST", f"{BASE_URL}/api/public/otel/v1/traces"):
            spans = self._spans(request)
            self.batches.append([span.span_id.hex() for span in spans])
            return self._answer(
                lambda: self.observations.extend(observation(span) for span in spans),
                self._accepted_spans,
            )
        if where == ("POST", f"{BASE_URL}/api/public/scores"):
            assert request.headers["content-type"].startswith("application/json")
            scores = json.loads(body_of(request))
            assert isinstance(scores, list), "the scores endpoint takes a list"
            self.score_batches.append(scores)
            return self._answer(
                lambda: None, lambda: httpx2.Response(202, json={"message": "Accepted"})
            )
        pytest.fail(f"unknown endpoint: {where}")

    def _answer(
        self, keep: Callable[[], None], usual: Callable[[], httpx2.Response]
    ) -> httpx2.Response:
        """The next prepared answer, or the usual one."""
        request = self.requests[-1]
        if not self.answers:
            keep()
            return usual()
        answer = self.answers.pop(0)
        if isinstance(answer, Stored):
            keep()
            answer = answer.answer
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx2.Response) else answer(request)

    def _spans(self, request: httpx2.Request) -> list[ProtoSpan]:
        """The spans of a trace request, in either encoding."""
        assert request.headers.get("x-langfuse-ingestion-version") == "4"
        kind = request.headers["content-type"].split(";")[0]
        if kind == "application/json":
            message = parse_otlp_json(body_of(request))
        else:
            assert kind == "application/x-protobuf"
            message = ExportTraceServiceRequest.FromString(body_of(request))
        spans = spans_in(message)
        assert spans, "an empty envelope must not be sent"
        return spans

    def _accepted_spans(self) -> httpx2.Response:
        """Full success: `{}` as in Langfuse's schema, or an empty protobuf message."""
        return otlp_answer(None, protobuf=self.protobuf_answers)

    def _page(self, request: httpx2.Request) -> httpx2.Response:
        """One page of the Observations API v2."""
        query = dict(request.url.params)
        known = {"fields", "limit", "cursor", "traceId", "sessionId", "filter"}
        known |= {"fromStartTime", "toStartTime"}
        assert set(query) <= known, f"the fake does not know {set(query) - known}"
        limit = int(query.get("limit", 50))
        assert 1 <= limit <= 1000
        found = [one for one in self.observations if _matches(one, query)]
        found.sort(key=lambda one: str(one["startTime"]), reverse=True)
        if "cursor" not in query and self.empty_first_page:
            meta = {"cursor": _cursor(0), "comment": "continue until the cursor is absent"}
            return httpx2.Response(200, json={"data": [], "meta": meta})
        first = int(base64.b64decode(query["cursor"])) if "cursor" in query else 0
        size = min(limit, self.page_size)
        groups = query.get("fields", "core,basic").split(",")
        hidden = (() if "basic" in groups else _BASIC) + (() if "usage" in groups else _USAGE)
        data = [
            {name: value for name, value in one.items() if name not in hidden}
            for one in found[first : first + size]
        ]
        rest = first + size < len(found)
        meta = {"cursor": _cursor(first + size)} if rest else {}
        return httpx2.Response(200, json={"data": data, "meta": meta})


def _cursor(offset: int) -> str:
    return base64.b64encode(str(offset).encode()).decode()


def _matches(one: dict[str, Any], query: dict[str, str]) -> bool:
    """Apply the documented filters that a comparison may use."""
    if "traceId" in query and one["traceId"] != query["traceId"]:
        return False
    if "sessionId" in query and one["sessionId"] != query["sessionId"]:
        return False
    if "fromStartTime" in query and _time(one["startTime"]) < _time(query["fromStartTime"]):
        return False
    if "toStartTime" in query and _time(one["startTime"]) >= _time(query["toStartTime"]):
        return False
    for condition in json.loads(query.get("filter", "[]")):
        assert condition["column"] in ("traceId", "sessionId"), f"unknown to the fake: {condition}"
        wanted = {
            ("stringOptions", "any of"): condition["value"],
            ("string", "="): [condition["value"]],
        }[condition["type"], condition["operator"]]
        if one[condition["column"]] not in wanted:
            return False
    return True


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


def otlp_answer(
    rejected: int | None, message: str = "", *, protobuf: bool = False
) -> httpx2.Response:
    """A 200 of the traces endpoint; `None` leaves out the partial success."""
    if protobuf:
        answer = ExportTraceServiceResponse()
        if rejected is not None:
            answer.partial_success.rejected_spans = rejected
            answer.partial_success.error_message = message
        headers = {"content-type": "application/x-protobuf"}
        return httpx2.Response(200, content=answer.SerializeToString(), headers=headers)
    if rejected is None:
        return httpx2.Response(200, json={})
    # A 64-bit integer is a string in protobuf's JSON.
    partial = {"rejectedSpans": str(rejected), "errorMessage": message}
    return httpx2.Response(200, json={"partialSuccess": partial})


def body_of(request: httpx2.Request) -> bytes:
    """The uncompressed body of a request."""
    if request.headers.get("content-encoding") == "gzip":
        return gzip.decompress(request.content)
    assert "content-encoding" not in request.headers
    return request.content


# Builders


def make_settings(**changes: Any) -> Settings:  # noqa: ANN401 - any field
    """Settings with four fake keys; the data folder comes from the environment."""
    values: dict[str, Any] = {
        "typesafe_api_key": TYPESAFE_KEY,
        "openrouter_api_key": OPENROUTER_KEY,
        "langfuse_public_key": PUBLIC_KEY,
        "langfuse_secret_key": SECRET_KEY,
        "langfuse_base_url": BASE_URL,
    }
    return Settings(**(values | changes))


def make_sender(
    from_telemetry: telemetry.Telemetry,
    langfuse: FakeLangfuse,
    clock: Clock,
    **changes: Any,  # noqa: ANN401 - any argument
) -> outbox.Sender:
    """A sender to the fake Langfuse."""
    values: dict[str, Any] = {
        "base_url": BASE_URL,
        "public_key": SecretStr(PUBLIC_KEY),
        "secret_key": SecretStr(SECRET_KEY),
        "transport": langfuse.transport,
        "clock": clock,
    }
    return outbox.Sender(from_telemetry.engine, **(values | changes))


def emit(name: str, **attributes: str | int | float | bool) -> str:
    """End one span of the usual case, and give its ID."""
    with tracing.span(name, {"run_id": RUN, "case_id": CASE} | attributes) as span:
        return format(span.get_span_context().span_id, "016x")


def span_states(engine: sa.Engine, run_id: str = RUN) -> dict[str, str | None]:
    """The outbox state of each span of a run, by name."""
    return {span.name: span.state for span in telemetry.read_spans(engine, run_id=run_id)}


def score_counts(engine: sa.Engine) -> dict[str, int]:
    """The states that some score is in."""
    return {name: n for name, n in telemetry.read_status(engine).score_states.items() if n}


def row_count(engine: sa.Engine, table: str) -> int:
    """The number of rows in a table of the telemetry store."""
    with engine.connect() as connection:
        return connection.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one()  # noqa: S608


def add_attempt(app: sa.Engine, attempt_id: str = "attempt-1", **changes: Any) -> None:  # noqa: ANN401
    """Save a completed System 2 attempt, as T5 does."""
    row: dict[str, Any] = {
        "id": attempt_id,
        "workflow_id": f"case:{RUN}:{CASE}",
        "purpose": "investigate",
        "turn": 1,
        "revision": 0,
        "output_try": 0,
        "request_hash": "ab" * 32,
        "attempt_number": 1,
        "run_id": RUN,
        "case_id": CASE,
        "process_id": 4242,
        "mode": "live",
        "status": "completed",
        "provider": "openrouter",
        "model": HAIKU,
        "served_model": f"{HAIKU}-20261001",
        "served_provider": "Anthropic",
        "input_tokens": 326,
        "output_tokens": 57,
        "reserve_nusd": 1_100_000,
        "cost_nusd": 61_100,
        "response": {"choices": [{"message": {"content": "Ελλιπής επιστροφή."}}]},
        "started_at": int(START * 1000),
        "finished_at": int(START * 1000) + 1500,
    }
    with store.write_session(app) as session:
        session.execute(sa.insert(store.attempts).values(**(row | changes)))


def add_case(app: sa.Engine, run_id: str = RUN, case_id: str = CASE) -> None:
    """Save a run with one case."""
    with store.write_session(app) as session:
        store.create_run(
            session,
            run_id=run_id,
            kind="full",
            started_by="user:u-1",
            snapshot=Settings().snapshot(),
            case_ids=[case_id],
        )


def files_of(engine: sa.Engine) -> bytes:
    """Everything the telemetry store has on disk, with its write-ahead log."""
    assert engine.url.database is not None
    return b"".join(
        path.read_bytes()
        for suffix in ("", "-wal")
        if (path := Path(engine.url.database + suffix)).exists()
    )
