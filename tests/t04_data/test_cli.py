"""`recon data` and `recon data --check`."""

import shutil
from pathlib import Path

import pytest
from t04_support import ALL_FILES, DATA

import recon.cli.data  # noqa: F401  (a clear error while the module is missing)
from recon.cli import main


def contents(folder: Path) -> dict[str, bytes]:
    """Every file below a folder."""
    return {
        p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


def test_check_passes_on_the_committed_files() -> None:
    before = contents(DATA)
    assert main(["data", "--check"]) == 0
    assert contents(DATA) == before


def test_check_fails_and_names_every_file_that_differs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    copy = Path(shutil.copytree(DATA, tmp_path / "data"))
    truth = copy / "truth.jsonl"
    truth.write_bytes(truth.read_bytes().replace(b"\n", b"\r\n"))
    (copy / "composition.json").unlink()
    damaged = contents(copy)

    assert main(["data", "--check", "--dir", str(copy)]) == 1
    err = capsys.readouterr().err
    assert "truth.jsonl" in err
    assert "composition.json" in err
    assert "cases/clear.jsonl" not in err
    assert "Traceback" not in err
    assert contents(copy) == damaged


def test_data_writes_files_that_then_pass_the_check(tmp_path: Path) -> None:
    target = tmp_path / "data"
    assert main(["data", "--dir", str(target)]) == 0
    assert set(contents(target)) == set(ALL_FILES)
    assert contents(target) == contents(DATA)
    assert main(["data", "--check", "--dir", str(target)]) == 0


def test_data_repairs_a_changed_file(tmp_path: Path) -> None:
    copy = Path(shutil.copytree(DATA, tmp_path / "data"))
    (copy / "index.json").write_text("{}\n", encoding="utf-8")
    assert main(["data", "--check", "--dir", str(copy)]) == 1
    assert main(["data", "--dir", str(copy)]) == 0
    assert contents(copy) == contents(DATA)
