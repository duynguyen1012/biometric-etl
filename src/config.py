"""Configuration management using Pydantic Settings (v2)."""

from __future__ import annotations

from pathlib import Path
from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"


class Settings(BaseSettings):
    """Application settings loaded and validated from environment / project .env file."""

    model_config = SettingsConfigDict(
        env_file=str(DEFAULT_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Intervals.icu API ---
    intervals_athlete_id: str = Field(
        default="",
        description="Intervals.icu Athlete ID (e.g. 'i000000' or '0')",
    )
    intervals_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="Intervals.icu personal API key",
    )
    intervals_base_url: str = Field(
        default="https://intervals.icu/api/v1",
        description="Base URL for Intervals.icu REST API",
    )
    intervals_timeout_sec: float = Field(default=30.0, gt=0.0, le=300.0)
    intervals_max_retries: int = Field(default=3, ge=0, le=10)

    # --- Swim Debug Engine Thresholds ---
    default_pool_length_m: float = Field(default=25.0, gt=0.0, le=100.0)
    swim_min_lap_duration_sec: float = Field(
        default=12.5,
        gt=1.0,
        description="Hard minimum duration (sec) for a valid 25m lap",
    )
    swim_max_lap_duration_sec: float = Field(
        default=120.0,
        gt=20.0,
        description="Upper threshold to catch unpaused wall-idle glitches with minimal strokes",
    )
    swim_min_strokes_per_25m: int = Field(
        default=5,
        ge=1,
        description="Hard minimum strokes for continuous strokes (freestyle/butterfly)",
    )
    swim_min_glide_strokes_per_25m: int = Field(
        default=3,
        ge=1,
        description="Hard minimum strokes for glide strokes (breaststroke/backstroke)",
    )
    swim_outlier_duration_ratio: float = Field(
        default=0.50,
        gt=0.1,
        lt=1.0,
        description="Extreme fast-split ratio vs session swimming median duration",
    )
    swim_split_pair_duration_ratio: float = Field(
        default=0.58,
        gt=0.1,
        lt=1.0,
        description="Ratio vs median duration for detecting mid-pool split-lap pairs",
    )
    swim_outlier_strokes_ratio: float = Field(
        default=0.60,
        gt=0.1,
        lt=1.0,
        description="Ratio vs session median strokes used for high-cadence outlier detection",
    )

    # --- Local Persistence & Runtime Mode ---
    sqlite_db_path: Path = Field(default=Path("data/biometric_history.db"))
    local_export_dir: Path = Field(default=Path("data/exports"))
    huawei_inbox_dir: Path = Field(default=Path("data/huawei_inbox"))
    biometric_mock_mode: bool = Field(
        default=False,
        description="When True, blocks live external sync mutations in MCP server",
    )

    # --- Google Drive Service Account ---
    gdrive_folder_id: str = Field(
        default="",
        validation_alias=AliasChoices(
            "gdrive_folder_id", "GDRIVE_FOLDER_ID", "GOOGLE_DRIVE_FOLDER_ID"
        ),
    )
    gdrive_service_account_file: Path | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "gdrive_service_account_file",
            "GDRIVE_SERVICE_ACCOUNT_FILE",
            "GOOGLE_APPLICATION_CREDENTIALS",
        ),
    )
    gdrive_service_account_json: SecretStr = Field(default=SecretStr(""))
    gdrive_report_md_filename: str = Field(default="latest_weekly_biometric_report.md")
    gdrive_report_json_filename: str = Field(default="latest_weekly_snapshot.json")

    # --- MCP Server & Web Dashboard ---
    mcp_auth_token: SecretStr = Field(
        default=SecretStr(""),
        description="Optional Bearer token for HTTP/SSE MCP Server authentication",
    )
    mcp_host: str = Field(default="0.0.0.0")
    mcp_port: int = Field(default=8080, ge=1, le=65535)
    dashboard_host: str = Field(default="0.0.0.0")
    dashboard_port: int = Field(default=8000, ge=1, le=65535)

    # --- Observability ---
    alert_webhook_url: SecretStr = Field(default=SecretStr(""))

    # --- Logging ---
    log_level: str = Field(default="INFO")

    @model_validator(mode="after")
    def _validate_swim_bounds(self) -> Settings:
        if self.swim_min_lap_duration_sec >= self.swim_max_lap_duration_sec:
            raise ValueError(
                "SWIM_MIN_LAP_DURATION_SEC must be strictly less than SWIM_MAX_LAP_DURATION_SEC"
            )
        if not self.sqlite_db_path.is_absolute():
            self.sqlite_db_path = PROJECT_ROOT / self.sqlite_db_path
        if not self.local_export_dir.is_absolute():
            self.local_export_dir = PROJECT_ROOT / self.local_export_dir
        if not self.huawei_inbox_dir.is_absolute():
            self.huawei_inbox_dir = PROJECT_ROOT / self.huawei_inbox_dir
        if self.gdrive_service_account_file is not None:
            raw_sa = str(self.gdrive_service_account_file).strip()
            if raw_sa in ("", "."):
                self.gdrive_service_account_file = None
            elif not self.gdrive_service_account_file.is_absolute():
                self.gdrive_service_account_file = (
                    PROJECT_ROOT / self.gdrive_service_account_file
                )
        self.intervals_base_url = self.intervals_base_url.rstrip("/")
        return self

    def has_intervals_credentials(self) -> bool:
        """Check whether valid non-placeholder Intervals.icu API credentials exist."""
        api_key = self.intervals_api_key.get_secret_value().strip()
        athlete_id = self.intervals_athlete_id.strip()
        if not athlete_id or athlete_id == "your_athlete_id_here":
            return False
        return bool(api_key and api_key != "your_intervals_api_key_here")

    def validate_for_intervals(self) -> None:
        """Ensure Intervals.icu credentials are set before live API calls."""
        if not self.has_intervals_credentials():
            raise ValueError(
                "Missing INTERVALS_ATHLETE_ID or INTERVALS_API_KEY. Set them in .env or run with --mock."
            )

    def validate_for_gdrive(self) -> None:
        """Ensure Google Drive credentials and folder ID are configured before upload."""
        folder_id = self.gdrive_folder_id.strip()
        if not folder_id or folder_id == "your_google_drive_folder_id_here":
            raise ValueError(
                "Missing GDRIVE_FOLDER_ID. Set it in .env or run with --dry-run."
            )
        raw_json = self.gdrive_service_account_json.get_secret_value().strip()
        has_file = (
            self.gdrive_service_account_file is not None
            and self.gdrive_service_account_file.expanduser().is_file()
        )
        if not raw_json and not has_file:
            raise ValueError(
                "Missing Google Drive Service Account credentials. Provide either "
                "GDRIVE_SERVICE_ACCOUNT_JSON or a valid GDRIVE_SERVICE_ACCOUNT_FILE path, "
                "or run with --dry-run."
            )


def get_settings() -> Settings:
    """Instantiate and return validated application settings."""
    return Settings()
