"""Centralized environment-based configuration using pydantic-settings."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

AppEnvironment = Literal["development", "testing", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

_PLACEHOLDER_MARKERS = ("change_me", "placeholder", "your_password", "example.com")


def _parse_str_list(raw: object) -> list[str]:
    """Parse comma-separated strings or JSON arrays into a stripped list of strings."""
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith("["):
            parsed = json.loads(text)
            if not isinstance(parsed, list):
                raise ValueError("Expected a JSON array of strings.")
            return [str(item).strip() for item in parsed if str(item).strip()]
        return [item.strip() for item in text.split(",") if item.strip()]
    raise ValueError("List setting must be a JSON array or comma-separated string.")


class Settings(BaseSettings):
    """Application settings validated from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        validate_default=True,
    )

    # Application metadata & mode
    app_name: str = Field(default="SevaFlow API", min_length=1, max_length=100)
    app_version: str = Field(default="0.1.0", min_length=1, max_length=32)
    app_env: AppEnvironment = Field(default="development")
    app_debug: bool = Field(default=False)
    api_v1_prefix: str = Field(default="/api/v1")
    openapi_enabled: bool | None = Field(default=None)

    # Database (mandatory — no embedded default credentials)
    database_url: str = Field(..., min_length=1)
    database_pool_size: int = Field(default=10, ge=1, le=100)
    database_max_overflow: int = Field(default=20, ge=0, le=200)
    database_pool_timeout: int = Field(default=30, ge=1, le=120)
    database_pool_recycle: int = Field(default=1800, ge=60, le=86400)
    database_connect_timeout: int = Field(default=10, ge=1, le=60)
    database_echo: bool = Field(default=False)

    # Logging
    log_level: LogLevel = Field(default="INFO")

    # HTTP security
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["localhost", "127.0.0.1", "testserver"]
    )
    trust_proxy_headers: bool = Field(default=False)
    pdf_tamil_font_path: str = Field(default="")
    max_request_body_bytes: int = Field(default=2 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    cookie_secure: bool | None = Field(default=None)
    session_days: int = Field(default=7, ge=1, le=90)

    # Optional legacy frontend directory & app security settings (read from env / .env only)
    frontend_dir: str = Field(default="")
    secret_key: str = Field(default="")
    admin_username: str = Field(default="admin", min_length=3, max_length=32)
    admin_password: str = Field(default="")
    admin_name: str = Field(default="Admin", min_length=1, max_length=100)

    # Phase 2 SaaS Authentication, JWT, MFA, Policy & Rate Limiting
    jwt_secret_key: str = Field(default="")
    jwt_algorithm: Literal["HS256"] = Field(default="HS256")
    jwt_issuer: str = Field(default="sevaflow-api", min_length=1, max_length=120)
    jwt_audience: str = Field(default="sevaflow-client", min_length=1, max_length=120)
    access_token_expire_minutes: int = Field(default=15, ge=1, le=60)
    refresh_token_expire_days: int = Field(default=14, ge=1, le=90)
    mfa_challenge_expire_minutes: int = Field(default=5, ge=1, le=15)
    mfa_encryption_key: str = Field(default="")
    mfa_issuer_name: str = Field(default="SevaFlow", min_length=1, max_length=64)

    password_min_length: int = Field(default=12, ge=8, le=128)
    login_max_failed_attempts: int = Field(default=5, ge=1, le=20)
    login_lockout_minutes: int = Field(default=15, ge=1, le=1440)
    email_verification_expire_hours: int = Field(default=24, ge=1, le=168)
    password_reset_expire_minutes: int = Field(default=30, ge=5, le=240)
    rate_limit_auth_requests: int = Field(default=20, ge=1, le=1000)
    rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600)

    access_cookie_name: str = Field(default="sf_access")
    refresh_cookie_name: str = Field(default="sf_refresh")
    csrf_cookie_name: str = Field(default="sf_csrf")
    cookie_samesite: Literal["lax", "strict"] = Field(default="lax")

    # Transactional email delivery (never simulated)
    email_provider: Literal["disabled", "smtp"] = Field(default="disabled")
    smtp_host: str = Field(default="")
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = Field(default="")
    smtp_password: str = Field(default="")
    smtp_use_tls: bool = Field(default=True)
    smtp_from_email: str = Field(default="")
    smtp_from_name: str = Field(default="SevaFlow")
    app_public_url: str = Field(default="http://127.0.0.1:8000")

    # Phase 3 & Phase 5 Multi-Tenancy, Super Admin MFA, Cloud Storage (R2) & Malware Scanner
    centre_invitation_expire_hours: int = Field(default=72, ge=1, le=336)
    require_mfa_for_super_admin: bool = Field(default=True)
    storage_backend: Literal["disabled", "r2", "local_test"] = Field(default="disabled")
    r2_account_id: str = Field(default="")
    r2_bucket_name: str = Field(default="")
    r2_endpoint_url: str = Field(default="")
    r2_region: str = Field(default="auto")
    r2_access_key_id: str = Field(default="")
    r2_secret_access_key: str = Field(default="")
    r2_signed_url_ttl_seconds: int = Field(default=300, ge=30, le=900)
    r2_signing_secret: str = Field(default="")
    r2_local_test_dir: str = Field(default="")
    document_max_file_bytes: int = Field(default=10 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    centre_default_storage_quota_bytes: int = Field(default=500 * 1024 * 1024, ge=1024)
    document_default_retention_days: int = Field(default=2555, ge=1, le=36500)
    malware_scanner_enabled: bool = Field(default=False)
    clamav_host: str = Field(default="")
    clamav_port: int = Field(default=3310, ge=1, le=65535)
    clamav_timeout_seconds: int = Field(default=15, ge=1, le=120)

    # Phase 6 Payment Gateway Configuration (manual cash/UPI works without gateway creds)
    payment_gateway_provider: Literal["none", "razorpay", "cashfree"] = Field(default="none")
    razorpay_key_id: str = Field(default="")
    razorpay_key_secret: str = Field(default="")
    razorpay_webhook_secret: str = Field(default="")
    cashfree_app_id: str = Field(default="")
    cashfree_secret_key: str = Field(default="")
    cashfree_webhook_secret: str = Field(default="")
    employee_can_record_payments: bool = Field(default=False)

    # Phase 7 Notifications: In-app, Email, India DLT SMS & Official WhatsApp Business Platform
    notification_default_language: Literal["en", "ta"] = Field(default="en")
    notification_max_retries: int = Field(default=4, ge=1, le=10)
    notification_retry_base_seconds: int = Field(default=60, ge=1, le=3600)
    centre_default_monthly_notification_quota: int = Field(default=1000, ge=1, le=10_000_000)
    notification_rate_limit_per_minute: int = Field(default=30, ge=1, le=10_000)
    notification_retention_days: int = Field(default=365, ge=7, le=3650)
    notification_webhook_max_age_seconds: int = Field(default=300, ge=30, le=3600)

    email_webhook_secret: str = Field(default="")
    email_unit_cost_inr: str = Field(default="0.00")

    sms_provider: Literal["disabled", "msg91", "http_generic"] = Field(default="disabled")
    sms_api_key: str = Field(default="")
    sms_sender_id: str = Field(default="")
    sms_dlt_entity_id: str = Field(default="")
    sms_default_route: Literal["transactional"] = Field(default="transactional")
    sms_api_base_url: str = Field(default="")
    sms_webhook_secret: str = Field(default="")
    sms_unit_cost_inr: str = Field(default="0.00")

    whatsapp_provider: Literal["disabled", "meta_cloud"] = Field(default="disabled")
    whatsapp_phone_number_id: str = Field(default="")
    whatsapp_business_account_id: str = Field(default="")
    whatsapp_access_token: str = Field(default="")
    whatsapp_api_version: str = Field(default="v21.0")
    whatsapp_app_secret: str = Field(default="")
    whatsapp_webhook_verify_token: str = Field(default="")
    whatsapp_unit_cost_inr: str = Field(default="0.00")

    # Phase 8 Workforce, Attendance & Payroll Defaults
    default_work_timezone: str = Field(default="Asia/Kolkata")
    default_shift_start: str = Field(default="09:30")
    default_shift_end: str = Field(default="18:30")
    default_shift_break_minutes: int = Field(default=60, ge=0, le=240)
    default_grace_minutes: int = Field(default=15, ge=0, le=120)
    payroll_days_per_month: int = Field(default=30, ge=20, le=31)

    # Phase 10 SaaS Subscription Billing (strictly separate from Phase 6 centre customer payments)
    subscription_gateway_provider: Literal["none", "razorpay", "cashfree"] = Field(default="none")
    subscription_razorpay_webhook_secret: str = Field(default="")
    subscription_cashfree_webhook_secret: str = Field(default="")
    subscription_default_trial_days: int = Field(default=14, ge=0, le=90)
    subscription_default_tax_rate_pct: str = Field(default="0.00")
    subscription_gst_verified_billing: bool = Field(default=False)

    @field_validator("api_v1_prefix")
    @classmethod
    def _validate_prefix(cls, value: str) -> str:
        prefix = value.strip().rstrip("/")
        if not prefix.startswith("/"):
            raise ValueError("API_V1_PREFIX must start with '/'.")
        return prefix

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("app_env", mode="before")
    @classmethod
    def _normalize_env(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("cors_allowed_origins", "allowed_hosts", mode="before")
    @classmethod
    def _parse_lists(cls, value: object) -> list[str]:
        return _parse_str_list(value)

    @model_validator(mode="after")
    def _validate_environment_safety(self) -> Settings:
        # Resolve OpenAPI & Cookie Secure defaults per environment when not explicitly specified.
        if self.openapi_enabled is None:
            self.openapi_enabled = self.app_env in {"development", "testing"}
        if self.cookie_secure is None:
            self.cookie_secure = self.app_env in {"staging", "production"}

        parsed_db = urlparse(self.database_url)
        scheme = parsed_db.scheme.lower()
        is_postgres = scheme in {"postgresql", "postgresql+psycopg"}
        is_sqlite = scheme == "sqlite"

        if not (is_postgres or is_sqlite):
            raise ValueError(
                "DATABASE_URL must use 'postgresql+psycopg://', 'postgresql://', or 'sqlite:///'."
            )

        if self.app_env in {"staging", "production"}:
            if not is_postgres:
                raise ValueError(
                    f"SQLite is not permitted when APP_ENV={self.app_env}; configure PostgreSQL."
                )
            lowered_url = self.database_url.lower()
            if any(marker in lowered_url for marker in _PLACEHOLDER_MARKERS):
                raise ValueError(
                    f"DATABASE_URL contains placeholder values in APP_ENV={self.app_env}."
                )
            if not parsed_db.username or not parsed_db.password or not parsed_db.hostname:
                raise ValueError(
                    f"DATABASE_URL must include credentials and host in APP_ENV={self.app_env}."
                )

        if self.app_env == "production":
            if self.app_debug:
                raise ValueError("APP_DEBUG must be false in production.")
            if self.database_echo:
                raise ValueError("DATABASE_ECHO must be false in production.")
            if not self.cors_allowed_origins:
                raise ValueError(
                    "CORS_ALLOWED_ORIGINS must specify explicit HTTPS origins in production."
                )
            for origin in self.cors_allowed_origins:
                if origin == "*":
                    raise ValueError("Wildcard '*' is forbidden in CORS_ALLOWED_ORIGINS.")
                if not origin.startswith("https://"):
                    raise ValueError(
                        "All CORS_ALLOWED_ORIGINS entries must use https:// in production."
                    )
            if not self.allowed_hosts or "*" in self.allowed_hosts:
                raise ValueError("ALLOWED_HOSTS must list explicit hosts (no '*') in production.")
            if len(self.jwt_secret_key.strip()) < 32:
                raise ValueError("JWT_SECRET_KEY must be at least 32 characters in production.")
            if any(marker in self.jwt_secret_key.lower() for marker in _PLACEHOLDER_MARKERS):
                raise ValueError("JWT_SECRET_KEY contains placeholder values in production.")
            if len(self.mfa_encryption_key.strip()) < 32:
                raise ValueError("MFA_ENCRYPTION_KEY must be at least 32 characters in production.")
            if any(marker in self.mfa_encryption_key.lower() for marker in _PLACEHOLDER_MARKERS):
                raise ValueError("MFA_ENCRYPTION_KEY contains placeholder values in production.")
            if self.jwt_secret_key.strip() == self.mfa_encryption_key.strip():
                raise ValueError("MFA_ENCRYPTION_KEY must differ from JWT_SECRET_KEY.")
            if self.email_provider == "smtp" and (not self.smtp_host or not self.smtp_from_email):
                raise ValueError(
                    "SMTP_HOST and SMTP_FROM_EMAIL are required when EMAIL_PROVIDER=smtp."
                )
            if not self.require_mfa_for_super_admin:
                raise ValueError("REQUIRE_MFA_FOR_SUPER_ADMIN must be true in production.")
            if self.storage_backend == "local_test":
                raise ValueError("STORAGE_BACKEND=local_test is forbidden in production.")
            if self.storage_backend == "r2" and not (
                self.r2_bucket_name
                and (self.r2_endpoint_url or self.r2_account_id)
                and self.r2_access_key_id
                and self.r2_secret_access_key
            ):
                raise ValueError(
                    "R2 bucket, endpoint/account ID, access key, and secret key are required "
                    "when STORAGE_BACKEND=r2 in production."
                )
            if self.sms_provider != "disabled" and (
                not self.sms_api_key.strip() or not self.sms_sender_id.strip()
            ):
                raise ValueError(
                    "SMS_API_KEY and SMS_SENDER_ID are required when SMS_PROVIDER is enabled "
                    "in production."
                )
            if self.whatsapp_provider == "meta_cloud" and not (
                self.whatsapp_phone_number_id.strip()
                and self.whatsapp_access_token.strip()
                and self.whatsapp_app_secret.strip()
            ):
                raise ValueError(
                    "WHATSAPP_PHONE_NUMBER_ID, WHATSAPP_ACCESS_TOKEN, and WHATSAPP_APP_SECRET "
                    "are required when WHATSAPP_PROVIDER=meta_cloud in production."
                )
        elif self.app_env == "staging":
            if "*" in self.cors_allowed_origins:
                raise ValueError("Wildcard '*' is forbidden in CORS_ALLOWED_ORIGINS in staging.")
            if "*" in self.allowed_hosts:
                raise ValueError("Wildcard '*' is forbidden in ALLOWED_HOSTS in staging.")

        return self

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.lower().startswith("sqlite")

    @property
    def sqlalchemy_database_url(self) -> str:
        """Normalize bare postgresql:// URLs to use Psycopg 3 explicitly."""
        if self.database_url.startswith("postgresql://"):
            return self.database_url.replace("postgresql://", "postgresql+psycopg://", 1)
        return self.database_url


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached validated settings instance."""
    return Settings()  # type: ignore[call-arg]
