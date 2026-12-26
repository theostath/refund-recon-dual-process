"""A second process for the tests. The first argument names what it does."""

import os
import sys
from pathlib import Path
from typing import NoReturn

import httpx2
from opentelemetry import trace
from t09_support import RUN, Clock, FakeLangfuse, emit, make_sender, make_settings

from recon import store, tracing
from recon.telemetry import bind, save_traceparent, start_telemetry

EXIT_CODE = 9


def _wait() -> None:
    """Say that everything is loaded, and wait for the start signal."""
    print("ready", flush=True)
    sys.stdin.readline()


def write(name: str, count: str) -> None:
    """Store spans while another process does the same, and print a pseudonym."""
    _wait()
    telemetry = start_telemetry(make_settings())
    print(telemetry.pseudonym("user:u-1"))
    for number in range(int(count)):
        with tracing.span(f"{name}-{number}", {"run_id": RUN}) as span:
            span.add_event("half way", {"number": number})
    assert telemetry.failed_writes == 0
    telemetry.close()


def send(log: str) -> None:
    """Send everything that is due to a Langfuse that writes down what it gets."""
    telemetry = start_telemetry(make_settings())
    langfuse = FakeLangfuse()
    sender = make_sender(telemetry, langfuse, Clock(), max_request_bytes=4_000)
    _wait()
    sender.send_due()
    Path(log).write_text("\n".join(one for batch in langfuse.batches for one in batch))
    telemetry.close()


def die() -> None:
    """Save the case's trace, and be killed while a request is under way."""

    def killed(_request: httpx2.Request) -> NoReturn:
        os._exit(EXIT_CODE)

    settings = make_settings()
    telemetry = start_telemetry(settings)
    with (
        bind(run_id=RUN, case_id="case-1"),
        tracing.span("investigate"),
        store.write_session(store.make_engine(settings.app_db_path)) as session,
    ):
        print(save_traceparent(session, run_id=RUN, case_id="case-1"), flush=True)
    make_sender(telemetry, FakeLangfuse([killed]), Clock()).send_due()


def dbos() -> None:
    """Run a real workflow with DBOS's own spans, and a library that uses the global provider."""
    telemetry = start_telemetry(make_settings())
    trace.set_tracer_provider(telemetry.provider)
    from dbos import DBOS, SetWorkflowID

    url = f"sqlite:///{Path('dbos.sqlite').as_posix()}"
    DBOS(config={"name": "t09", "system_database_url": url, "enable_otlp": True})

    @DBOS.step()
    def step() -> None:
        emit("ours")

    @DBOS.workflow()
    def workflow() -> None:
        step()

    DBOS.launch()
    with SetWorkflowID(f"case:{RUN}:case-1"):
        workflow()
    DBOS.destroy()
    with trace.get_tracer("some.library").start_as_current_span("theirs", attributes={"x": 1}):
        pass
    telemetry.close()


if __name__ == "__main__":
    {"write": write, "send": send, "die": die, "dbos": dbos}[sys.argv[1]](*sys.argv[2:])
