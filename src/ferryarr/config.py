"""Runtime configuration.

Every setting comes from the environment (prefix ``FERRYARR_``) with a documented default; see
``docs/configuration.md``. Settings the UI may change are listed in ``UI_SETTINGS``: their effective value
comes from the DB unless the env var is set, in which case the env value wins and the UI shows it locked.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ArrApp = Literal["radarr", "sonarr", "lidarr"]
ARR_APPS: tuple[ArrApp, ...] = ("radarr", "sonarr", "lidarr")

GIB = 1024**3


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="FERRYARR_", extra="ignore", populate_by_name=True)

    # --- server -------------------------------------------------------------------------------------
    host: str = "0.0.0.0"
    port: int = 8484
    url_base: str = ""
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    umask: str = Field(default="002", validation_alias=AliasChoices("FERRYARR_UMASK", "UMASK"))
    auth: Literal["none", "basic", "form"] = "none"
    auth_username: str = ""
    auth_password: SecretStr | None = None
    # Env wins; otherwise a key is generated on first start, kept in the DB and can be regenerated in the UI.
    api_key: SecretStr | None = None

    # --- paths --------------------------------------------------------------------------------------
    config_dir: Path = Path("/config")
    db_path: Path | None = None
    download_dir: Path = Path("/data/downloads/ferryarr")
    web_dir: Path = Path("/app/web")
    arr_path_map: str = ""

    # --- *arr apps ----------------------------------------------------------------------------------
    radarr_url: str = ""
    radarr_api_key: SecretStr | None = None
    sonarr_url: str = ""
    sonarr_api_key: SecretStr | None = None
    lidarr_url: str = ""
    lidarr_api_key: SecretStr | None = None
    arr_timeout: float = 15.0

    # --- network ------------------------------------------------------------------------------------
    allow_private_urls: bool = False
    http_timeout: float = 30.0
    user_agent: str = "Mozilla/5.0 (X11; Linux x86_64) ferryarr"
    # Per-plugin base URL overrides, JSON: {"mediafire": "http://fakehost:8080/mediafire", ...}. For tests and
    # the CI e2e stack; pasted links keep their real domains.
    host_base_urls: dict[str, str] = Field(default_factory=dict)

    # --- UI-changeable settings (env wins and locks) -------------------------------------------------
    max_concurrent: int = Field(default=3, ge=1, le=50)
    max_per_host: int = Field(default=2, ge=1, le=50)
    per_host_limits: dict[str, int] = Field(default_factory=dict)
    speed_limit: int = Field(default=0, ge=0, description="bytes per second, 0 = unlimited")
    max_attempts: int = Field(default=5, ge=1, le=100)
    retry_base_seconds: float = Field(default=10.0, gt=0)
    retry_max_seconds: float = Field(default=600.0, gt=0)
    disk_margin_bytes: int = Field(default=5 * GIB, ge=0)
    default_language: str = "Spanish (Latino)"
    default_root_folder: str = ""
    default_quality_profile: str = ""
    # Per-app defaults ({"radarr": "/data/movies", ...}); they win over the global default above.
    default_root_folders: dict[str, str] = Field(default_factory=dict)
    default_quality_profiles: dict[str, str] = Field(default_factory=dict)
    archive_passwords: list[str] = Field(default_factory=list)
    delete_archives: bool = True
    auto_import: bool = True
    cleanup_after_import: bool = True

    # --- notifications / misc ----------------------------------------------------------------------
    # Apprise API: POST <apprise_url>/notify/<apprise_key> (or <apprise_url> as is without a key).
    apprise_url: SecretStr | None = None
    apprise_key: str = ""
    apprise_username: str = ""
    apprise_password: SecretStr | None = None
    notify_on: str = "finished,failed,needs_review,quota"
    notify_quota_seconds: int = Field(default=3600, ge=60)
    # Daily SQLite online backup into <backup_dir>/ferryarr-<date>.db; keeps the newest backup_keep (0 = off).
    backup_dir: Path | None = None
    backup_keep: int = Field(default=7, ge=0, le=365)
    selftest_samples: Path = Path("/app/tests/live/sample-links.json")
    shipped_tools: str = ""

    @field_validator("url_base")
    @classmethod
    def _norm_url_base(cls, v: str) -> str:
        v = v.strip().strip("/")
        return f"/{v}" if v else ""

    @field_validator("umask")
    @classmethod
    def _check_umask(cls, v: str) -> str:
        int(v, 8)
        return v

    @property
    def database_path(self) -> Path:
        return self.db_path or self.config_dir / "ferryarr.db"

    @property
    def backups_path(self) -> Path:
        return self.backup_dir or self.config_dir / "backups"

    def arr_url(self, app: ArrApp) -> str:
        return str(getattr(self, f"{app}_url")).rstrip("/")

    def arr_api_key(self, app: ArrApp) -> str | None:
        key: SecretStr | None = getattr(self, f"{app}_api_key")
        return key.get_secret_value() if key else None

    def arr_configured(self, app: ArrApp) -> bool:
        return bool(self.arr_url(app) and self.arr_api_key(app))

    def shipped_tool_names(self) -> set[str]:
        return {t.strip() for t in self.shipped_tools.split(",") if t.strip()}


# Settings stored in the DB and editable from the UI. Env values win and lock the field.
UI_SETTINGS: tuple[str, ...] = (
    "radarr_url",
    "radarr_api_key",
    "sonarr_url",
    "sonarr_api_key",
    "lidarr_url",
    "lidarr_api_key",
    "max_concurrent",
    "max_per_host",
    "per_host_limits",
    "speed_limit",
    "max_attempts",
    "disk_margin_bytes",
    "default_language",
    "default_root_folder",
    "default_quality_profile",
    "default_root_folders",
    "default_quality_profiles",
    "archive_passwords",
    "delete_archives",
    "auto_import",
    "cleanup_after_import",
)
# Values never shown in full by the settings API.
SECRET_UI_SETTINGS: frozenset[str] = frozenset({"archive_passwords"})
# *arr connection settings, editable in the UI. The API keys are write-only: the API only says whether one
# is set. The DB stores the raw string.
ARR_URL_SETTINGS: frozenset[str] = frozenset(f"{a}_url" for a in ARR_APPS)
ARR_KEY_SETTINGS: frozenset[str] = frozenset(f"{a}_api_key" for a in ARR_APPS)


@lru_cache
def get_settings() -> Settings:
    return Settings()
