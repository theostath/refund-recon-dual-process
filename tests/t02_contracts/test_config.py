"""Settings from the environment, and the snapshot saved with each run."""

import json
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from recon.config import RunSnapshot, Settings, Thresholds, load_settings

KEYS = {
    "TYPESAFE_API_KEY": "fake-typesafe-0001",
    "OPENROUTER_API_KEY": "fake-openrouter-0002",
    "LANGFUSE_PUBLIC_KEY": "fake-langfuse-0003",
    "LANGFUSE_SECRET_KEY": "fake-langfuse-0004",
}


def test_defaults() -> None:
    settings = Settings()
    assert settings.typesafe_api_key is None
    assert settings.openrouter_api_key is None
    assert settings.langfuse_public_key is None
    assert settings.langfuse_secret_key is None
    assert settings.langfuse_base_url == "https://cloud.langfuse.com"
    assert settings.model_mode == "live"
    assert settings.budget_usd == Decimal(5)
    assert settings.budget_nusd == 5_000_000_000
    assert settings.system1.model == "jev-1.16.0"
    assert settings.system2.model == "anthropic/claude-haiku-5.5"
    assert settings.system2.case_cost_nusd == 50_000_000
    assert settings.system2.max_tokens > 0
    assert settings.system2.effort
    assert settings.system2.provider
    assert settings.prompt_version


def test_default_limits_are_the_contract_values() -> None:
    assert Settings().limits.model_dump() == {
        "high_value_cents": 50_000,
        "book_limit_cents": 1_000_000,
        "max_notes": 20,
        "max_note_chars": 8_000,
        "tool_calls_per_turn": 2,
        "tool_calls_per_case": 6,
        "tool_timeout_seconds": 5,
        "tool_result_chars": 4_000,
        "violations": 2,
        "tool_turns": 4,
        "final_turns": 1,
        "output_retries": 1,
        "revisions": 1,
        "call_timeout_seconds": 60,
        "case_active_seconds": 300,
        "provider_failures": 5,
        "provider_pause_seconds": 60,
        "model_attempts": 4,
    }


def test_questions_have_limits_of_their_own_that_no_run_copies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D-8 and D-9 of specs/spec-ask-about-case.md."""
    assert Settings().questions.model_dump() == {
        "max_chars": 500,
        "per_case": 10,
        "per_day": 40,
        "open_minutes": 10,
        "budget_nusd": 500_000_000,
    }
    before = Settings().snapshot()
    monkeypatch.setenv("QUESTIONS__PER_DAY", "3")
    assert (Settings().questions.per_day, Settings().questions.per_case) == (3, 10)
    assert Settings().snapshot() == before


def test_values_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in KEYS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("MODEL_MODE", "replay")
    monkeypatch.setenv("BUDGET_USD", "0.1")
    monkeypatch.setenv("THRESHOLDS__CONFIDENCE", "0.93")
    monkeypatch.setenv("LIMITS__TOOL_TURNS", "3")
    monkeypatch.setenv("SYSTEM2__CASE_COST_NUSD", "300000000")
    settings = Settings()
    for name, value in KEYS.items():
        secret = getattr(settings, name.lower())
        assert secret.get_secret_value() == value
    assert settings.model_mode == "replay"
    assert settings.budget_nusd == 100_000_000
    assert settings.thresholds.confidence == 0.93
    assert settings.limits.tool_turns == 3
    assert settings.limits.tool_calls_per_case == 6  # the others keep their defaults
    assert settings.system2.case_cost_nusd == 300_000_000


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("MODEL_MODE", "record"),
        ("THRESHOLDS__CONFIDENCE", "1.1"),
        ("THRESHOLDS__CHECK", "-0.1"),
        ("BUDGET_USD", "lots"),
    ],
)
def test_bad_values_are_refused(monkeypatch: pytest.MonkeyPatch, name: str, value: str) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings()


def test_an_empty_key_counts_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """A copied .env.example has empty values."""
    for name in KEYS:
        monkeypatch.setenv(name, "")
    settings = Settings()
    assert [getattr(settings, name.lower()) for name in KEYS] == [None] * 4


def test_keys_are_never_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in KEYS.items():
        monkeypatch.setenv(name, value)
    settings = Settings()
    shown = [
        repr(settings),
        str(settings),
        str(settings.model_dump()),
        settings.model_dump_json(),
        repr(settings.snapshot()),
        settings.snapshot().model_dump_json(),
    ]
    for value in KEYS.values():
        assert not [text for text in shown if value in text]


def test_a_dotenv_file_is_read_only_when_named(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"  # the working folder of every test here
    env_file.write_text("TYPESAFE_API_KEY=fake-from-file\n", encoding="utf-8")
    assert Settings().typesafe_api_key is None
    assert load_settings().typesafe_api_key is None
    key = load_settings(env_file).typesafe_api_key
    assert key is not None
    assert key.get_secret_value() == "fake-from-file"


def test_the_environment_wins_over_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "settings.env"
    env_file.write_text("MODEL_MODE=live\nBUDGET_USD=2\n", encoding="utf-8")
    monkeypatch.setenv("MODEL_MODE", "replay")
    settings = load_settings(env_file)
    assert settings.model_mode == "replay"
    assert settings.budget_usd == Decimal(2)


def test_other_names_in_the_file_are_ignored(tmp_path: Path) -> None:
    """By default pydantic refuses them, and prints their values in the error."""
    env_file = tmp_path / "settings.env"
    env_file.write_text("SOMETHING_ELSE=private\nMODEL_MODE=replay\n", encoding="utf-8")
    assert load_settings(env_file).model_mode == "replay"


def test_three_databases_in_the_data_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RECON_DATA_DIR", str(tmp_path / "elsewhere"))
    settings = Settings()
    paths = {settings.app_db_path, settings.dbos_db_path, settings.telemetry_db_path}
    assert len(paths) == 3
    assert {path.parent for path in paths} == {tmp_path / "elsewhere"}
    assert settings.telemetry_db_path.name == "telemetry.sqlite"


def test_the_default_data_folder_is_relative() -> None:
    assert not Settings().data_dir.is_absolute()


def test_snapshot_holds_what_a_run_needs() -> None:
    settings = Settings()
    snapshot = settings.snapshot()
    assert set(RunSnapshot.model_fields) == {
        "thresholds",
        "limits",
        "system1",
        "system2",
        "prompt_version",
        "mode",
        "reduce_personal_data",
    }
    assert snapshot.thresholds == settings.thresholds
    assert snapshot.limits == settings.limits
    assert snapshot.system1 == settings.system1
    assert snapshot.system2 == settings.system2
    assert snapshot.prompt_version == settings.prompt_version
    assert snapshot.mode == settings.model_mode
    assert snapshot.reduce_personal_data is True


def test_snapshot_survives_json(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THRESHOLDS__CONFIDENCE", "0.8123456789")
    snapshot = Settings().snapshot()
    text = snapshot.model_dump_json()
    assert RunSnapshot.model_validate_json(text) == snapshot
    assert RunSnapshot.model_validate(json.loads(text)) == snapshot


def test_snapshot_ignores_later_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("THRESHOLDS__CONFIDENCE", "0.6")
    monkeypatch.setenv("PROMPT_VERSION", "one")
    snapshot = Settings().snapshot()
    before = snapshot.model_dump_json()
    monkeypatch.setenv("THRESHOLDS__CONFIDENCE", "0.9")
    monkeypatch.setenv("PROMPT_VERSION", "two")
    monkeypatch.setenv("MODEL_MODE", "replay")
    later = Settings().snapshot()
    assert (later.thresholds.confidence, later.prompt_version, later.mode) == (0.9, "two", "replay")
    assert snapshot.model_dump_json() == before
    # Reading a saved snapshot must not fill anything in from the environment either.
    assert RunSnapshot.model_validate_json(before) == snapshot


def test_a_damaged_snapshot_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """A missing threshold must not come from the present environment."""
    data = json.loads(Settings().snapshot().model_dump_json())
    del data["thresholds"]
    monkeypatch.setenv("THRESHOLDS__CONFIDENCE", "0.9")
    with pytest.raises(ValidationError, match="thresholds"):
        RunSnapshot.model_validate(data)


def test_snapshot_cannot_be_changed() -> None:
    snapshot = Settings().snapshot()
    parts: list[tuple[BaseModel, str, object]] = [
        (snapshot, "mode", "replay"),
        (snapshot.thresholds, "confidence", 0.1),
        (snapshot.limits, "tool_turns", 99),
        (snapshot.system1, "model", "jev-latest"),
        (snapshot.system2, "max_tokens", 1),
    ]
    for part, field, value in parts:
        with pytest.raises(ValidationError, match="frozen"):
            setattr(part, field, value)


def test_an_invalid_setting_is_named_without_its_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """A key pasted into the wrong variable must not reach the terminal or a log."""
    monkeypatch.setenv("MODEL_MODE", "pasted-by-mistake")
    with pytest.raises(ValueError, match="model_mode") as caught:
        Settings()
    assert "pasted-by-mistake" not in str(caught.value) + repr(caught.value)


def test_the_thresholds_are_those_that_development_chose() -> None:
    """What `recon eval tune` printed for the 100 development cases (A-22)."""
    assert Thresholds().model_dump() == {
        "confidence": 0.65,
        "notes_contradict": 0.4,
        "suspected_instruction": 0.15,
        "enough_evidence": 0.1,
        "check": 0.2,
    }
