import os
import stat
from functools import lru_cache
from io import StringIO
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, DotEnvSettingsSource, SettingsConfigDict

from backend.release_profile import COMMUNITY_PROFILE, ReleaseProfile


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OPSBLAZE_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    database_url: str = Field(default="postgresql+asyncpg://opsblaze:opsblaze@localhost:5432/opsblaze", repr=False)
    projector_database_url: str = Field(default="", repr=False)  # Dedicated DB principal; never reuse main DSN.
    local_token: str | None = Field(default=None, repr=False)
    review_token: str | None = Field(default=None, repr=False)
    review_epoch: int = 1
    approval_ttl_seconds: int = 900
    oidc_issuer: str = ""
    oidc_audience: str = ""
    oidc_jwks_url: str = ""
    oidc_ca_file: str | None = None
    idp_event_audience: str = ""  # Dedicated signed revocation event audience
    environment: Literal["development", "production"] = "development"
    release_profile: ReleaseProfile = COMMUNITY_PROFILE
    effect_adapter: Literal["simulator"] = "simulator"
    live_policy_promotion: bool = False
    otel_traces_endpoint: str = ""  # Off by default; explicit collector only.
    otel_metrics_endpoint: str = ""  # Off by default; explicit collector only.
    otel_sample_ratio: float = Field(default=0.1, ge=0, le=1)
    temporal_address: str = "127.0.0.1:7233"
    temporal_namespace: str = "default"
    temporal_task_queue: str = "opsblaze-incidents-v1"
    worker_workflow_slots: int = Field(default=8, ge=2, le=64)
    worker_activity_slots: int = Field(default=8, ge=1, le=64)
    worker_workflow_polls: int = Field(default=5, ge=1, le=32)
    worker_activity_polls: int = Field(default=5, ge=1, le=32)
    dispatcher_concurrency: int = Field(default=8, ge=1, le=32)
    db_pool_size: int | None = Field(default=None, ge=5, le=100)
    db_max_overflow: int | None = Field(default=None, ge=0, le=100)
    temporal_tls_enabled: bool = False
    temporal_ca_file: Path | None = None
    temporal_server_name: str | None = None
    temporal_client_cert_file: Path | None = None
    temporal_client_key_file: Path | None = Field(default=None, repr=False)
    temporal_mtls_required: bool = False
    temporal_api_key: str | None = Field(default=None, repr=False)
    admission_limit_per_minute: int = 30
    max_active_incidents_per_tenant: int = 20
    max_active_incidents_global: int = 100
    stuck_after_seconds: int = 300
    worker_heartbeat_seconds: int = Field(default=10, ge=1, le=3600)
    worker_stale_seconds: int = Field(default=30, ge=1, le=86400)
    # Set separately on each authorized worker host; never assume a UUID
    # or hostname string proves physical isolation or actual failover.
    worker_host_id: str = ""
    # Opt-in G3 topology check for dispatcher + activity workers. A green
    # heartbeat still needs independent host inventory and fault evidence.
    min_distinct_worker_hosts: int = Field(default=2, ge=2, le=16)
    ui_event_retention_days: int = 7
    budget_counter_retention_days: int = 7
    max_probe_calls_per_incident: int = 3
    experience_retention_days: int = 7
    inference_mode: Literal["community", "local_only"] = "community"
    ai_advisory_enabled: bool = False
    ai_advisory_model: str = "gpt-6.2-sol"
    ai_token_limit_per_minute: int = 2048
    a2a_enabled: bool = False
    a2a_url: str = ""
    a2a_peer_sha256: dict[str, str] = Field(default_factory=dict, repr=False)
    a2a_revision: str = ""

    @model_validator(mode="after")
    def require_local_policy_consistency(self):
        if self.inference_mode == "local_only" and self.ai_advisory_enabled:
            raise ValueError("AI advisory is incompatible with local-only inference")
        return self

    @field_validator("local_token", "review_token")
    @classmethod
    def reject_sample_token(cls, value: str | None) -> str | None:
        if value in {"replace-with-a-long-random-local-token", "use-a-different-long-random-reviewer-token"}:
            return None
        if value is not None and (len(value) > 8192 or not value.isascii()
                                  or any(not 33 <= ord(c) <= 126 for c in value)):
            raise ValueError("local credentials must contain printable non-whitespace ASCII")
        return value

    @field_validator("live_policy_promotion")
    @classmethod
    def refuse_live_policy_promotion(cls, enabled: bool) -> bool:
        if enabled:
            raise ValueError("live policy promotion is unavailable in Community Edition")
        return enabled


MAX_CREDENTIAL_FILE_BYTES = 1024 * 1024


def _read_private_credentials(path: Path) -> dict[str, str | None]:
    """Read the same bounded regular file whose permissions and identity were verified."""
    try:
        listed = path.lstat()
        if not stat.S_ISREG(listed.st_mode) or listed.st_nlink != 1:
            raise ValueError("credentials file must be regular and have one link")
        # O_NONBLOCK prevents a replaced special file from blocking the open.
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as source:
            verified = os.fstat(source.fileno())
            if (not os.path.samestat(listed, verified)
                    or not stat.S_ISREG(verified.st_mode) or verified.st_nlink != 1):
                raise ValueError("credentials file changed or is not regular")
            if os.name == "posix" and (verified.st_uid != os.geteuid() or verified.st_mode & 0o077):
                raise ValueError("credentials file must be owned by the process user and private")
            if verified.st_size > MAX_CREDENTIAL_FILE_BYTES:
                raise ValueError("credentials file exceeds size limit")
            raw = source.read(MAX_CREDENTIAL_FILE_BYTES + 1)
            after = os.fstat(source.fileno())
            if (after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_nlink) != (
                verified.st_size, verified.st_mtime_ns, verified.st_ctime_ns, verified.st_nlink
            ):
                raise ValueError("credentials file changed during read")
    except OSError:
        raise ValueError("OPSBLAZE_CREDENTIALS_FILE must name an existing local file") from None
    if len(raw) > MAX_CREDENTIAL_FILE_BYTES:
        raise ValueError("credentials file exceeds size limit")
    try:
        contents = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("credentials file must be UTF-8") from None
    # Same dotenv interpolation/parser as Pydantic's ordinary dotenv source.
    return dict(dotenv_values(stream=StringIO(contents)))


@lru_cache
def get_settings() -> Settings:
    credentials_file = os.environ.get("OPSBLAZE_CREDENTIALS_FILE")
    if not credentials_file:
        return Settings()
    loaded = _read_private_credentials(Path(credentials_file))

    class PrivateSettings(Settings):
        @classmethod
        def settings_customise_sources(cls, settings_cls, init_settings, env_settings,
                                       dotenv_settings, file_secret_settings):
            # Keep process-environment > explicitly supplied credentials > local .env.
            # DotEnvSettingsSource retains Pydantic's normal coercion and JSON parsing.
            private = DotEnvSettingsSource(settings_cls, env_file=None)
            private.env_vars = {name if private.case_sensitive else name.lower(): value
                                for name, value in loaded.items()}
            return init_settings, env_settings, private, dotenv_settings, file_secret_settings

    try:
        return PrivateSettings()
    finally:
        # Do not retain unrecognized dotenv entries in the temporary subclass closure.
        loaded.clear()


def require_external_inference() -> None:
    if get_settings().inference_mode == "local_only":
        raise ValueError("external inference is disabled in local-only mode")
