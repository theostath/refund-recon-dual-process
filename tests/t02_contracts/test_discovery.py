"""Modules in cli/ and interfaces/ are found without a shared list."""

import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from recon.domain import ModuleLoadError

import recon.cli
import recon.interfaces

COMMAND = """
import argparse


def register(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subparsers.add_parser("{name}")
    parser.add_argument("--code", type=int, default=0)
    parser.set_defaults(handler=run)


def run(args: argparse.Namespace) -> int:
    print("ran {name}")
    return args.code
"""

type Plant = Callable[[str, str], None]


@pytest.fixture
def plant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Plant]:
    """Add a module to a package, given its full name, without touching src/."""
    for package in (recon.cli, recon.interfaces):
        folder = tmp_path / package.__name__
        folder.mkdir()
        monkeypatch.setattr(package, "__path__", [*package.__path__, str(folder)])
    before = set(sys.modules)

    def add(name: str, source: str) -> None:
        package, _, module = name.rpartition(".")
        (tmp_path / package / f"{module}.py").write_text(source, encoding="utf-8")

    yield add
    for name in set(sys.modules) - before:
        if name.rpartition(".")[2].lstrip("_").startswith("zz_"):
            del sys.modules[name]
            package, _, module = name.rpartition(".")
            vars(sys.modules[package]).pop(module, None)


def test_a_new_command_is_found(plant: Plant, capsys: pytest.CaptureFixture[str]) -> None:
    plant("recon.cli.zz_one", COMMAND.format(name="zz-one"))
    plant("recon.cli.zz_two", COMMAND.format(name="zz-two"))
    assert recon.cli.main(["zz-two", "--code", "7"]) == 7
    assert capsys.readouterr().out == "ran zz-two\n"
    assert recon.cli.main(["zz-one"]) == 0
    assert capsys.readouterr().out == "ran zz-one\n"


def test_main_reads_the_command_line(
    plant: Plant, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    plant("recon.cli.zz_one", COMMAND.format(name="zz-one"))
    monkeypatch.setattr(sys, "argv", ["recon", "zz-one", "--code", "3"])
    assert recon.cli.main() == 3
    assert "ran zz-one" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("raise RuntimeError('no such driver')", "no such driver"),
        ("import zz_missing_library", "zz_missing_library"),
        ("def register(:", "invalid syntax"),
        ("VALUE = 1", "register"),
    ],
    ids=["raises", "missing-library", "syntax", "no-register"],
)
def test_a_broken_command_module_is_named(
    plant: Plant, capsys: pytest.CaptureFixture[str], source: str, message: str
) -> None:
    plant("recon.cli.zz_good", COMMAND.format(name="zz-good"))
    plant("recon.cli.zz_broken", source)
    assert recon.cli.main(["zz-good"]) != 0
    captured = capsys.readouterr()
    assert "recon.cli.zz_broken" in captured.err
    assert message in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""


def test_interfaces_with_mount_are_found(plant: Plant) -> None:
    plant("recon.interfaces.zz_b", "def mount(app: object) -> None: ...")
    plant("recon.interfaces.zz_a", "def mount(app: object) -> None: ...")
    plant("recon.interfaces.zz_auth", "LOADED = True")
    names = [module.__name__ for module in recon.interfaces.load_interfaces()]
    assert names == sorted(names)
    assert {"recon.interfaces.zz_a", "recon.interfaces.zz_b"} <= set(names)
    assert "recon.interfaces.zz_auth" not in names
    assert "recon.interfaces.zz_auth" in sys.modules


@pytest.mark.parametrize(
    ("source", "cause", "message"),
    [
        ("raise RuntimeError('no such driver')", RuntimeError, "no such driver"),
        ("import zz_missing_library", ModuleNotFoundError, "zz_missing_library"),
        ("def mount(:", SyntaxError, "invalid syntax"),
    ],
    ids=["raises", "missing-library", "syntax"],
)
def test_a_broken_interface_module_is_named(
    plant: Plant, source: str, cause: type[Exception], message: str
) -> None:
    plant("recon.interfaces.zz_good", "def mount(app: object) -> None: ...")
    plant("recon.interfaces.zz_broken", source)
    with pytest.raises(ModuleLoadError) as caught:
        recon.interfaces.load_interfaces()
    assert "recon.interfaces.zz_broken" in str(caught.value)
    assert message in str(caught.value)
    assert isinstance(caught.value.__cause__, cause)


def test_private_modules_are_ignored(plant: Plant) -> None:
    plant("recon.cli._zz_private", "raise RuntimeError('imported')")
    plant("recon.cli.zz_one", COMMAND.format(name="zz-one"))
    plant("recon.interfaces._zz_private", "raise RuntimeError('imported')")
    plant("recon.interfaces.zz_a", "def mount(app: object) -> None: ...")
    assert recon.cli.main(["zz-one"]) == 0
    names = [module.__name__ for module in recon.interfaces.load_interfaces()]
    assert "recon.interfaces.zz_a" in names
