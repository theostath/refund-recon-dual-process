"""Spans on a provider of our own, switched off until `enable` is called."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.sampling import ALWAYS_ON
from opentelemetry.trace import Link, Span, SpanContext
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

TRACER_NAME = "recon"

_PROPAGATOR = TraceContextTextMapPropagator()
_provider: TracerProvider | None = None


def enable(*processors: SpanProcessor) -> TracerProvider:
    """Switch tracing on with a new provider; OpenTelemetry's global one is left alone."""
    global _provider
    disable()
    provider = TracerProvider(sampler=ALWAYS_ON)
    for processor in processors:
        provider.add_span_processor(processor)
    _provider = provider
    return provider


def disable() -> None:
    """Switch tracing off and shut the provider down."""
    global _provider
    provider, _provider = _provider, None
    if provider is not None:
        provider.shutdown()


def _remote(traceparent: str) -> SpanContext | None:
    """The span context in a W3C `traceparent` string, or `None` if it is malformed."""
    context = _PROPAGATOR.extract({"traceparent": traceparent}, context=Context())
    found = trace.get_current_span(context).get_span_context()
    return found if found.is_valid else None


@contextmanager
def span(
    name: str,
    attributes: Mapping[str, str | int | float | bool] | None = None,
    *,
    parent: str | None = None,
    link: str | None = None,
) -> Iterator[Span]:
    """Run a block in a span: a child of the current one, of `parent`, or a root for `link`."""
    if _provider is None:
        yield trace.INVALID_SPAN
        return
    context: Context | None = None
    links: list[Link] = []
    if link is not None:
        # A new root even when the caller's string is unusable.
        context = Context()
        caller = _remote(link)
        if caller is not None:
            links.append(Link(caller))
    elif parent is not None:
        saved = _remote(parent)
        if saved is not None:
            context = trace.set_span_in_context(trace.NonRecordingSpan(saved))
    tracer = _provider.get_tracer(TRACER_NAME)
    with tracer.start_as_current_span(
        name, context=context, links=links, attributes=attributes
    ) as started:
        yield started


def current_traceparent() -> str | None:
    """The current span as a W3C `traceparent`; `None` when off or outside a span."""
    if _provider is None:
        return None
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier)
    return carrier.get("traceparent")
