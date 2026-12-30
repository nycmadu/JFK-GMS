"""Settings. Everything secret comes from the environment; nothing secret has a default."""

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class FeedConfig(BaseModel):
    name: str
    host: str
    vpn: str
    username: str
    password: SecretStr
    queue: str


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    app_mode: Literal["live", "demo"] = "live"
    airport: str = "KJFK"
    database_url: str = "postgresql+asyncpg://gms:gms@localhost:5432/gms"
    log_level: str = "INFO"
    retention_days: int = Field(30, ge=2)

    # Shared secret for POST /api/ingest/* and gate closures. Unset = those endpoints are off.
    ingest_api_key: SecretStr | None = None
    # Optional browser origins allowed for cross-origin API/WebSocket use (comma separated).
    allowed_origins: str = ""

    # FAA SWIM (SCDS). Each feed is its own subscription; blank username = feed off.
    swim_tls_validate: bool = True
    swim_trust_store_dir: str = "/etc/ssl/certs"
    stdds_host: str = "tcps://ems2.swim.faa.gov:55443"
    stdds_vpn: str = "STDDS"
    stdds_user: str = ""
    stdds_pass: SecretStr = SecretStr("")
    stdds_queue: str = ""
    tfms_host: str = "tcps://ems2.swim.faa.gov:55443"
    tfms_vpn: str = "TFMS"
    tfms_user: str = ""
    tfms_pass: SecretStr = SecretStr("")
    tfms_queue: str = ""
    tfdm_host: str = "tcps://ems3.swim.faa.gov:55443"
    tfdm_vpn: str = "TFDM"
    tfdm_user: str = ""
    tfdm_pass: SecretStr = SecretStr("")
    tfdm_queue: str = ""
    sfdps_host: str = "tcps://ems2.swim.faa.gov:55443"
    sfdps_vpn: str = "FDPS"
    sfdps_user: str = ""
    sfdps_pass: SecretStr = SecretStr("")
    sfdps_queue: str = ""

    # Supplemental sources
    aeroapi_key: SecretStr | None = None
    aeroapi_poll_seconds: int = Field(600, ge=60)
    supplemental_url: str = ""
    supplemental_name: str = "SUPPLEMENTAL"
    supplemental_auth_header: str = "Authorization"
    supplemental_auth_value: SecretStr | None = None
    supplemental_mapping_file: str = ""
    supplemental_poll_seconds: int = Field(120, ge=10)

    # One callsign or tail per line/first CSV column; matching flights are dropped on ingest.
    ladd_file: str = ""

    # Gate planning
    gate_buffer_minutes: int = Field(15, ge=0)
    min_turn_minutes: int = Field(35, ge=10)
    taxi_out_minutes: int = Field(22, ge=0)
    taxi_in_minutes: int = Field(9, ge=0)

    @model_validator(mode="after")
    def _feeds_complete(self):
        for n in ("stdds", "tfms", "tfdm", "sfdps"):
            if getattr(self, f"{n}_user") and not (
                getattr(self, f"{n}_pass").get_secret_value() and getattr(self, f"{n}_queue")
            ):
                raise ValueError(f"{n.upper()}_USER is set but {n.upper()}_PASS or {n.upper()}_QUEUE is missing")
        return self

    def feeds(self) -> list[FeedConfig]:
        return [
            FeedConfig(
                name=n.upper(),
                **{k: getattr(self, f"{n}_{s}") for k, s in
                   (("host", "host"), ("vpn", "vpn"), ("username", "user"), ("password", "pass"), ("queue", "queue"))},
            )
            for n in ("stdds", "tfms", "tfdm", "sfdps")
        ]


@lru_cache
def get_settings() -> Settings:
    return Settings()
