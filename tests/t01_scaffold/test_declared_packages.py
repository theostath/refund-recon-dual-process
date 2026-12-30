"""What the program imports is what the project declares, no more and no less."""

import ast
import re
import sys
import tomllib
from importlib.metadata import files
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Needed although no module imports it: spaCy loads it by its name.
BY_NAME = {"en-core-web-lg"}
# Folders that several packages fill, and that belong to none of them.
SHARED = {"google", "opentelemetry"}


def declared() -> set[str]:
    """The names of the packages in `dependencies`."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    found = (re.match(r"[\w.-]+", text) for text in project["dependencies"])
    return {name[0].lower() for name in found if name is not None}


def imported() -> set[str]:
    """The modules of other packages that the source imports, with their full names."""
    found = set()
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                found |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                if node.module in SHARED:
                    found |= {f"{node.module}.{alias.name}" for alias in node.names}
                else:
                    found.add(node.module)
    own = sys.stdlib_module_names | {"recon"}
    return {name for name in found if name.partition(".")[0] not in own}


def test_every_import_is_declared_and_every_declaration_is_used() -> None:
    provides = {
        package: {
            path.as_posix().removesuffix(".py").removesuffix("/__init__").replace("/", ".")
            for path in files(package) or ()
            if path.suffix in {".py", ".pyd", ".so"}
        }
        for package in declared()
    }
    missing = {name for name in imported() if not any(name in own for own in provides.values())}
    assert missing == set()
    unused = {package for package, own in provides.items() if not own & imported()}
    assert unused == BY_NAME
