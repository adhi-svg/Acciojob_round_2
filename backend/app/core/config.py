from functools import lru_cache
from pathlib import Path
from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_ENV_FILE = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    app_name: str = "TomatoX"
    environment: str = "development"
    database_url: str = "sqlite:///./tomatox.db"
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"
    jwt_secret_key: str = "change-me-in-development"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 1440
    webhook_secret: str = ""
    enable_eval_actors: bool = False
    enable_admin_registration: bool = False
    admin_registration_token: str = ""
    cors_origins: str = "http://localhost:5173"
    offer_ttl_seconds: int = 30
    rider_offline_seconds: int = 60

    model_config = SettingsConfigDict(env_file=ROOT_ENV_FILE, extra="ignore")

    @model_validator(mode="after")
    def validate_production_settings(self):
        if self.environment.strip().lower() != "production":
            return self

        invalid = []
        if (
            len(self.jwt_secret_key) < 32
            or self.jwt_secret_key == "change-me-in-development"
            or "replace-with" in self.jwt_secret_key.lower()
        ):
            invalid.append("JWT_SECRET_KEY")
        if (
            len(self.webhook_secret) < 32
            or "replace-with" in self.webhook_secret.lower()
        ):
            invalid.append("WEBHOOK_SECRET")
        if not self.database_url.startswith(("postgresql://", "postgresql+")):
            invalid.append("DATABASE_URL")
        origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        if not origins or "*" in origins:
            invalid.append("CORS_ORIGINS")
        if self.enable_eval_actors or self.enable_admin_registration:
            invalid.append("ENABLE_EVAL_ACTORS/ENABLE_ADMIN_REGISTRATION")
        if self.jwt_secret_key == self.webhook_secret:
            invalid.append("JWT_SECRET_KEY/WEBHOOK_SECRET must differ")
        if invalid:
            raise ValueError("Invalid production settings: " + ", ".join(invalid))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
