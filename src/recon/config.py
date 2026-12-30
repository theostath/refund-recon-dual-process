"""Settings from the environment, and the snapshot of them that each run saves."""

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from recon.domain import Probability

ModelMode = Literal["live", "replay"]


class _Part(BaseModel):
    """An immutable group of settings."""

    model_config = ConfigDict(frozen=True)


class Thresholds(_Part):
    """Router and check thresholds, as `recon eval tune` chose them on the development split."""

    confidence: Probability = 0.65
    notes_contradict: Probability = 0.4
    suspected_instruction: Probability = 0.15
    enough_evidence: Probability = 0.1
    check: Probability = 0.2


class Limits(_Part):
    """Limits of one run, from sections 3 to 5 of the contract."""

    high_value_cents: int = 50_000
    book_limit_cents: int = 1_000_000
    max_notes: int = 20
    max_note_chars: int = 8_000
    tool_calls_per_turn: int = 2
    tool_calls_per_case: int = 6
    tool_timeout_seconds: int = 5
    tool_result_chars: int = 4_000
    violations: int = 2
    tool_turns: int = 4
    final_turns: int = 1
    output_retries: int = 1
    revisions: int = 1
    call_timeout_seconds: int = 60
    case_active_seconds: int = 300
    provider_failures: int = 5
    provider_pause_seconds: int = 60
    model_attempts: int = 4


class System1Settings(_Part):
    """The fast decision model."""

    model: str = "jev-1.16.0"


class System2Settings(_Part):
    """The reasoning model and its cost limit for one case."""

    model: str = "anthropic/claude-haiku-5.5"
    effort: str = "low"
    max_tokens: int = Field(default=4_000, gt=0)
    provider: str = "anthropic"
    case_cost_nusd: int = 50_000_000


class QuestionSettings(_Part):
    """Limits of the questions that people ask about a case. No run copies them."""

    max_chars: int = 500
    per_case: int = 10  # for each person and case of one run
    per_day: int = 40  # for each person and UTC day
    open_minutes: int = 10
    budget_nusd: int = 500_000_000


class RunSnapshot(_Part):
    """The settings a run was started with: no key, and no budget."""

    thresholds: Thresholds
    limits: Limits
    system1: System1Settings
    system2: System2Settings
    prompt_version: str
    mode: ModelMode
    # Missing in runs from before the reduction, which are not reduced.
    reduce_personal_data: bool = False


class Settings(BaseSettings):
    """Settings from the process environment; a `.env` file is read only when named."""

    model_config = SettingsConfigDict(
        env_nested_delimiter="__",
        env_ignore_empty=True,
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    typesafe_api_key: SecretStr | None = None
    openrouter_api_key: SecretStr | None = None
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_base_url: str = "https://cloud.langfuse.com"
    model_mode: ModelMode = "live"
    budget_usd: Decimal = Field(default=Decimal(5), ge=0)
    prompt_version: str = Field(default="1", min_length=1)
    data_dir: Path = Field(default=Path("var"), validation_alias="RECON_DATA_DIR")
    thresholds: Thresholds = Thresholds()
    limits: Limits = Limits()
    system1: System1Settings = System1Settings()
    system2: System2Settings = System2Settings()
    questions: QuestionSettings = QuestionSettings()

    @property
    def budget_nusd(self) -> int:
        """The budget in billionths of a dollar."""
        return int(self.budget_usd * 1_000_000_000)

    @property
    def app_db_path(self) -> Path:
        """The application database."""
        return self.data_dir / "application.sqlite"

    @property
    def dbos_db_path(self) -> Path:
        """The DBOS system database."""
        return self.data_dir / "dbos.sqlite"

    @property
    def telemetry_db_path(self) -> Path:
        """The telemetry database."""
        return self.data_dir / "telemetry.sqlite"

    def snapshot(self) -> RunSnapshot:
        """The part of the settings that a run keeps."""
        return RunSnapshot(
            thresholds=self.thresholds,
            limits=self.limits,
            system1=self.system1,
            system2=self.system2,
            prompt_version=self.prompt_version,
            mode=self.model_mode,
            reduce_personal_data=True,
        )


def load_settings(env_file: Path | None = None) -> Settings:
    """Read the settings, with a `.env` file behind the environment if one is named."""
    # Type checkers do not see the underscore arguments of `BaseSettings`.
    settings: Callable[..., Settings] = Settings
    try:
        return settings(_env_file=env_file)
    except UnicodeDecodeError:
        # The original error holds the file's bytes, keys included.
        raise ValueError(f"{env_file} is not valid UTF-8") from None
