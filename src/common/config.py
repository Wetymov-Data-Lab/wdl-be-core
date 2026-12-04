from functools import lru_cache
from typing import Literal

from pydantic import AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # ---------------------------------------------------------------------------
    # App
    # ---------------------------------------------------------------------------

    APP_VERSION:     str        = "0.1.0"
    PROJECT_NAME:    str        = "WDL Core API"
    PROJECT_DESC:    str        = "API системы визуализации связей баз данных"
    ENVIRONMENT:     Literal["development", "test", "production"] = "development"

    DEBUG:           bool       = False

    CORS_DISABLE:    bool       = False
    CORS_REGEX:      str        = r"https://.*\.wdl\.ru"
    PROD_SERVER_URL: str | None = None

    # ---------------------------------------------------------------------------
    # PostgreSQL
    # ---------------------------------------------------------------------------

    POSTGRES_SERVER:               str | None = "localhost"
    POSTGRES_USER:                 str | None = "postgres"
    POSTGRES_PASSWORD:             str | None = "postgres"
    POSTGRES_DB:                   str | None = "postgres"
    POSTGRES_PORT:                 str | None = "5432"
    SQLALCHEMY_ASYNC_DATABASE_URI: str | None = None
    SQLALCHEMY_ECHO:               bool       = False
    DATABASE_CREATE_TABLES:        bool       = True

    # ---------------------------------------------------------------------------
    # Identity / JWT
    # ---------------------------------------------------------------------------

    JWT_SECRET_KEY: SecretStr = Field(
        default=SecretStr("development-only-change-me-at-least-32-chars"),
        min_length=32,
    )
    JWT_ISSUER:        str = "wdl-identity"
    JWT_AUDIENCE:      str = "wdl-api"
    IDENTITY_TOKEN_URL: str = "http://localhost:8002/oauth/token"

    # AI proposal preview
    AI_ENABLED: bool = False
    AI_SERVICE_URL: AnyHttpUrl = AnyHttpUrl("http://localhost:8003")
    AI_INTERNAL_TOKEN: SecretStr = SecretStr("")
    AI_TIMEOUT_SECONDS: float = Field(default=190, gt=0, le=1_900)
    AI_MAX_REQUEST_BYTES: int = Field(default=250_000, ge=1_024, le=2_000_000)
    AI_MAX_RESPONSE_BYTES: int = Field(default=1_000_000, ge=1_024, le=10_000_000)

    @model_validator(mode="after")
    def validate_ai_settings(self) -> "Settings":
        if self.AI_ENABLED and len(self.AI_INTERNAL_TOKEN.get_secret_value()) < 32:
            raise ValueError("AI_INTERNAL_TOKEN must contain at least 32 characters")
        return self

    @model_validator(mode="after")
    def assemble_database_uri(self) -> "Settings":
        if not self.SQLALCHEMY_ASYNC_DATABASE_URI:
            self.SQLALCHEMY_ASYNC_DATABASE_URI = (
                f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
                f"@{self.POSTGRES_SERVER}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
            )
        return self

    @model_validator(mode="after")
    def reject_unsafe_production_settings(self) -> "Settings":
        if self.ENVIRONMENT != "production":
            return self
        if self.JWT_SECRET_KEY.get_secret_value() in {
            "development-only-change-me-at-least-32-chars",
            "replace-with-at-least-32-random-characters",
        }:
            raise ValueError("JWT_SECRET_KEY must be changed in production")
        if self.POSTGRES_PASSWORD in {None, "", "admin", "postgres"}:
            raise ValueError("POSTGRES_PASSWORD must be changed in production")
        if self.DEBUG:
            raise ValueError("DEBUG must be disabled in production")
        if self.CORS_DISABLE or self.CORS_REGEX.strip() in {"*", ".*", "^.*$"}:
            raise ValueError("Wildcard CORS must be disabled in production")
        return self

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
