"""`recon serve`: the console on this machine, and the worker beside it."""

import argparse
import asyncio
import logging
import socket
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import sqlalchemy as sa
import uvicorn

from recon import identity, store
from recon.cli.worker import delay_seconds
from recon.config import Settings, load_settings

_HOST = "127.0.0.1"
_DEFAULT_PORT = 8000
_CLOSE_SECONDS = 5  # an answer that streams would hold up the end for ever


class _OneLine(logging.Formatter):
    """Says where an error came from and its type; its text and traceback can have a path or key."""

    def format(self, record: logging.LogRecord) -> str:
        """One line for a person."""
        kind = record.exc_info[0] if record.exc_info else None
        return f"recon: an error in {record.name}" + (f" ({kind.__name__})" if kind else "")


class _Server(uvicorn.Server):
    """A server that does something once it answers."""

    def __init__(self, config: uvicorn.Config, ready: Callable[[], None]) -> None:
        """`ready` runs in a thread of its own, so that it may take its time."""
        super().__init__(config)
        self._ready = ready

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        """Start, and then tell."""
        await super().startup(sockets)
        await asyncio.to_thread(self._ready)


def _port(text: str) -> int:
    """A port from the command line."""
    port = int(text)
    if not 0 <= port <= 65_535:
        raise ValueError(text)
    return port


def _say(text: str) -> None:
    """Something for the person that is not one of the printed lines."""
    print(f"recon: {text}", file=sys.stderr, flush=True)


def _has_accounts(settings: Settings) -> bool:
    """Whether anybody could sign in."""
    engine = store.make_engine(settings.app_db_path)
    try:
        with store.read_session(engine) as session:
            return bool(identity.list_users(session))
    finally:
        engine.dispose()


def _serve(args: argparse.Namespace) -> int:
    """Run the console until Ctrl+C, which leaves the worker alone."""
    settings = None
    try:
        try:
            settings = load_settings(Path(".env"))
        except ValueError as error:
            _say(str(error))
            return 1
        return _run(args, settings)
    except KeyboardInterrupt:
        _say_goodbye(settings)
        return 0
    except (OSError, sa.exc.SQLAlchemyError) as error:
        _say(f"a file could not be used ({type(error).__name__})")
    except Exception as error:
        _say(f"the console could not run ({type(error).__name__})")
    return 1


def _say_goodbye(settings: Settings | None) -> None:
    """Name the worker that goes on."""
    from recon.worker import running_worker

    process_id = None if settings is None else running_worker(settings)
    if process_id is None:
        _say("the console has ended; no worker is running")
    else:
        _say(f"the console has ended; the worker goes on as process {process_id}")


def _run(args: argparse.Namespace, settings: Settings) -> int:
    """Listen, make the console, and serve it; the exit code if it ends without Ctrl+C."""
    try:
        listener = socket.create_server((_HOST, args.port))
    except OSError as error:
        _say(f"port {args.port} on {_HOST} cannot be used ({type(error).__name__})")
        return 1
    with closing(listener):
        # Slow to import, and only needed here.
        from recon.console.app import create_app
        from recon.demo import RECORDINGS, saved_cases
        from recon.supervisor import Supervisor, WorkerFailed

        handler = logging.StreamHandler()
        handler.setLevel(logging.ERROR)
        handler.setFormatter(_OneLine())
        logging.getLogger().addHandler(handler)
        supervisor = Supervisor(
            settings,
            recordings=args.recordings or RECORDINGS,
            replay_delay_seconds=args.replay_delay,
        )
        port = listener.getsockname()[1]
        saved = None if args.recordings else saved_cases()
        app = create_app(settings, supervisor=supervisor, port=port, saved_cases=saved)

        def worker() -> str:
            """Start a worker if that is wanted, and describe the one that runs."""
            if args.no_worker:
                found, new = supervisor.running(), False
            else:
                try:
                    started = supervisor.start()
                except WorkerFailed as error:
                    _say(str(error))
                    return "none"
                found, new = started.process_id, started.new
            if found is None:
                return "none"
            return f"process {found}, {'started' if new else 'already running'}"

        def ready() -> None:
            """Print the lines; the worker comes after the console has made every database."""
            print(f"Mode: {settings.model_mode}", flush=True)
            if not _has_accounts(settings):
                _say("there is no account yet; `recon users demo` creates some")
            print(f"Worker: {worker()}", flush=True)
            print(f"Console: http://{_HOST}:{port}", flush=True)

        config = uvicorn.Config(
            app,
            lifespan="on",
            log_config=None,
            access_log=False,
            proxy_headers=False,
            server_header=False,
            timeout_graceful_shutdown=_CLOSE_SECONDS,
        )
        try:
            _Server(config, ready).run(sockets=[listener])
        except SystemExit:  # uvicorn's way to say that the start failed
            _say("the console could not start")
            return 1
    return 0


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """Add `recon serve`."""
    parser = subparsers.add_parser("serve", help="open the console on this machine")
    parser.add_argument(
        "--port",
        type=_port,
        default=_DEFAULT_PORT,
        help="0 takes a free one; default: %(default)s",
    )
    parser.add_argument(
        "--no-worker", action="store_true", help="start no worker, only look at what is there"
    )
    parser.add_argument(
        "--recordings", type=Path, metavar="DIR", help="folder of recorded model answers"
    )
    parser.add_argument(
        "--replay-delay",
        type=delay_seconds,
        default=0.0,
        metavar="SECONDS",
        help="how long each recorded answer takes",
    )
    parser.set_defaults(handler=_serve)
