"""Pydantic v2 schemas for Phase 2 authentication, MFA, sessions, and RBAC."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RoleCode = Literal["SUPER_ADMIN", "CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE", "ACCOUNTANT"]


class RegisterRequest(BaseModel):
    # extra="forbid" ensures callers cannot inject privileged fields like role="SUPER_ADMIN".
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(..., min_length=2, max_length=160)
    email: str = Field(..., min_length=5, max_length=254)
    phone: str = Field(..., min_length=10, max_length=20)
    password: str = Field(..., min_length=1, max_length=128)
    password_confirmation: str = Field(..., min_length=1, max_length=128)


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=128)
    totp_code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=24)


class MFALoginVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mfa_challenge_token: str = Field(..., min_length=10, max_length=2048)
    totp_code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=24)


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refresh_token: str | None = Field(default=None, min_length=10, max_length=512)


class ForgotPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=254)


class ResetPasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=16, max_length=512)
    new_password: str = Field(..., min_length=1, max_length=128)
    new_password_confirmation: str = Field(..., min_length=1, max_length=128)


class VerifyEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=16, max_length=512)


class ResendVerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=3, max_length=254)


class ChangePasswordRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=1, max_length=128)
    new_password_confirmation: str = Field(..., min_length=1, max_length=128)


class MFAVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    totp_code: str = Field(..., min_length=6, max_length=8)


class MFADisableRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(..., min_length=1, max_length=128)
    totp_code: str | None = Field(default=None, max_length=12)
    recovery_code: str | None = Field(default=None, max_length=24)


class AdminSuspendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(..., min_length=3, max_length=300)


class AdminRoleAssignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role_code: RoleCode


class UserProfileData(BaseModel):
    id: str
    full_name: str
    email: str
    phone: str
    status: str
    email_verified: bool
    mfa_enabled: bool
    roles: list[str]
    permissions: list[str]
    last_login_at: datetime | None = None
    created_at: datetime


class AuthMessageData(BaseModel):
    message: str


class LoginResultData(BaseModel):
    mfa_required: bool = False
    mfa_challenge_token: str | None = None
    token_type: str | None = None
    access_token: str | None = None
    expires_in: int | None = None
    user: UserProfileData | None = None


class TokenRefreshData(BaseModel):
    token_type: str = "Bearer"  # noqa: S105
    access_token: str
    expires_in: int


class MFAEnrollData(BaseModel):
    issuer: str
    account: str
    qr_data_url: str
    message: str


class MFAActivatedData(BaseModel):
    mfa_enabled: bool = True
    recovery_codes: list[str]
    message: str


class SessionItemData(BaseModel):
    id: str
    created_at: datetime
    last_activity_at: datetime
    expires_at: datetime
    user_agent: str | None = None
    ip_masked: str | None = None
    is_current: bool


class AdminRoleAssignData(BaseModel):
    user_id: str
    roles: list[str]


class AuditLogItemData(BaseModel):
    id: str
    user_id: str | None
    actor_user_id: str | None
    event_type: str
    ip_masked: str | None
    request_id: str | None
    created_at: datetime
