"""Runtime settings for all three entrypoints (env-driven, ORIFLUX_ prefix)."""

import ipaddress
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ORIFLUX_")

    trusted_proxy_cidrs: str = ""
    trusted_proxy_hosts: str = ""  # fixed operator-controlled internal DNS names
    query_rate_limit_per_key: int = 120
    dashboard_rate_limit_per_session: int = 600
    query_rate_limit_per_ip: int = 600
    query_max_concurrent: int = 4
    # one dashboard screen fires ~25 queries at once: the excess waits for a
    # slot; both bounds keep the wait (and the buffered bodies) finite
    query_max_queued: int = 100
    query_queue_timeout_s: float = 15
    # ingest base URL written into the dashboard's snippets: the same-origin
    # nginx path by default (self-host), the central domain on a hosted instance
    public_ingest_url: str = "/ingest"
    request_max_bytes: int = 2_000_000

    redis_url: str = "redis://localhost:6379/0"

    clickhouse_host: str = "localhost"
    clickhouse_port: int = 8123
    clickhouse_user: str = "oriflux"
    clickhouse_password: str = "oriflux-dev"
    clickhouse_database: str = "oriflux"
    clickhouse_timeout_s: int = 60  # send/receive timeout per query (no infinite hangs)

    database_url: str = "postgresql+asyncpg://oriflux:oriflux-dev@localhost:5432/oriflux"

    # Dashboard auth (JWT + Google OAuth, ClipHaven pattern).
    # The client id is a public identifier; it is also the verified token
    # audience, so it must never be empty in a deployment with login.
    jwt_secret: str = "dev-jwt-secret-change-me"
    jwt_algorithm: Literal["HS256"] = "HS256"
    jwt_expire_minutes: int = 720
    google_client_id: str = (
        "1031899381936-8g3t4qvikt248nfe76lm5kmcs39ahesq.apps.googleusercontent.com"
    )

    # Ingest protection (PRD §9): per-key and per-IP rate limits, events/minute
    api_key_cache_ttl_s: float = 30.0
    ingest_rate_limit_per_key: int = 600
    # monthly event quota overshoot allowance before 429 (issue #60)
    ingest_quota_tolerance_pct: int = 10
    # Stripe billing (issue #63) — empty keys = billing disabled, instance
    # fully functional on the free/internal plans
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    # the DASHBOARD host (app.*) — Stripe checkout/portal return to its
    # /settings/org route, NOT the landing on the apex domain
    web_base_url: str = "https://app.oriflux.sponge-theory.dev"
    ingest_rate_limit_per_ip: int = 1200

    # Enrichment (issues #4, #14): local .mmdb databases + monthly refresh.
    # dbip (default) is keyless; maxmind stays available for key holders.
    geoip_dir: str = "./geoip"
    geoip_provider: str = "dbip"
    maxmind_license_key: str = ""
    ops_webhook_url: str = ""  # backup/refresh failure alerts (same as stack sidecars)

    # Alerting (issue #11)
    resend_api_key: str = ""  # empty → email channel disabled
    alert_email_from: str = "oriflux@sponge-theory.io"
    allow_private_webhooks: bool = False  # dev/test sinks only — NEVER in prod

    # AI layer (issue #33, PRD §6): local SPT Models only — never a cloud LLM
    spt_models_url: str = ""  # empty → every AI feature cleanly disabled
    spt_models_api_key: str = ""
    # real catalogue slugs: gemma-4 = strongest instruction follower (Ask
    # Oriflux compiles NL → typed query, correctness first); prod deploys with
    # the "default-vlm" alias, whose target is chosen on the SPT Models side
    # (gemma-4-26b-a4b-it as of 2026-08-27) — see deploy/docker-stack.yml; the
    # code default stays a concrete slug so a bare install works on any SPT
    # Models platform
    spt_chat_model: str = "gemma-4-26b-a4b-it"
    # JSON object merged into every /v1/chat/completions body — model-specific
    # knobs (e.g. Qwen3.8's {"chat_template_kwargs": {"enable_thinking": false}})
    # without hardcoding model names in the gateway. Explicit args always win.
    spt_chat_extra: str = ""
    spt_embed_model: str = "jina-embeddings-v5-text-small"
    ai_default_monthly_token_budget: int = 2_000_000  # per org; org column overrides

    # Connectors (issue #24): Fernet key for webhook secrets at rest
    fernet_key: str = ""  # empty → connector CRUD is disabled

    # Zeus infra read (issue #29): service-account session; empty → disabled
    zeus_url: str = ""
    zeus_username: str = ""
    zeus_password: str = ""

    # Exports (issue #30): daily CSV dumps to the in-stack MinIO
    minio_url: str = ""  # e.g. http://minio:9000 — empty disables scheduled dumps
    minio_access_key: str = ""
    minio_secret_key: str = ""
    minio_export_bucket: str = "oriflux-exports"

    batch_size: int = 500
    batch_block_ms: int = 1000
    # /healthz on the workers fails once a batcher has not completed a loop
    # iteration for this long (a hung insert; the loop ticks every block_ms).
    batch_stall_s: float = 120.0

    @field_validator("trusted_proxy_cidrs")
    @classmethod
    def valid_proxy_cidrs(cls, value: str) -> str:
        for cidr in value.split(","):
            if cidr.strip():
                ipaddress.ip_network(cidr.strip())
        return value


def get_settings() -> Settings:
    return Settings()
