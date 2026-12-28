"""The console: one web app for the page, its API and the outside interfaces."""

from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Protocol, cast

import sqlalchemy as sa
from fastapi import FastAPI

from recon import store
from recon.config import Settings
from recon.console.errors import add_handlers
from recon.console.middleware import Gate
from recon.console.reads import Steps
from recon.console.routes import Console, router
from recon.facts import RefundCase, compute_facts
from recon.generate import load_served
from recon.interfaces import load_interfaces
from recon.service import Service
from recon.supervisor import Supervisor
from recon.telemetry import start_telemetry


@dataclass(frozen=True)
class Shared:
    """What an outside interface gets from the console."""

    settings: Settings
    service: Service
    engine: sa.Engine  # the application database
    hosts: frozenset[str]
    cases: Mapping[str, RefundCase]  # those that are served, by ID


class Mountable(Protocol):
    """A module of `recon.interfaces`."""

    def mount(self, app: FastAPI, shared: Shared) -> AbstractAsyncContextManager[object] | None:
        """Add the interface's routes; what it returns is entered while the app runs."""
        ...


def create_app(
    settings: Settings,
    *,
    supervisor: Supervisor | None = None,
    cases: Sequence[RefundCase] | None = None,
    interfaces: Sequence[Mountable] | None = None,
    port: int = 8000,
    saved_cases: Collection[str] | None = None,
) -> FastAPI:
    """Build the console; it opens no socket and starts no worker.

    `saved_cases` are those that replay has saved answers for, or `None` if nobody knows.
    """
    known = load_served() if cases is None else cases
    service = Service(settings, cases=known)
    engine = store.make_engine(settings.app_db_path)
    console = Console(
        settings=settings,
        service=service,
        engine=engine,
        supervisor=Supervisor(settings) if supervisor is None else supervisor,
        cases={case.id: case for case in known},
        steps=Steps(settings),
        clear_cases=[case.id for case in known if compute_facts(case).clear_match],
        saved_cases=saved_cases,
    )
    shared = Shared(
        settings=settings,
        service=service,
        engine=engine,
        hosts=frozenset({f"127.0.0.1:{port}", f"localhost:{port}"}),
        cases=console.cases,
    )
    running: list[AbstractAsyncContextManager[object]] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Trace and run the interfaces, and in the end let everything go but the worker."""
        try:
            console.telemetry = start_telemetry(settings)
            async with AsyncExitStack() as stack:
                for interface in running:
                    await stack.enter_async_context(interface)
                yield
        finally:
            if console.telemetry is not None:
                console.telemetry.close()
            service.close()
            console.steps.close()
            engine.dispose()

    app = FastAPI(
        title="Refund reconciliation",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,
        telemetry={"tracing": False, "metrics": False, "logs": False, "auto_configure": False},
    )
    app.state.console = console
    app.add_middleware(Gate, engine=engine, hosts=shared.hosts)
    add_handlers(app)
    app.include_router(router)
    if interfaces is None:
        interfaces = cast("Sequence[Mountable]", load_interfaces())
    for interface in interfaces:
        manager = interface.mount(app, shared)
        if manager is not None:
            running.append(manager)
    return app
