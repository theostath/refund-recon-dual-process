"""Starts, finds and kills the worker of a data folder, for the console.

Several consoles may do so at once: the lock of the data folder decides which worker stays.
"""

import os
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import sqlalchemy as sa
from pydantic import SecretStr

from recon import store
from recon.config import Settings
from recon.worker import running_worker

if sys.platform == "win32":
    import _winapi
    import ctypes
    from ctypes import wintypes
else:
    import select

# The settings that only a worker with live models is given.
_LIVE_SETTINGS = (
    "typesafe_api_key",
    "openrouter_api_key",
    "budget_usd",
    "langfuse_public_key",
    "langfuse_secret_key",
    "langfuse_base_url",
)

_START_SECONDS = 60  # reached only if something is wrong
_DATABASE_SECONDS = 5
_POLL_SECONDS = 0.05

# `-P` keeps the data folder, in which it runs, off the import path.
_WORKER = (sys.executable, "-P", "-c", "import sys; from recon.cli import main; sys.exit(main())")


class NoWorker(Exception):
    """No worker runs on this data folder."""


class WorkerFailed(Exception):
    """The worker could not start; the message is for a person."""


@dataclass(frozen=True)
class Started:
    """The worker that runs after a start, and whether this start made it."""

    process_id: int
    new: bool


class Supervisor:
    """The worker of one data folder, whoever started it; may be used from several threads."""

    def __init__(
        self,
        settings: Settings,
        *,
        recordings: Path | None = None,
        replay_delay_seconds: float = 0,
        command: Sequence[str] | None = None,
    ) -> None:
        """Start nothing yet; `command` is run instead of `recon worker`."""
        # The worker runs in another folder than we do.
        folder = settings.data_dir.resolve()
        self._settings = settings.model_copy(update={"data_dir": folder})
        if command is None:
            command = [*_WORKER, "worker", "--replay-delay", str(replay_delay_seconds)]
            if recordings is not None:
                command += ["--recordings", str(recordings.resolve())]
        self._command = list(command)
        self._starting = threading.Lock()
        # Kept, because on Linux an ended child stays in the process table until it is looked at.
        self._process: subprocess.Popen[bytes] | None = None

    def running(self) -> int | None:
        """The process ID of the worker, or `None` if there is none."""
        return running_worker(self._settings)

    def start(self) -> Started:
        """Give the worker that runs, or start one and wait until it has the data folder.

        Raises `WorkerFailed`. What was started is then ended, and never becomes a worker later.
        """
        with self._starting:
            found = self._settled()
            if found is not None:
                return Started(found, new=False)
            process = self._process = self._launch()
            try:
                return self._decided(process)
            except BaseException:
                # On Windows this can be the launcher of the environment; Python ends with it.
                process.kill()
                process.wait()
                raise

    def kill(self) -> int:
        """End the worker at once, without cleanup, and give its process ID; or `NoWorker`."""
        while (process_id := running_worker(self._settings)) is not None:

            def still(wanted: int = process_id) -> bool:
                return running_worker(self._settings) == wanted

            if _end(process_id, still):
                while still():
                    time.sleep(_POLL_SECONDS)
                if self._process is not None:
                    self._process.poll()
                return process_id
            time.sleep(_POLL_SECONDS)
        raise NoWorker("no worker is running")

    def _settled(self) -> int | None:
        """The worker, seen twice: at first the file can still have the ID of the one before."""
        found = running_worker(self._settings)
        while found is not None and (again := running_worker(self._settings)) != found:
            found = again
        return found

    def _launch(self) -> "subprocess.Popen[bytes]":
        """Start a process that neither Ctrl+C nor a closed terminal of ours reaches."""
        flags = 0
        if sys.platform == "win32":
            # A console of its own that nobody sees; without any, Python would open a window.
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        folder = self._settings.data_dir
        try:
            _make_database(self._settings.app_db_path)
            with (folder / "worker.log").open("ab") as log:
                return subprocess.Popen(  # noqa: S603 - our own program
                    self._command,
                    cwd=folder,
                    env=worker_environment(self._settings),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    creationflags=flags,
                    start_new_session=sys.platform != "win32",
                )
        except (OSError, sa.exc.SQLAlchemyError) as error:
            # Its text can have a path.
            raise WorkerFailed(
                f"the worker could not be started ({type(error).__name__})"
            ) from error

    def _decided(self, process: "subprocess.Popen[bytes]") -> Started:
        """Wait until the process has the data folder or has ended."""
        deadline = time.monotonic() + _START_SECONDS
        while True:
            # Read first, so that the look sees all that the process did.
            exit_code = process.poll()
            if exit_code is not None:
                found = self._settled()
                if found is not None:
                    return Started(found, new=False)
                raise WorkerFailed(
                    f"the worker ended with exit code {exit_code} before it could work; "
                    "worker.log in the data folder may say why"
                )
            found = running_worker(self._settings)
            if found is not None and _is_part_of(found, process.pid):
                return Started(found, new=True)
            if time.monotonic() > deadline:
                raise WorkerFailed(f"the worker did not start within {_START_SECONDS} seconds")
            time.sleep(_POLL_SECONDS)


def _make_database(path: Path) -> None:
    """Create the application database before a worker does.

    Two processes that switch a new file to WAL at the same moment can fail, and another console
    may be doing the same, so this is tried again for a while.
    """
    engine = store.make_engine(path)
    deadline = time.monotonic() + _DATABASE_SECONDS
    try:
        while True:
            try:
                store.init_db(engine)
                return
            except sa.exc.OperationalError:
                if time.monotonic() > deadline:
                    raise
            time.sleep(_POLL_SECONDS)
    finally:
        engine.dispose()


def worker_environment(settings: Settings) -> dict[str, str]:
    """Our environment, but with these settings alone; keys only for live models."""
    names = [field.upper() for field in Settings.model_fields] + ["RECON_DATA_DIR"]
    ours = {
        name: value
        for name, value in os.environ.items()
        if not any(name.upper() == one or name.upper().startswith(f"{one}__") for one in names)
    }
    ours |= {"RECON_DATA_DIR": str(settings.data_dir), "MODEL_MODE": settings.model_mode}
    if settings.model_mode == "live":
        for field in _LIVE_SETTINGS:
            value = getattr(settings, field)
            if isinstance(value, SecretStr):
                value = value.get_secret_value()
            if value is not None:
                ours[field.upper()] = str(value)
    return ours


# Processes


if sys.platform == "win32":
    _PROCESS_TERMINATE = 0x0001
    _SNAPSHOT_OF_PROCESSES = 0x0002
    _END_MILLISECONDS = 5_000

    class _Entry(ctypes.Structure):
        """`PROCESSENTRY32W`: one process of a snapshot."""

        _fields_ = (
            ("size", wintypes.DWORD),
            ("usage", wintypes.DWORD),
            ("process_id", wintypes.DWORD),
            ("heap_id", ctypes.c_size_t),
            ("module_id", wintypes.DWORD),
            ("threads", wintypes.DWORD),
            ("parent_id", wintypes.DWORD),
            ("priority", wintypes.LONG),
            ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260),
        )

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_Entry))
    _kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_Entry))

    def _parents() -> dict[int, int]:
        """The parent of every process."""
        snapshot = _kernel32.CreateToolhelp32Snapshot(_SNAPSHOT_OF_PROCESSES, 0)
        if snapshot == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            entry = _Entry(size=ctypes.sizeof(_Entry))
            found = {}
            more = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while more:
                found[entry.process_id] = entry.parent_id
                more = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
            return found
        finally:
            _winapi.CloseHandle(snapshot)

    def _is_part_of(process_id: int, started: int) -> bool:
        """Whether it is the process we started, or Python below the launcher that we started."""
        parents = _parents()
        current: int | None = process_id
        while current is not None and current != started:
            current = parents.pop(current, None)  # taken out, as reused IDs can make a circle
        return current == started

    def _end(process_id: int, still_worker: Callable[[], bool]) -> bool:
        """End this process if it is still the worker once we hold it; a held ID is not reused."""
        try:
            handle = _winapi.OpenProcess(
                _PROCESS_TERMINATE | _winapi.SYNCHRONIZE, False, process_id
            )
        except PermissionError:
            if still_worker():
                raise
            return False
        except OSError:  # there is no such process
            return False
        try:
            if not still_worker():
                return False
            try:
                _winapi.TerminateProcess(handle, 1)
            except PermissionError:  # also if it is ending by itself
                if _winapi.WaitForSingleObject(handle, _END_MILLISECONDS) != _winapi.WAIT_OBJECT_0:
                    raise
            _winapi.WaitForSingleObject(handle, _winapi.INFINITE)
            return True
        finally:
            _winapi.CloseHandle(handle)

else:

    def _is_part_of(process_id: int, started: int) -> bool:
        """Whether it is the process we started; here, Python has no launcher."""
        return process_id == started

    def _end(process_id: int, still_worker: Callable[[], bool]) -> bool:
        """End this process if it is still the worker once we hold it; a held ID is not reused."""
        try:
            held = os.pidfd_open(process_id)
        except ProcessLookupError:
            return False
        try:
            if not still_worker():
                return False
            try:
                signal.pidfd_send_signal(held, signal.SIGKILL)
            except ProcessLookupError:  # it has just ended by itself
                return True
            ended = select.poll()
            ended.register(held, select.POLLIN)
            ended.poll()
            return True
        finally:
            os.close(held)
