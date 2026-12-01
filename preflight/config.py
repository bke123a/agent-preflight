from pathlib import Path
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PREFLIGHT_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://preflight:preflight@127.0.0.1:5432/preflight"
    job_lease_seconds: int = Field(default=15, ge=1, le=300)
    worker_poll_seconds: float = Field(default=0.75, ge=0.05, le=10)
    kubernetes_enabled: bool = False
    replay_enabled: bool = True
    kubernetes_url: str = "https://kubernetes.default.svc"
    kubernetes_credentials: Path = Path("/var/run/secrets/kubernetes.io/serviceaccount")
    prometheus_url: str = "http://prometheus.monitoring.svc:9090"
    cluster_timeout_seconds: float = Field(default=2, gt=0, le=10)
    discovery_interval_seconds: float = Field(default=3, ge=1)
    sample_seconds: int = Field(default=35, ge=10, le=120)
    rollout_namespace: str = "checkout"
    rollout_name: str = "checkout-api"
    rollout_route: str = "checkout"
    rollout_stable_service: str = "checkout-stable"
    rollout_canary_service: str = "checkout-canary"
    rollout_container: str = "checkout"
    github_repository: str = ""
    rollout_dependencies: list[str] = Field(default_factory=list, max_length=12)
    github_token: SecretStr = SecretStr("")
    github_timeout_seconds: float = Field(default=3, gt=0, le=5)
    investigations_enabled: bool = False
    telemetry_agent_url: str = "http://agent-telemetry:8000"
    changes_agent_url: str = "http://agent-changes:8000"
    history_agent_url: str = "http://agent-history:8000"
    rollout_targets: list[dict] = Field(default_factory=list, max_length=50)
    oidc_issuer: str = ""
    oidc_audience: str = ""
    oidc_jwks_url: str = ""
    oidc_client_id: str = ""
    oidc_scope: str = "openid profile"
    oidc_grants: dict[str, dict[str, list[str]]] = Field(default_factory=dict)
    knowledge_url: str = ""
    model_url: str = "https://ai.weiloo.com/v1"
    model_name: str = ""
    model_token: SecretStr = Field(
        default=SecretStr(""),
        validation_alias=AliasChoices("WEILOO_API_KEY", "PREFLIGHT_MODEL_TOKEN"),
    )
    model_timeout_seconds: float = Field(default=12, gt=0, le=30)

    def model_endpoint(self) -> str | None:
        if not self.model_name.strip():
            return None
        url = urlsplit(self.model_url)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError("PREFLIGHT_MODEL_URL must be an HTTP(S) base URL")
        if url.hostname == "ai.weiloo.com":
            if url.scheme != "https":
                raise ValueError("Weiloo requires HTTPS")
            if not self.model_token.get_secret_value().strip():
                raise ValueError("Set WEILOO_API_KEY when using the Weiloo model endpoint")
        return self.model_url
