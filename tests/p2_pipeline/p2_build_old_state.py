"""Makes `old_state/`: the three databases of a worker from before the reduction, as SQL.

It has to run with that program, which is the last commit without the reduction in the pipeline:

    git archive db42831 src | tar -x -C <a new folder>
    PYTHONPATH=<that folder>/src python tests/p2_pipeline/p2_build_old_state.py

Two workers die on the way, and the console goes on without one:

    review, clear    done; the sender died while it was sending their spans
    hold1, hold2     `examine` is saved; died during a call to System 1 or System 2
    posting          died between the ledger entry and the checkpoint of its decision
    decided          its decision is queued in DBOS
    queued           queued in DBOS and never begun
    forgotten        saved, and not known to DBOS
"""

import contextlib
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import NoReturn

sys.path.insert(0, str(Path(__file__).parent))

import httpx2
from p2_support import World, wait_until

from recon.domain import Decision
from recon.outbox import Sender
from recon.telemetry import open_store

OUT = Path(__file__).with_name("old_state")
NAMES = ("review", "clear", "hold1", "hold2", "posting", "decided", "queued", "forgotten")


class Dies(httpx2.BaseTransport):
    """Langfuse, for a sender that is killed during its request."""

    def handle_request(self, request: httpx2.Request) -> NoReturn:
        """Never answer."""
        raise SystemExit(str(request.url.path))


def decide(world: World, run_id: str, name: str) -> None:
    """Approve what the case proposes."""
    view = world.service.get_case(
        actor=world.people["viewer"], run_id=run_id, case_id=f"case-{name}"
    )
    world.service.decide(
        actor=world.people["approver"],
        review_item_id=view.review_item_id,
        decision=Decision(kind="approve"),
    )


def build(world: World) -> dict[str, str]:
    """Bring every case to its state; gives the run of each."""
    # The sender of this program runs once, by hand; its workers have none.
    keys = {name: world.changes.pop(name) for name in list(world.changes) if "langfuse" in name}
    runs = {}
    worker = world.start_worker()
    for name in ("review", "clear"):
        runs[name] = world.start(name)
        world.wait(runs[name], name)
    worker.kill()
    engine = open_store(world.settings.telemetry_db_path)
    with contextlib.suppress(SystemExit):
        Sender(
            engine,
            base_url=keys["langfuse_base_url"],
            public_key=world.settings.langfuse_public_key,
            secret_key=world.settings.langfuse_secret_key,
            transport=Dies(),
        ).send_due()
    engine.dispose()

    worker = world.start_worker()
    for name in ("posting", "decided"):
        runs[name] = world.start(name)
        world.wait(runs[name], name)
    for name in ("hold1", "hold2"):
        runs[name] = world.start(name)
    wait_until(lambda: world.requests("hold1", "system1"), "hold1")
    wait_until(lambda: len(world.requests("hold2", "system2")) == 2, "hold2")
    world.service.arm_crash_point(
        actor=world.people["operator"],
        name="after_ledger_commit_before_checkpoint",
        case_id="case-posting",
    )
    decide(world, runs["posting"], "posting")
    assert worker.exit_code() == 70
    return runs


def trim(connection: sqlite3.Connection) -> None:
    """Keep two spans of model calls and one other queued span of each run, to keep the file small.

    The rows are as the program wrote them.
    """
    connection.execute(
        """
        DELETE FROM spans WHERE id NOT IN (
            SELECT id FROM (
                SELECT spans.id, attempt_id IS NULL AS other, row_number() OVER (
                    PARTITION BY run_id, attempt_id IS NULL ORDER BY spans.id
                ) AS number
                FROM spans JOIN outbox ON outbox.span = spans.id
            ) WHERE number + other <= 2
        )
        """
    )
    connection.execute("DELETE FROM outbox WHERE span NOT IN (SELECT id FROM spans)")
    connection.commit()


def main() -> None:
    """Build the state in a temporary folder and write it down."""
    import recon.store

    assert not hasattr(recon.store, "reductions"), "this program reduces already"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        world = World(Path(folder), NAMES)
        runs = build(world)
        decide(world, runs["decided"], "decided")
        runs["queued"] = world.start("queued")
        runs["forgotten"] = world.save_start("forgotten")
        world.close()
        OUT.mkdir(exist_ok=True)
        for path in sorted((Path(folder) / "data").glob("*.sqlite")):
            with contextlib.closing(sqlite3.connect(path)) as connection:
                if path.stem == "telemetry":
                    trim(connection)
                text = "\n".join(connection.iterdump()) + "\n"
            (OUT / f"{path.stem}.sql").write_text(text, encoding="utf-8", newline="\n")
        text = json.dumps({"runs": runs, "people": world.people}, indent=2) + "\n"
        (OUT / "index.json").write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
