from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PREFLIGHT_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://preflight:preflight@127.0.0.1:5432/preflight"
    job_lease_seconds: int = Field(default=15, ge=1, le=300)
    worker_poll_seconds: float = Field(default=0.75, ge=0.05, le=10)
