import logging
from typing import Annotated, Any, Optional
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode
from functools import lru_cache
from urllib.parse import urlsplit

ALLOWED_JWT_ALGORITHMS = {"HS256", "HS384", "HS512"}
DEFAULT_ACCESS_TOKEN_MINUTES = 15
logger = logging.getLogger(__name__)


class Settings(BaseSettings):
    app_name: str = "AgriChain"
    app_env: str = "development"

    mongodb_uri: str = "mongodb://localhost:27017/agri_chain?replicaSet=rs0"
    database_name: str = "agri_chain"
    allow_standalone_dev: bool = False

    jwt_secret_key: str = "dev-secret-change-in-production"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = Field(DEFAULT_ACCESS_TOKEN_MINUTES, gt=0, le=60)
    auth_session_idle_timeout_minutes: int = Field(120, gt=0, le=43200)
    auth_session_absolute_timeout_hours: int = Field(12, gt=0, le=720)
    auth_session_renewal_threshold_seconds: int = Field(60, gt=0)
    auth_session_activity_update_interval_seconds: int = Field(60, gt=0)

    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:3000", "http://localhost:5173"]
    enable_docs: Optional[bool] = None
    trust_proxy_headers: bool = False
    trusted_proxy_ips: Annotated[list[str], NoDecode] = []

    auth_rate_limit_max_attempts: int = 5
    auth_rate_limit_window_seconds: int = 60
    auth_register_max_attempts: int = 10
    auth_register_window_seconds: int = 300
    bcrypt_max_concurrency: int = 8

    @field_validator("jwt_access_token_expire_minutes", mode="before")
    @classmethod
    def migrate_legacy_access_lifetime(cls, value: Any) -> Any:
        # The pre-session Render configuration explicitly set the old default.
        if str(value).strip() == "480":
            logger.warning(
                "Legacy JWT_ACCESS_TOKEN_EXPIRE_MINUTES=480 detected. Using %d minutes. "
                "Update the deployment setting to %d.",
                DEFAULT_ACCESS_TOKEN_MINUTES, DEFAULT_ACCESS_TOKEN_MINUTES,
            )
            return DEFAULT_ACCESS_TOKEN_MINUTES
        return value

    @field_validator("app_env", mode="before")
    @classmethod
    def normalize_app_env(cls, v: Any) -> str:
        val = str(v or "").strip().lower()
        if not val:
            raise ValueError("APP_ENV cannot be empty")
        return val

    @field_validator("cors_origins", "trusted_proxy_ips", mode="before")
    @classmethod
    def parse_csv_list(cls, v: Any) -> list[str]:
        if isinstance(v, str):
            return [item.strip() for item in v.split(",") if item.strip()]
        return v

    @property
    def docs_enabled(self) -> bool:
        if self.enable_docs is not None:
            return bool(self.enable_docs)
        return self.app_env in ("development", "test")

    @model_validator(mode="after")
    def validate_security_settings(self) -> "Settings":
        algo = (self.jwt_algorithm or "").strip().upper()
        if algo not in ALLOWED_JWT_ALGORITHMS:
            raise ValueError(f"Unsupported JWT_ALGORITHM: {self.jwt_algorithm}")
        self.jwt_algorithm = algo
        if self.auth_session_renewal_threshold_seconds >= self.jwt_access_token_expire_minutes * 60:
            raise ValueError("Renewal threshold must be shorter than the access token lifetime")
        if self.auth_session_activity_update_interval_seconds >= self.auth_session_idle_timeout_minutes * 60:
            raise ValueError("Activity interval must be shorter than the idle timeout")
        self.cors_origins = [origin.rstrip("/").lower() for origin in self.cors_origins]
        for origin in self.cors_origins:
            parsed = urlsplit(origin)
            if ("*" in origin or parsed.scheme not in ("http", "https") or not parsed.hostname
                    or parsed.username is not None or origin != f"{parsed.scheme}://{parsed.netloc}"):
                raise ValueError("Credentialed CORS requires explicit HTTP(S) origins")
        if self.app_env not in ("development", "test"):
            if self.jwt_secret_key == "dev-secret-change-in-production" or len(self.jwt_secret_key) < 32:
                raise ValueError("JWT_SECRET_KEY must be at least 32 characters outside development")
            if self.allow_standalone_dev:
                raise ValueError("ALLOW_STANDALONE_DEV cannot be enabled outside development/test")
        return self
    
    upload_directory: str = "uploads"
    max_file_size: int = 10 * 1024 * 1024  # 10MB
    
    ledger_chain_id: str = "AGRCHAIN-GLOBAL-001"
    ledger_genesis_hash: str = "0" * 64
    
    log_level: str = "INFO"
    admin_email: str | None = None
    admin_password: str | None = None
    
    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": False,
        "extra": "ignore",
    }


@lru_cache
def get_settings() -> Settings:
    return Settings()
