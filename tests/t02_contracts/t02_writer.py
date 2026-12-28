"""Write audit rows and add to a counter. Started twice by test_two_processes_lose_no_rows."""

import sys
from pathlib import Path

import sqlalchemy as sa

from recon import store


def main(path: str, name: str, count: str) -> None:
    """Wait for the start signal, then write `count` rows, each in its own transaction."""
    engine = store.make_engine(Path(path))
    users = store.metadata.tables["users"]
    print("ready", flush=True)
    sys.stdin.readline()
    for number in range(int(count)):
        with store.write_session(engine) as session:
            value = session.scalar(sa.select(users.c.failed_logins)) or 0
            session.execute(sa.update(users).values(failed_logins=value + 1))
            store.write_audit(
                session, actor="system:test", action="test.write", target=f"{name}-{number}"
            )
    engine.dispose()


if __name__ == "__main__":
    main(*sys.argv[1:])
