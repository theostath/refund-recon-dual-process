"""`run_demo` with fake models, in a process of its own.

Arguments: the data folder, a folder for the log of its workers, and the name of a case. Exit code 3
says that the demo itself found something wrong.
"""

import socket
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent.parent / "t13_mcp"))
sys.path.insert(0, str(Path(__file__).parent))

DEMO_ERROR = 3


def main() -> int:
    """Run the demo about this case."""
    data, log, name = sys.argv[1:]
    resolve = socket.getaddrinfo

    def only_this_computer(host: Any, *more: Any, **named: Any) -> Any:  # noqa: ANN401 - as given
        assert host in ("127.0.0.1", "::1", "localhost", None), "the demo tried to use the network"
        return resolve(host, *more, **named)

    socket.getaddrinfo = only_this_computer

    from t13_support import SECRETS
    from t14_cases import make_case

    from recon.cli.demo_a2a import run_demo
    from recon.config import Settings
    from recon.demo import DemoError

    settings: dict[str, Any] = {**SECRETS, "limits": {"provider_failures": 1000}}
    worker = Path(__file__).with_name("t14_worker.py")
    try:
        run_demo(
            Settings(RECON_DATA_DIR=data, **settings),
            check=True,
            command=[sys.executable, str(worker), log, name],
            cases=[make_case(name)],
            case_id=f"case-{name}",
        )
    except DemoError as error:
        print(error, file=sys.stderr)
        return DEMO_ERROR
    return 0


if __name__ == "__main__":
    sys.exit(main())
