from pathlib import Path
from typing import Literal
import os
import platform

from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import field_validator, model_validator
from sqlalchemy.engine import make_url

# Root directory of NetSentinel AI project
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent.parent
LOCAL_WORKING_ROOT = PROJECT_ROOT / "local-working-data"
PRESERVED_BACKUP_ROOT = Path.home() / "NetSentinel-AI-local-data-backup-20261109-0011"
RECOVERY_ROOT = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "NetSentinel-Recovery"


class Settings(BaseSettings):
    PROJECT_NAME: str = "NetSentinel AI"
    VERSION: str = "1.0.0"
    API_PREFIX: str = "/api"
    DEBUG: bool = False
    PORT: int = 8000
    APP_ENV: Literal["development", "production"] = "development"

    # Directories
    BASE_DIR: Path = PROJECT_ROOT
    DATA_DIR: Path = LOCAL_WORKING_ROOT / "data"
    UPLOAD_DIR: Path = LOCAL_WORKING_ROOT / "data" / "uploads"
    MODELS_DIR: Path = LOCAL_WORKING_ROOT / "artifacts" / "models"
    REPORTS_DIR: Path = LOCAL_WORKING_ROOT / "reports"
    SAMPLES_DIR: Path = LOCAL_WORKING_ROOT / "data" / "samples"

    # Database
    DATABASE_URL: str = f"sqlite:///{LOCAL_WORKING_ROOT / 'netsentinel.db'}"

    # Keep browser access limited to explicitly listed frontend origins.
    CORS_ORIGINS: list[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]
    FRONTEND_ORIGIN: str | None = None

    # Local storage remains the default. Supabase credentials are backend-only.
    STORAGE_BACKEND: Literal["local", "supabase"] = "local"
    SUPABASE_URL: str | None = None
    SUPABASE_SERVICE_ROLE_KEY: str | None = None
    SUPABASE_JWT_SECRET: str | None = None
    SUPABASE_AUTHORIZED_USER_ID: str | None = None
    SUPABASE_JWT_AUDIENCE: str = "authenticated"
    SUPABASE_STORAGE_BUCKET: str = "netsentinel-storage"
    ALLOW_LIVE_CAPTURE: bool = platform.system() == "Windows"

    # Limits and Safety
    MAX_UPLOAD_SIZE_MB: int = 100
    MAX_CSV_ROWS: int = 500000
    MAX_CSV_COLUMNS: int = 256
    MAX_PREVIEW_ROWS: int = 50
    MAX_ANALYSIS_ROWS: int = 150000

    # Optional Gemini Integration
    GEMINI_API_KEY: str | None = None

    @field_validator("DATABASE_URL")
    @classmethod
    def normalize_database_url(cls, value: str) -> str:
        value = value.strip()
        if value.startswith("postgres://"):
            value = "postgresql+psycopg://" + value.removeprefix("postgres://")
        elif value.startswith("postgresql://"):
            value = "postgresql+psycopg://" + value.removeprefix("postgresql://")
        elif value.startswith("postgresql+psycopg2://"):
            value = "postgresql+psycopg://" + value.removeprefix("postgresql+psycopg2://")
        try:
            make_url(value)
        except Exception:
            raise ValueError("DATABASE_URL must be a valid SQLAlchemy connection URL.")
        return value

    @model_validator(mode="after")
    def validate_production_database(self):
        if self.APP_ENV == "production" and not self.DATABASE_URL.startswith(
            "postgresql+psycopg://"
        ):
            raise ValueError("Production requires a PostgreSQL DATABASE_URL using psycopg.")
        database_url = make_url(self.DATABASE_URL)
        if database_url.drivername.startswith("sqlite") and database_url.database:
            database_path = database_url.database
            if database_path.startswith("file:"):
                database_path = database_path[5:].split("?", 1)[0]
            if database_path != ":memory:":
                resolved_database = Path(database_path).resolve()
                protected_locations = (
                    PROJECT_ROOT / "data",
                    PRESERVED_BACKUP_ROOT,
                    RECOVERY_ROOT,
                )
                if any(
                    resolved_database == protected.resolve()
                    or protected.resolve() in resolved_database.parents
                    for protected in protected_locations
                ):
                    raise ValueError(
                        "SQLite DATABASE_URL must not point into project data, "
                        "preserved backup, or forensic recovery directories."
                    )
        return self

    @field_validator("CORS_ORIGINS")
    @classmethod
    def validate_cors_origins(cls, value: list[str]) -> list[str]:
        origins = [origin.strip().rstrip("/") for origin in value if origin.strip()]
        if "*" in origins:
            raise ValueError("CORS_ORIGINS must not contain '*' when credentials are enabled.")
        return origins

    @property
    def allowed_origins(self) -> list[str]:
        origins = list(self.CORS_ORIGINS)
        if self.FRONTEND_ORIGIN:
            origin = self.FRONTEND_ORIGIN.strip().rstrip("/")
            if origin == "*":
                raise ValueError("FRONTEND_ORIGIN must be an explicit origin.")
            if origin and origin not in origins:
                origins.append(origin)
        return origins

    @field_validator("SUPABASE_URL")
    @classmethod
    def normalize_supabase_url(cls, value: str | None) -> str | None:
        return value.rstrip("/") if value else value

    @field_validator("SUPABASE_AUTHORIZED_USER_ID")
    @classmethod
    def normalize_authorized_user_id(cls, value: str | None) -> str | None:
        return value.strip() if value else value

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        extra="ignore",
        hide_input_in_errors=True,
    )


settings = Settings()

# Ensure runtime directories exist
settings.DATA_DIR.mkdir(parents=True, exist_ok=True)
settings.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
settings.MODELS_DIR.mkdir(parents=True, exist_ok=True)
settings.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
settings.SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
