from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
import hashlib
from ipaddress import IPv4Network, IPv6Network, ip_network
import os
from pathlib import Path
import ssl
import stat
import threading
from typing import Any
from typing import Literal, Self
from urllib.parse import urlparse

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from app.core.time_limits import within


SECRET_FILE_FIELDS = frozenset(
    {
        "app_encryption_key",
        "auth_encryption_key",
        "directory_bind_password",
        "celery_broker_url",
        "database_url",
        "database_direct_url",
        "neo4j_admin_password",
        "neo4j_password",
        "oidc_client_secret",
        "opensearch_admin_password",
        "opensearch_password",
        "redis_url",
        "s3_access_key_id",
        "s3_secret_access_key",
        "break_glass_initial_password",
    }
)


class SecretFileSettingsSource(PydanticBaseSettingsSource):
    """Load explicitly allowlisted settings from operator-owned *_FILE paths."""

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    @staticmethod
    def _read(path_value: str, *, production: bool) -> str:
        path = Path(path_value)
        try:
            details = path.lstat()
        except OSError as exc:
            raise ValueError("Configured Secret file is unavailable") from exc
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
            raise ValueError("Configured Secret path must be a regular file")
        managed_runtime_secret = path.is_absolute() and str(path).startswith("/run/secrets/")
        if production and not managed_runtime_secret and stat.S_IMODE(details.st_mode) & 0o077:
            raise ValueError("Production Secret files must not grant group or other permissions")
        try:
            value = path.read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as exc:
            raise ValueError("Configured Secret file cannot be read") from exc
        if not value:
            raise ValueError("Configured Secret file is empty")
        return value

    def __call__(self) -> dict[str, Any]:
        production = str(os.environ.get("APP_ENV") or self.current_state.get("app_env") or "").lower() == "production"
        values: dict[str, Any] = {}
        for field_name in SECRET_FILE_FIELDS & self.settings_cls.model_fields.keys():
            alias = self.settings_cls.model_fields[field_name].validation_alias
            env_name = alias if isinstance(alias, str) else field_name.upper()
            file_path = os.environ.get(f"{env_name}_FILE", "").strip()
            if not file_path:
                continue
            file_value = self._read(file_path, production=production)
            direct_value = os.environ.get(env_name)
            if direct_value is not None and direct_value != file_value and production:
                raise ValueError(f"{env_name} and {env_name}_FILE conflict")
            if direct_value is None:
                values[alias if isinstance(alias, str) else field_name] = file_value
        return values


class MigrationTargetSettings(BaseSettings):
    """Release target shared with Frontend init; no database credentials."""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")
    migration_required_version: str = Field(default="", max_length=80, pattern=r"^$|^[0-9]+(?:[._][0-9]+)*$")
    migration_required_checksum: int | None = Field(default=None, ge=-(2**31), le=2**31 - 1)
    migration_baseline_checksum: int | None = Field(default=None, ge=-(2**31), le=2**31 - 1)
    migration_check_timeout_seconds: int = Field(default=10, ge=1, le=60)

    @field_validator("migration_required_checksum", "migration_baseline_checksum", mode="before")
    @classmethod
    def validate_migration_checksum(cls, value: Any) -> int | None:
        if value is None or value == "":
            return None  # The runtime gate rejects missing contracts.
        if type(value) is int:
            return value
        if isinstance(value, str):
            unsigned = value[1:] if value.startswith("-") else value
            if unsigned and unsigned.isascii() and unsigned.isdecimal():
                return int(value)
        raise ValueError("Migration checksum must be a signed 32-bit integer")

    @classmethod
    def settings_customise_sources(
        cls, settings_cls: type[BaseSettings], init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource, dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, env_settings, dotenv_settings, SecretFileSettingsSource(settings_cls), file_secret_settings)


class MigrationProbeSettings(MigrationTargetSettings):
    """Read-only database probe; no unrelated application credentials."""

    database_url: SecretStr


class Settings(MigrationProbeSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    log_format: Literal["json", "text"] = "json"
    cors_allowed_origins: str = "http://127.0.0.1:3000,http://localhost:3000"
    frontend_app_origin: str = "http://127.0.0.1:3000"

    database_url: SecretStr = SecretStr("postgresql+psycopg2://postgres:postgres@127.0.0.1:5432/nomosmart")
    # CHG-614 DIRECT614-001: a direct PostgreSQL connection for work that keeps session state (the index-layout upgrade's
    # advisory lock) when DATABASE_URL points at a transaction-mode pooler. Empty means "use DATABASE_URL".
    database_direct_url: SecretStr = Field(default=SecretStr(""), validation_alias="NOMOSMART_DATABASE_DIRECT_URL")
    # CHG-614 POOLMODE614-001: "transaction" when DATABASE_URL points at a transaction-mode PgBouncer. Connections then
    # carry no startup options and the timeouts below are set with SET LOCAL at the start of each transaction.
    db_pooler_mode: Literal["none", "transaction"] = Field(default="none", validation_alias="NOMOSMART_DB_POOLER_MODE")
    model_usage_write_timeout_seconds: int = Field(default=10, ge=1, le=60, validation_alias="NOMOSMART_MODEL_USAGE_WRITE_TIMEOUT_SECONDS")
    # CHG-528 TAGPAR528-001: simultaneous Tagging model calls of one pipeline auto-tag step; 1 asks one at a time.
    tagging_max_concurrency: int = Field(default=1, ge=1, le=16, validation_alias="NOMOSMART_TAGGING_MAX_CONCURRENCY")
    # CHG-529 RLRETRY529-001: retries after 429/503/529 for Tagging, Embedding build and OCR calls; 0 = never retry.
    # A model's config `retry_max_attempts` / `retry_max_wait_seconds` takes precedence (RLRETRY529-002).
    provider_retry_max_attempts: int = Field(default=0, ge=0, le=10, validation_alias="NOMOSMART_PROVIDER_RETRY_MAX_ATTEMPTS")
    provider_retry_max_wait_seconds: int = Field(default=30, ge=1, le=120, validation_alias="NOMOSMART_PROVIDER_RETRY_MAX_WAIT_SECONDS")
    db_pool_size: int = Field(default=10, ge=1, le=200, validation_alias="NOMOSMART_DB_POOL_SIZE")
    db_max_overflow: int = Field(default=20, ge=0, le=400, validation_alias="NOMOSMART_DB_MAX_OVERFLOW")
    db_pool_timeout_seconds: int = Field(default=30, ge=1, le=600, validation_alias="NOMOSMART_DB_POOL_TIMEOUT_SECONDS")
    # CHG-606 APITHREADS606-001: threads one backend process runs synchronous requests and `run_blocking` work on
    # (the framework default is 40). A question waits for its model on one of them.
    api_threads: int = Field(default=40, ge=1, le=1000, validation_alias="NOMOSMART_API_THREADS")
    # 0 keeps the PostgreSQL server default (no limit). Since CHG-606 a question returns its connection
    # before every model call, so an idle-in-transaction limit (for example 60000) no longer has to
    # exceed the provider timeout.
    db_statement_timeout_ms: int = Field(default=0, ge=0, le=86400000, validation_alias="NOMOSMART_DB_STATEMENT_TIMEOUT_MS")
    db_idle_in_transaction_timeout_ms: int = Field(default=0, ge=0, le=86400000, validation_alias="NOMOSMART_DB_IDLE_IN_TRANSACTION_TIMEOUT_MS")
    redis_url: SecretStr = SecretStr("redis://127.0.0.1:6379/0")
    # CHG-579 SECRETS579-001: empty means "use REDIS_URL"; the broker and the application share one Redis database.
    celery_broker_url: SecretStr = SecretStr("")
    redis_ha_mode: Literal["standalone", "sentinel"] = "standalone"
    redis_sentinel_nodes: str = ""
    redis_sentinel_master_name: str = "nomosmart"
    redis_sentinel_username: str = "nomosmart"
    redis_sentinel_password: SecretStr = SecretStr("")
    redis_tls_ca_cert_path: str = ""

    s3_endpoint_url: str = "http://127.0.0.1:9000"
    s3_region: str = "us-east-1"
    s3_bucket: str = "nomosmart"
    s3_object_prefix: str = ""
    s3_access_key_id: SecretStr = SecretStr("")
    s3_secret_access_key: SecretStr = SecretStr("")
    s3_verify_tls: bool = False
    s3_ca_cert_path: str = ""

    opensearch_url: str = "https://127.0.0.1:9200"
    opensearch_username: SecretStr = SecretStr("nomosmart")
    opensearch_password: SecretStr = SecretStr("")
    opensearch_verify_tls: bool = False
    opensearch_index_prefix: str = "nomosmart-dev"
    opensearch_staging_live_write: bool = True
    # CHG-579 REPLICA579-001: "auto" (0 on one data node, 1 on more) or a whole number.
    opensearch_index_replicas: str = Field(default="auto", pattern=r"^(auto|[0-9])$")
    # CHG-604 SHARD604-001: primary shards of every new layout-3 index (fixed once the index exists).
    opensearch_index_shards: int = Field(default=1, ge=1, le=1024)
    opensearch_ca_cert_path: str = ""

    neo4j_uri: str = "bolt://127.0.0.1:7687"
    neo4j_database: str = "neo4j"
    neo4j_username: SecretStr = SecretStr("nomosmart")
    neo4j_password: SecretStr = SecretStr("")
    neo4j_ca_cert_path: str = ""

    oidc_issuer_url: str = "http://127.0.0.1:8080/realms/nomosmart"
    oidc_client_secret: SecretStr = SecretStr("")
    deployment_phase: Literal["onboarding", "operational", "factory_acceptance"] = "operational"
    auth_bootstrap_configuration: str = ""
    directory_bind_password: SecretStr = SecretStr("")
    auth_endpoint_allowed_hosts: str = ""
    auth_endpoint_allowed_cidrs: str = ""
    auth_trust_root: str = "/run/nomosmart-ca"
    auth_encryption_key_id: str = "primary"
    auth_encryption_key: SecretStr = SecretStr("")
    auth_encryption_previous_keys_file: str = ""
    auth_session_idle_seconds: Literal[1800] = 1800
    auth_flow_ttl_seconds: Literal[300] = 300
    auth_emergency_ttl_seconds: Literal[900] = 900
    auth_login_attempts_per_minute: int = Field(default=10, ge=1, le=100)
    auth_network_timeout_seconds: int = Field(default=10, ge=1, le=60)
    auth_emergency_username: str = "nomosmart-emergency"
    break_glass_runbook_uri: str = ""
    break_glass_alerting_evidence: str = ""
    identity_sync_timezone: str = "Asia/Taipei"
    identity_sync_scope: Literal["people", "groups", "people_and_groups"] = "people_and_groups"
    identity_sync_queue_timeout_seconds: int = Field(default=300, ge=30, le=3600)
    identity_sync_run_timeout_seconds: int = Field(default=1800, ge=300, le=86400)
    identity_sync_heartbeat_seconds: int = Field(default=30, ge=10, le=300)

    app_encryption_key: SecretStr = SecretStr("0" * 64)
    # CHG-586 UPLOAD586-001: 45 MB, the native PDF OCR input limit of the supported OCR model (was 100).
    max_upload_size_mb: int = Field(
        default=45,
        ge=1,
        le=10240,
        validation_alias=AliasChoices("NOMOSMART_DOCUMENT_MAX_UPLOAD_SIZE_MB", "MAX_UPLOAD_SIZE_MB"),
    )
    # CHG-586 TEXTLIMIT586-001: most text one document may carry, in product tokens (English about 7 bytes a token,
    # one Chinese character a token); checked at the end of station 1 and when the full text is saved.
    document_max_text_tokens: int = Field(default=290000, ge=1000, le=10000000, validation_alias="NOMOSMART_DOCUMENT_MAX_TEXT_TOKENS")
    content_edit_max_utf8_bytes: int = Field(default=10485760, ge=1024, le=1073741824, validation_alias="NOMOSMART_CONTENT_EDIT_MAX_UTF8_BYTES")
    staging_retention_lease_seconds: int = Field(default=300, ge=30, le=3600)
    staging_retention_retry_seconds: int = Field(default=300, ge=30, le=86400)
    staging_retention_batch_size: int = Field(default=100, ge=1, le=1000)
    staging_retention_recovery_seconds: int = Field(default=60, ge=10, le=3600)
    @field_validator("staging_retention_lease_seconds", "staging_retention_retry_seconds", "staging_retention_batch_size", "staging_retention_recovery_seconds", mode="before")
    @classmethod
    def validate_retention_integer(cls, value: Any) -> Any:
        if isinstance(value, bool) or not (isinstance(value, int) or isinstance(value, str) and value.isascii() and value.isdecimal()):
            raise ValueError("Retention operation limits must be finite integers")
        return value

    upload_request_max_size_mb: int | None = Field(default=None, ge=2, le=10241, validation_alias="DOCUMENT_UPLOAD_REQUEST_MAX_SIZE_MB")
    upload_max_inflight: int = Field(default=2, ge=1, le=16, validation_alias="NOMOSMART_UPLOAD_MAX_INFLIGHT")
    upload_io_chunk_kib: int = Field(default=64, ge=4, le=1024, validation_alias="NOMOSMART_UPLOAD_IO_CHUNK_KIB")
    upload_metadata_max_kib: int = Field(default=1024, ge=64, le=4096, validation_alias="NOMOSMART_UPLOAD_METADATA_MAX_KIB")
    upload_part_header_max_kib: int = Field(default=16, ge=4, le=64, validation_alias="NOMOSMART_UPLOAD_PART_HEADER_MAX_KIB")
    upload_idle_timeout_seconds: int = Field(default=60, ge=5, le=600, validation_alias="NOMOSMART_UPLOAD_IDLE_TIMEOUT_SECONDS")
    upload_total_timeout_seconds: int = Field(default=600, ge=10, le=3600, validation_alias="NOMOSMART_UPLOAD_TOTAL_TIMEOUT_SECONDS")
    upload_scratch_dir: str = Field(default="/tmp/nomosmart-upload", validation_alias="NOMOSMART_UPLOAD_SCRATCH_DIR")
    # CHG-547 HEART547-001: the probe (app.worker_heartbeat) reads the same variable; keep name and default in step.
    worker_heartbeat_dir: str = Field(default="/run/nomosmart-worker", pattern=r"^/", validation_alias="NOMOSMART_WORKER_HEARTBEAT_DIR")
    upload_scratch_max_mib: int = Field(default=256, ge=18, le=163872, validation_alias="NOMOSMART_UPLOAD_SCRATCH_MAX_MIB")

    @property
    def upload_request_max_bytes(self) -> int:
        return (self.upload_request_max_size_mb or self.max_upload_size_mb + 1) * 1024 * 1024

    @field_validator("upload_request_max_size_mb", "upload_max_inflight", "upload_io_chunk_kib", "upload_metadata_max_kib", "upload_part_header_max_kib", "upload_idle_timeout_seconds", "upload_total_timeout_seconds", "upload_scratch_max_mib", mode="before")
    @classmethod
    def validate_upload_integer(cls, value: Any) -> Any:
        if value is not None and (isinstance(value, bool) or not (isinstance(value, int) or isinstance(value, str) and value.isascii() and value.isdecimal())):
            raise ValueError("Upload limits must be finite integers")
        return value

    @model_validator(mode="after")
    def validate_upload_limits(self) -> Self:
        if self.upload_request_max_bytes < (self.max_upload_size_mb + 1) * 1024 * 1024:
            raise ValueError("Upload request limit must include multipart overhead")
        if self.upload_part_header_max_kib > self.upload_metadata_max_kib:
            raise ValueError("Upload part header limit exceeds metadata budget")
        if self.upload_total_timeout_seconds < self.upload_idle_timeout_seconds:
            raise ValueError("Upload total timeout must be at least the idle timeout")
        if self.upload_scratch_max_mib * 1024 * 1024 < self.upload_max_inflight * self.upload_request_max_bytes + 16 * 1024 * 1024:
            raise ValueError("Upload scratch capacity must cover all slots plus 16 MiB")
        if not Path(self.upload_scratch_dir).is_absolute():
            raise ValueError("Upload scratch directory must be absolute")
        return self
    ingestion_worker_lease_seconds: int = Field(default=300, ge=30, le=3600)
    embedding_capabilities_file: str = Field(default="", validation_alias=AliasChoices("NOMOSMART_EMBEDDING_CAPABILITIES_FILE", "embedding_capabilities_file"))
    target_chunk_tokens: int = Field(default=500, ge=16, le=100000)
    max_chunk_tokens: int = Field(default=700, ge=16, le=100000)
    min_chunk_tokens: int = Field(default=80, ge=1, le=100000)
    chunk_overlap_tokens: int = Field(default=60, ge=0, le=50000)
    heading_context_enabled: bool = True
    max_heading_depth: int = Field(default=4, ge=1, le=12)
    max_context_prefix_tokens: int = Field(default=96, ge=1, le=2000)
    document_title_context_enabled: bool = True
    table_chunk_max_rows: int = Field(default=10, ge=1, le=1000)
    remove_repeated_header_footer: bool = True
    ocr_max_input_bytes: int = Field(default=45000000, ge=1, le=1024**3, validation_alias="NOMOSMART_OCR_MAX_INPUT_BYTES")
    ocr_max_request_bytes: int = Field(default=67108864, ge=1, le=2**31-1, validation_alias="NOMOSMART_OCR_MAX_REQUEST_BYTES")
    ocr_max_response_bytes: int = Field(default=8388608, ge=1, le=2**31-1, validation_alias="NOMOSMART_OCR_MAX_RESPONSE_BYTES")
    ocr_document_timeout_seconds: int = Field(default=120, ge=1, le=1800, validation_alias="NOMOSMART_OCR_DOCUMENT_TIMEOUT_SECONDS")
    celery_global_keyprefix: str = ""
    celery_visibility_timeout_seconds: int = Field(default=3600, ge=300, le=172800, validation_alias="NOMOSMART_CELERY_VISIBILITY_TIMEOUT_SECONDS")
    # Scheduling/maintenance tasks finish in seconds; long work tasks (OCR,
    # directory sync, validation, graph sync...) are unlimited unless set (0).
    celery_short_task_soft_time_limit_seconds: int = Field(default=300, ge=0, le=86400, validation_alias="NOMOSMART_CELERY_SHORT_TASK_SOFT_TIME_LIMIT_SECONDS")
    celery_long_task_soft_time_limit_seconds: int = Field(default=0, ge=0, le=172800, validation_alias="NOMOSMART_CELERY_LONG_TASK_SOFT_TIME_LIMIT_SECONDS")
    # OPT424-019: Celery beat intervals (seconds) for the periodic scheduling and maintenance tasks.
    beat_directory_schedule_check_seconds: int = Field(default=60, ge=10, le=3600, validation_alias="NOMOSMART_BEAT_DIRECTORY_SCHEDULE_CHECK_SECONDS")
    beat_data_source_sync_seconds: int = Field(default=60, ge=10, le=3600, validation_alias="NOMOSMART_BEAT_DATA_SOURCE_SYNC_SECONDS")
    beat_outbox_dispatch_seconds: int = Field(default=10, ge=1, le=600, validation_alias="NOMOSMART_BEAT_OUTBOX_DISPATCH_SECONDS")
    beat_archive_recovery_seconds: int = Field(default=60, ge=10, le=3600, validation_alias="NOMOSMART_BEAT_ARCHIVE_RECOVERY_SECONDS")
    beat_auth_retention_cleanup_seconds: int = Field(default=86400, ge=300, le=604800, validation_alias="NOMOSMART_BEAT_AUTH_RETENTION_CLEANUP_SECONDS")
    beat_public_api_retention_cleanup_seconds: int = Field(default=86400, ge=300, le=604800, validation_alias="NOMOSMART_BEAT_PUBLIC_API_RETENTION_CLEANUP_SECONDS")
    # OPT424-019: provider defaults used when a model has no endpoint/base_url or version of its own.
    provider_openai_base_url: str = Field(default="https://api.openai.com/v1", validation_alias="NOMOSMART_PROVIDER_OPENAI_BASE_URL")
    provider_gemini_base_url: str = Field(default="https://generativelanguage.googleapis.com/v1beta", validation_alias="NOMOSMART_PROVIDER_GEMINI_BASE_URL")
    provider_gemini_api_version: str = Field(default="v1beta", validation_alias="NOMOSMART_PROVIDER_GEMINI_API_VERSION")
    provider_anthropic_base_url: str = Field(default="https://api.anthropic.com/v1", validation_alias="NOMOSMART_PROVIDER_ANTHROPIC_BASE_URL")
    provider_anthropic_version: str = Field(default="2023-06-01", validation_alias="NOMOSMART_PROVIDER_ANTHROPIC_VERSION")
    # CHG-425 FIX425-007 / FIX425-001: OpenAI default output cap and connection-test probe output cap.
    provider_openai_default_max_output_tokens: int = Field(default=8000, ge=16, le=128000, validation_alias="NOMOSMART_PROVIDER_OPENAI_DEFAULT_MAX_OUTPUT_TOKENS")
    provider_probe_max_output_tokens: int = Field(default=16, ge=1, le=1024, validation_alias="NOMOSMART_PROVIDER_PROBE_MAX_OUTPUT_TOKENS")
    # Optional ceilings; DB policy remains required, with no local business fallback.
    file_processing_capabilities_json: str = "{}"
    file_processing_worker_runtime_id: str = ""
    http_source_allowed_hosts: str = ""
    http_source_allowed_cidrs: str = ""
    public_api_rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    public_api_invalid_auth_requests_per_minute: int = Field(default=20, ge=1, le=10000)
    public_api_idempotency_ttl_hours: int = Field(default=24, ge=1, le=720)
    public_api_idempotency_lease_seconds: int = Field(default=300, ge=30, le=3600)
    public_api_content_retention_days: int = Field(default=30, ge=1, le=3650)
    public_api_record_retention_days: int = Field(default=365, ge=1, le=3650)
    validation_max_attempts: int = Field(default=3, ge=1, le=10)
    # CHG-435 MTURN435-004: multi-turn context sent with a follow-up question (D435-01: characters).
    chat_history_max_turns: int = Field(default=5, ge=1, le=20)
    chat_history_max_characters: int = Field(default=12000, ge=1000, le=100000)
    # CHG-436 MTVAL436-002: questions allowed in one multi-turn validation scenario.
    validation_scenario_max_turns: int = Field(default=20, ge=2, le=50)
    # CHG-442 REF442-006: Q&A adds chunks of documents linked by references to the retrieved ones.
    report_export_batch_size: int = Field(default=500, ge=50, le=2000)
    report_export_timeout_seconds: int = Field(default=300, ge=30, le=3600)
    # CHG-608 REPORTTIMEOUT608-001: statement timeout of the report summary and approval statistics.
    report_query_timeout_seconds: int = Field(default=30, ge=5, le=300, validation_alias="NOMOSMART_REPORT_QUERY_TIMEOUT_SECONDS")
    deployment_bootstrap_release: str = ""
    kubernetes_secret_mount_root: str = "/var/run/nomosmart-secrets"
    compose_secret_mount_root: str = "/run/secrets"
    runtime_secret_allowed_refs: str = ""

    @field_validator("app_encryption_key")
    @classmethod
    def validate_encryption_key(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if len(raw) != 64:
            raise ValueError("APP_ENCRYPTION_KEY must be 64 hexadecimal characters")
        try:
            bytes.fromhex(raw)
        except ValueError as exc:
            raise ValueError("APP_ENCRYPTION_KEY must be valid hexadecimal") from exc
        return value

    @field_validator("auth_encryption_key")
    @classmethod
    def validate_auth_encryption_key(cls, value: SecretStr) -> SecretStr:
        if value.get_secret_value():
            return cls.validate_encryption_key(value)
        return value

    @field_validator("auth_session_idle_seconds", "auth_flow_ttl_seconds", "auth_emergency_ttl_seconds", mode="before")
    @classmethod
    def parse_fixed_auth_seconds(cls, value: Any) -> Any:
        # Environment variables are strings; the Literal still enforces policy.
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            return int(value)
        return value


    @field_validator("http_source_allowed_cidrs")
    @classmethod
    def validate_network_cidrs(cls, value: str) -> str:
        for item in (part.strip() for part in value.split(",")):
            if item:
                try:
                    ip_network(item, strict=False)
                except ValueError as exc:
                    raise ValueError("Network allowlists must use valid IPv4 or IPv6 CIDR notation") from exc
        return value

    @field_validator("http_source_allowed_hosts")
    @classmethod
    def validate_http_source_allowed_hosts(cls, value: str) -> str:
        for host in (item.strip().lower().rstrip(".") for item in value.split(",") if item.strip()):
            if "://" in host or "/" in host or "@" in host or not all(character.isalnum() or character in ".:-_" for character in host):
                raise ValueError("HTTP_SOURCE_ALLOWED_HOSTS must contain hostnames or IP literals only")
        return value

    @model_validator(mode="after")
    def validate_production_security(self) -> Self:
        if not self.celery_broker_url.get_secret_value().strip():
            self.celery_broker_url = self.redis_url
        _neo4j_transport(self.neo4j_uri, self.neo4j_ca_cert_path)
        if not self.min_chunk_tokens <= self.target_chunk_tokens <= self.max_chunk_tokens:
            raise ValueError("Chunk token limits must satisfy MIN_CHUNK_TOKENS <= TARGET_CHUNK_TOKENS <= MAX_CHUNK_TOKENS")
        if self.chunk_overlap_tokens >= self.max_chunk_tokens:
            raise ValueError("CHUNK_OVERLAP_TOKENS must be smaller than MAX_CHUNK_TOKENS")
        if self.db_pooler_mode == "transaction" and not self.database_direct_url.get_secret_value().strip():
            raise ValueError("NOMOSMART_DB_POOLER_MODE=transaction requires NOMOSMART_DATABASE_DIRECT_URL")
        if self.app_env != "production":
            return self

        errors: list[str] = []
        encryption_key = self.app_encryption_key.get_secret_value()
        if encryption_key == "0" * 64:
            errors.append("APP_ENCRYPTION_KEY must not use the all-zero development key")
        if not self.opensearch_staging_live_write:
            errors.append("OPENSEARCH_STAGING_LIVE_WRITE must be enabled")
        if not self.redis_url.get_secret_value().strip():
            errors.append("REDIS_URL is required for public API rate limiting")
        if self.redis_ha_mode == "sentinel":
            if not self.redis_sentinel_nodes.strip():
                errors.append("REDIS_SENTINEL_NODES is required in Sentinel mode")
            if not self.redis_sentinel_master_name.strip():
                errors.append("REDIS_SENTINEL_MASTER_NAME is required in Sentinel mode")
            if not self.redis_sentinel_password.get_secret_value().strip():
                errors.append("REDIS_SENTINEL_PASSWORD is required in Sentinel mode")
            if not self.redis_tls_ca_cert_path.strip():
                errors.append("REDIS_TLS_CA_CERT_PATH is required in Sentinel mode")
        if self.public_api_content_retention_days > self.public_api_record_retention_days:
            errors.append("PUBLIC_API_CONTENT_RETENTION_DAYS must not exceed PUBLIC_API_RECORD_RETENTION_DAYS")
        if not self.deployment_bootstrap_release.strip():
            errors.append("DEPLOYMENT_BOOTSTRAP_RELEASE must identify the current deployment")
        if not self.break_glass_alerting_configured:
            errors.append("BREAK_GLASS_ALERTING_EVIDENCE must identify a real production alert route")

        self._require_production_https("FRONTEND_APP_ORIGIN", self.frontend_app_origin, errors)
        self._require_production_https("BREAK_GLASS_RUNBOOK_URI", self.break_glass_runbook_uri, errors)
        self._require_production_https("S3_ENDPOINT_URL", self.s3_endpoint_url, errors)
        self._require_production_https("OPENSEARCH_URL", self.opensearch_url, errors)
        for origin in self.cors_origins:
            self._require_production_https("CORS_ALLOWED_ORIGINS", origin, errors)

        # CHG-522 S3TLS522-001: TLS follows the S3_ENDPOINT_URL scheme (https required above); S3_USE_SSL is retired.
        if not self.s3_verify_tls:
            errors.append("S3_VERIFY_TLS must be enabled")
        if not self.opensearch_verify_tls:
            errors.append("OPENSEARCH_VERIFY_TLS must be enabled")
        if not Path(self.kubernetes_secret_mount_root).is_absolute():
            errors.append("KUBERNETES_SECRET_MOUNT_ROOT must be an absolute path")
        if not Path(self.compose_secret_mount_root).is_absolute():
            errors.append("COMPOSE_SECRET_MOUNT_ROOT must be an absolute path")

        required_secrets = {
            "DATABASE_URL": self.database_url,
            "S3_ACCESS_KEY_ID": self.s3_access_key_id,
            "S3_SECRET_ACCESS_KEY": self.s3_secret_access_key,
            "OPENSEARCH_PASSWORD": self.opensearch_password,
            "NEO4J_PASSWORD": self.neo4j_password,
        }
        for name, secret in required_secrets.items():
            raw = secret.get_secret_value().strip()
            if not raw or "CHANGE_ME" in raw.upper():
                errors.append(f"{name} must be provided by a production secret source")
        if "postgres:postgres@" in self.database_url.get_secret_value().lower():
            errors.append("DATABASE_URL must not use the development postgres credential")

        if errors:
            raise ValueError("Unsafe production configuration: " + "; ".join(errors))
        return self

    @staticmethod
    def _require_production_https(name: str, value: str, errors: list[str]) -> None:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not host or host in {"localhost", "127.0.0.1", "::1"}:
            errors.append(f"{name} must use a non-local HTTPS URL")

    @property
    def break_glass_alerting_configured(self) -> bool:
        """CHG-522 BGALERT522-001, D522-04: the alert route evidence is set and is not a template placeholder."""
        evidence = self.break_glass_alerting_evidence.strip()
        return bool(evidence) and "CHANGE_ME" not in evidence.upper()

    @property
    def cors_origins(self) -> list[str]:
        return [item.strip() for item in self.cors_allowed_origins.split(",") if item.strip()]

    @property
    def http_source_allowed_networks(self) -> tuple[IPv4Network | IPv6Network, ...]:
        return self._parse_networks(self.http_source_allowed_cidrs)

    @property
    def http_source_allowed_hostnames(self) -> frozenset[str]:
        return frozenset(item.strip().lower().rstrip(".") for item in self.http_source_allowed_hosts.split(",") if item.strip())

    @staticmethod
    def _parse_networks(value: str) -> tuple[IPv4Network | IPv6Network, ...]:
        return tuple(ip_network(item.strip(), strict=False) for item in value.split(",") if item.strip())

    @property
    def encryption_key_bytes(self) -> bytes:
        return bytes.fromhex(self.app_encryption_key.get_secret_value())

    @property
    def auth_encryption_key_bytes(self) -> bytes:
        return bytes.fromhex(self.auth_encryption_key.get_secret_value()) if self.auth_encryption_key.get_secret_value() else self.encryption_key_bytes


    @property
    def opensearch_ssl_context(self) -> ssl.SSLContext | None:
        if not self.opensearch_verify_tls:
            return ssl._create_unverified_context()  # noqa: SLF001 - explicit Development-only setting
        if self.opensearch_ca_cert_path.strip():
            return ssl.create_default_context(cafile=self.opensearch_ca_cert_path)
        return None

    @property
    def opensearch_httpx_verify(self) -> bool | ssl.SSLContext:
        return self.opensearch_ssl_context or self.opensearch_verify_tls

    @property
    def s3_httpx_verify(self) -> bool | ssl.SSLContext:
        if self.s3_verify_tls and self.s3_ca_cert_path.strip():
            return ssl.create_default_context(cafile=self.s3_ca_cert_path)
        return self.s3_verify_tls


def _neo4j_transport(uri: str, ca_path: str) -> tuple[str, bool]:
    """Validate explicit transport without ever reflecting credentials in errors."""
    try:
        parsed = urlparse(uri)
        valid = (parsed.scheme in {"bolt", "neo4j", "bolt+s", "neo4j+s"}
                 and parsed.hostname and parsed.username is None and parsed.password is None
                 and parsed.path in {"", "/"} and not parsed.fragment
                 and (parsed.port is None or 0 < parsed.port < 65536))
    except ValueError:
        valid = False
    if not valid or uri != uri.strip():
        raise ValueError("NEO4J_URI must use bolt/neo4j with optional +s and no embedded credentials")
    secure = parsed.scheme.endswith("+s")
    if ca_path.strip() and not secure:
        raise ValueError("NEO4J_CA_CERT_PATH requires a strict TLS (+s) NEO4J_URI")
    return parsed._replace(scheme=parsed.scheme.removesuffix("+s")).geturl(), secure


def neo4j_driver_options(settings: Settings) -> dict[str, object]:
    """Options for the validated base URI used by create_neo4j_driver.

    Do not combine these with the operator's +s URI: the driver rejects that
    combination. Consumers must use the shared factory, not reconstruct it.
    """
    _, secure = _neo4j_transport(settings.neo4j_uri, settings.neo4j_ca_cert_path)
    options: dict[str, object] = {"encrypted": secure}
    ca_path = settings.neo4j_ca_cert_path.strip()
    if not ca_path:
        return options  # encrypted=True defaults to strict system-CA/hostname trust.
    try:
        details = Path(ca_path).lstat()
    except OSError as exc:
        raise ValueError("NEO4J_CA_CERT_PATH is unavailable") from exc
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
        raise ValueError("NEO4J_CA_CERT_PATH must be a regular file")
    try:
        from neo4j import TrustCustomCAs
    except ImportError as exc:  # pragma: no cover - dependency contract
        raise ValueError("Neo4j driver is required for custom CA trust") from exc
    options["trusted_certificates"] = TrustCustomCAs(ca_path)
    return options


# GRAPHDOWN640-003: the operating system decides how long a name lookup takes (5 seconds after one lost packet, more
# than a minute when no name server answers), and the driver has no limit for it.
NEO4J_LOOKUP_SECONDS = 2


def _report_unreachable_neo4j_in_time() -> None:
    """Make the driver (5.28) report an unreachable Neo4j as unavailable, and within its limits. It has no option for these.

    A connection attempt with no time left (GRAPHDOWN640-001): when a slow name lookup or the check of a dead idle
    connection has used up the acquisition time, the driver passes a limit of 0 and then treats 0 as "no limit", so the
    attempt lasts until the operating system gives up, more than two minutes later.
    A name that cannot be looked up (GRAPHDOWN640-002): the driver raises ValueError. The name of a stopped Compose
    container disappears, so callers took a stopped Neo4j for an unexpected error, and nothing was tried again.
    A name lookup that takes too long (GRAPHDOWN640-003): it counts as unavailable after NEO4J_LOOKUP_SECONDS.
    """
    from neo4j._async_compat.network import NetworkUtil
    from neo4j._async_compat.network._bolt_socket import BoltSocketBase
    from neo4j.exceptions import ServiceUnavailable

    connect, look_up = BoltSocketBase._connect_secure.__func__, NetworkUtil._dns_resolver
    if getattr(connect, "reports_in_time", False):
        return

    def _connect_secure(cls, resolved_address, timeout, *args, **kwargs):
        if timeout == 0:
            raise ServiceUnavailable(f"No time left to connect to {resolved_address!r}")
        return connect(cls, resolved_address, timeout, *args, **kwargs)

    def _dns_resolver(address, family=0):
        try:
            return within(NEO4J_LOOKUP_SECONDS, ("neo4j name", address.host, address.port, family),
                          lambda: list(look_up(address, family=family)))
        except TimeoutError as error:
            raise ServiceUnavailable(f"The name of {address!r} was not found in time") from error
        except ValueError as error:
            raise ServiceUnavailable(str(error)) from error

    _connect_secure.reports_in_time = True
    NetworkUtil._dns_resolver = staticmethod(_dns_resolver)
    BoltSocketBase._connect_secure = classmethod(_connect_secure)


def create_neo4j_driver(settings: Settings, *, auth=None, **options):
    """One transport policy for health, bootstrap, publication and graph reads."""
    from neo4j import GraphDatabase

    _report_unreachable_neo4j_in_time()

    if set(options) & {"encrypted", "trusted_certificates", "ssl_context", "trust"}:
        raise ValueError("Neo4j transport overrides are not allowed")
    uri, _ = _neo4j_transport(settings.neo4j_uri, settings.neo4j_ca_cert_path)
    if auth is None:
        auth = (settings.neo4j_username.get_secret_value(), settings.neo4j_password.get_secret_value())
    return GraphDatabase.driver(uri, auth=auth, **neo4j_driver_options(settings), **options)


_SHARED_NEO4J_DRIVERS: dict[tuple, Any] = {}
_SHARED_NEO4J_LOCK = threading.Lock()


# GRAPHDOWN635-002: an API request gives up on an unavailable Neo4j within 15 seconds: at most one attempt (4), the
# retry window (4), a pause that began inside it (up to 1.2; the pauses do not grow) and one last attempt (4). An idle
# connection is checked before use, because a server that stopped answering would otherwise hold the request until the
# operating system gives up. A query that is running is not cut off.
API_NEO4J_LIMITS = {"max_transaction_retry_time": 4, "retry_delay_multiplier": 1.0, "connection_timeout": 2,
                    "connection_acquisition_timeout": 4, "liveness_check_timeout": 0}
_BRIEF_NEO4J_WAITS: ContextVar[bool] = ContextVar("brief_neo4j_waits", default=False)


@contextmanager
def brief_neo4j_waits():
    """GRAPHLOCK640-001: background work uses the short limits of API requests while it holds rows that requests wait for."""
    token = _BRIEF_NEO4J_WAITS.set(True)
    try:
        yield
    finally:
        _BRIEF_NEO4J_WAITS.reset(token)


def shared_neo4j_driver(settings: Settings):
    """Process-wide application driver; a driver owns a connection pool.

    Keyed by process id so forked workers never reuse a parent's sockets, and by
    the credential digest so a settings change gets a new driver. API requests use
    a driver with short limits; background jobs keep the driver's own retry time unless they hold locks
    (`brief_neo4j_waits`).
    """
    from app.core.middleware import REQUEST_METHOD

    brief = REQUEST_METHOD.get() is not None or _BRIEF_NEO4J_WAITS.get()
    credential = hashlib.sha256(settings.neo4j_password.get_secret_value().encode("utf-8")).hexdigest()
    key = (os.getpid(), settings.neo4j_uri, settings.neo4j_username.get_secret_value(), credential, settings.neo4j_ca_cert_path, brief)
    with _SHARED_NEO4J_LOCK:
        driver = _SHARED_NEO4J_DRIVERS.get(key)
        if driver is None:
            driver = create_neo4j_driver(settings, **(API_NEO4J_LIMITS if brief else {}))
            _SHARED_NEO4J_DRIVERS[key] = driver
        return driver


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
