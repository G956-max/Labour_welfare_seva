"""Versioned Phase 2 authentication, MFA, session, and RBAC API endpoints (/api/v1/auth)."""

from __future__ import annotations

from datetime import UTC

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.deps import AuthContext, client_ip, get_auth_context, require_csrf, require_roles
from app.core.auth_security import constant_time_equal, generate_opaque_token, mask_ip
from app.core.config import Settings
from app.core.database import get_db
from app.core.exceptions import AppError
from app.core.logging import request_id_ctx
from app.models.auth import UserAuditLog
from app.schemas.auth import (
    AdminRoleAssignData,
    AdminRoleAssignRequest,
    AdminSuspendRequest,
    AuditLogItemData,
    AuthMessageData,
    ChangePasswordRequest,
    ForgotPasswordRequest,
    LoginRequest,
    LoginResultData,
    MFAActivatedData,
    MFADisableRequest,
    MFAEnrollData,
    MFALoginVerifyRequest,
    MFAVerifyRequest,
    RefreshRequest,
    RegisterRequest,
    ResendVerificationRequest,
    ResetPasswordRequest,
    SessionItemData,
    TokenRefreshData,
    UserProfileData,
    VerifyEmailRequest,
)
from app.schemas.common import ApiResponse, ResponseMeta
from app.services import auth_service as svc

router = APIRouter(prefix="/auth", tags=["authentication"])


def _meta(request: Request) -> ResponseMeta:
    rid = getattr(request.state, "request_id", None) or request_id_ctx.get()
    return ResponseMeta(request_id=rid)


def _req_id(request: Request) -> str:
    return getattr(request.state, "request_id", None) or request_id_ctx.get()


def _set_auth_cookies(
    response: Response,
    request: Request,
    settings: Settings,
    *,
    access_token: str,
    refresh_token: str,
) -> str:
    secure = bool(
        settings.cookie_secure
        or request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto") == "https"
    )
    csrf_token = generate_opaque_token(24)
    response.set_cookie(
        key=settings.access_cookie_name,
        value=access_token,
        max_age=settings.access_token_expire_minutes * 60,
        path="/",
        httponly=True,
        samesite=settings.cookie_samesite,
        secure=secure,
    )
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=refresh_token,
        max_age=settings.refresh_token_expire_days * 86400,
        path=f"{settings.api_v1_prefix}/auth",
        httponly=True,
        samesite="strict",
        secure=secure,
    )
    # Readable double-submit CSRF cookie paired with X-CSRF-Token header on cookie mutations.
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        max_age=settings.refresh_token_expire_days * 86400,
        path="/",
        httponly=False,
        samesite="strict",
        secure=secure,
    )
    return csrf_token


def _clear_auth_cookies(response: Response, settings: Settings) -> None:
    response.delete_cookie(key=settings.access_cookie_name, path="/")
    response.delete_cookie(key=settings.refresh_cookie_name, path=f"{settings.api_v1_prefix}/auth")
    response.delete_cookie(key=settings.csrf_cookie_name, path="/")


def _rate_limit(db: Session, request: Request, scope: str, settings: Settings) -> None:
    ip = mask_ip(client_ip(request)) or "unknown"
    svc.enforce_rate_limit(
        db,
        bucket_key=f"auth:{scope}:{ip}",
        limit=settings.rate_limit_auth_requests,
        window_seconds=settings.rate_limit_window_seconds,
    )


@router.post(
    "/register",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ApiResponse[AuthMessageData],
)
def register(
    payload: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    settings: Settings = request.app.state.settings
    _rate_limit(db, request, "register", settings)
    msg, _sent = svc.register_user(
        db,
        settings=settings,
        full_name=payload.full_name,
        email=payload.email,
        phone=payload.phone,
        password=payload.password,
        password_confirmation=payload.password_confirmation,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=AuthMessageData(message=msg), meta=_meta(request))


@router.post("/login", response_model=ApiResponse[LoginResultData])
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> ApiResponse[LoginResultData]:
    settings: Settings = request.app.state.settings
    _rate_limit(db, request, "login", settings)
    res = svc.authenticate_login(
        db,
        settings=settings,
        email=payload.email,
        password=payload.password,
        totp_code=payload.totp_code,
        recovery_code=payload.recovery_code,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    if res["mfa_required"]:
        return ApiResponse(
            success=True,
            data=LoginResultData(
                mfa_required=True,
                mfa_challenge_token=res["mfa_challenge_token"],
            ),
            meta=_meta(request),
        )
    _set_auth_cookies(
        response,
        request,
        settings,
        access_token=res["access_token"],
        refresh_token=res["refresh_token"],
    )
    return ApiResponse(
        success=True,
        data=LoginResultData(
            mfa_required=False,
            token_type="Bearer",  # noqa: S106
            access_token=res["access_token"],
            expires_in=res["expires_in"],
            user=UserProfileData(**res["user"]),
        ),
        meta=_meta(request),
    )


@router.post("/mfa/verify-login", response_model=ApiResponse[LoginResultData])
def verify_mfa_login(
    payload: MFALoginVerifyRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> ApiResponse[LoginResultData]:
    settings: Settings = request.app.state.settings
    _rate_limit(db, request, "mfa-login", settings)
    res = svc.complete_mfa_login(
        db,
        settings=settings,
        challenge_token=payload.mfa_challenge_token,
        totp_code=payload.totp_code,
        recovery_code=payload.recovery_code,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    _set_auth_cookies(
        response,
        request,
        settings,
        access_token=res["access_token"],
        refresh_token=res["refresh_token"],
    )
    return ApiResponse(
        success=True,
        data=LoginResultData(
            mfa_required=False,
            token_type="Bearer",  # noqa: S106
            access_token=res["access_token"],
            expires_in=res["expires_in"],
            user=UserProfileData(**res["user"]),
        ),
        meta=_meta(request),
    )


@router.post("/refresh", response_model=ApiResponse[TokenRefreshData])
def refresh_tokens(
    request: Request,
    response: Response,
    payload: RefreshRequest | None = None,
    db: Session = Depends(get_db),
) -> ApiResponse[TokenRefreshData]:
    settings: Settings = request.app.state.settings
    _rate_limit(db, request, "refresh", settings)
    body_token = payload.refresh_token if payload else None
    cookie_token = request.cookies.get(settings.refresh_cookie_name)
    raw_token = body_token or cookie_token

    if not body_token and cookie_token:
        cookie_csrf = request.cookies.get(settings.csrf_cookie_name, "")
        header_csrf = request.headers.get("x-csrf-token", "")
        if not cookie_csrf or not header_csrf or not constant_time_equal(cookie_csrf, header_csrf):
            raise AppError("CSRF validation failed.", status_code=403, code="CSRF_FAILED")

    if not raw_token:
        raise AppError("Refresh token required.", status_code=401, code="UNAUTHORIZED")

    access_token, new_refresh, expires_in = svc.rotate_refresh_token(
        db,
        settings=settings,
        raw_refresh_token=raw_token,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    _set_auth_cookies(
        response,
        request,
        settings,
        access_token=access_token,
        refresh_token=new_refresh,
    )
    return ApiResponse(
        success=True,
        data=TokenRefreshData(access_token=access_token, expires_in=expires_in),
        meta=_meta(request),
    )


@router.post("/logout", response_model=ApiResponse[AuthMessageData])
def logout(
    request: Request,
    response: Response,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    settings: Settings = request.app.state.settings
    svc.revoke_session_and_tokens(db, session_id=ctx.session.id, reason="logout")
    svc.record_audit(
        db,
        event_type="LOGOUT",
        user_id=ctx.user.id,
        actor_user_id=ctx.user.id,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
        metadata={"session_id": ctx.session.id},
    )
    db.commit()
    _clear_auth_cookies(response, settings)
    return ApiResponse(
        success=True, data=AuthMessageData(message="Logged out successfully."), meta=_meta(request)
    )


@router.post("/logout-all", response_model=ApiResponse[AuthMessageData])
def logout_all(
    request: Request,
    response: Response,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    settings: Settings = request.app.state.settings
    count = svc.revoke_all_user_sessions(db, user_id=ctx.user.id, reason="logout_all")
    svc.record_audit(
        db,
        event_type="LOGOUT_ALL",
        user_id=ctx.user.id,
        actor_user_id=ctx.user.id,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
        metadata={"revoked_sessions": count},
    )
    db.commit()
    _clear_auth_cookies(response, settings)
    return ApiResponse(
        success=True,
        data=AuthMessageData(message="All active sessions have been revoked."),
        meta=_meta(request),
    )


@router.get("/me", response_model=ApiResponse[UserProfileData])
def get_me(
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiResponse[UserProfileData]:
    return ApiResponse(
        success=True,
        data=UserProfileData(**svc.serialize_user_profile(db, ctx.user)),
        meta=_meta(request),
    )


@router.post("/change-password", response_model=ApiResponse[AuthMessageData])
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    settings: Settings = request.app.state.settings
    svc.change_password(
        db,
        settings=settings,
        user=ctx.user,
        current_session_id=ctx.session.id,
        current_password=payload.current_password,
        new_password=payload.new_password,
        new_password_confirmation=payload.new_password_confirmation,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=AuthMessageData(message="Password changed successfully."),
        meta=_meta(request),
    )


@router.post(
    "/forgot-password",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ApiResponse[AuthMessageData],
)
def forgot_password(
    payload: ForgotPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    settings: Settings = request.app.state.settings
    _rate_limit(db, request, "forgot-password", settings)
    msg = svc.request_password_reset(
        db,
        settings=settings,
        email=payload.email,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=AuthMessageData(message=msg), meta=_meta(request))


@router.post("/reset-password", response_model=ApiResponse[AuthMessageData])
def reset_password(
    payload: ResetPasswordRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    settings: Settings = request.app.state.settings
    _rate_limit(db, request, "reset-password", settings)
    svc.reset_password_with_token(
        db,
        settings=settings,
        token=payload.token,
        new_password=payload.new_password,
        new_password_confirmation=payload.new_password_confirmation,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=AuthMessageData(message="Password reset successfully. Please log in again."),
        meta=_meta(request),
    )


@router.post("/verify-email", response_model=ApiResponse[AuthMessageData])
def verify_email(
    payload: VerifyEmailRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    settings: Settings = request.app.state.settings
    _rate_limit(db, request, "verify-email", settings)
    svc.verify_email_token(
        db,
        token=payload.token,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=AuthMessageData(message="Email verified successfully. Your account is now active."),
        meta=_meta(request),
    )


@router.post(
    "/resend-verification",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ApiResponse[AuthMessageData],
)
def resend_verification(
    payload: ResendVerificationRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    settings: Settings = request.app.state.settings
    _rate_limit(db, request, "resend-verification", settings)
    msg = svc.resend_verification(
        db,
        settings=settings,
        email=payload.email,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=AuthMessageData(message=msg), meta=_meta(request))


# ================= MFA =================
@router.post("/mfa/enroll", response_model=ApiResponse[MFAEnrollData])
def mfa_enroll(
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[MFAEnrollData]:
    settings: Settings = request.app.state.settings
    data = svc.enroll_mfa(
        db,
        settings=settings,
        user=ctx.user,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(success=True, data=MFAEnrollData(**data), meta=_meta(request))


@router.post("/mfa/verify", response_model=ApiResponse[MFAActivatedData])
def mfa_verify(
    payload: MFAVerifyRequest,
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[MFAActivatedData]:
    settings: Settings = request.app.state.settings
    codes = svc.activate_mfa(
        db,
        settings=settings,
        user=ctx.user,
        totp_code=payload.totp_code,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=MFAActivatedData(
            mfa_enabled=True,
            recovery_codes=codes,
            message="MFA enabled. Store these recovery codes safely; they are shown only once.",
        ),
        meta=_meta(request),
    )


@router.post("/mfa/disable", response_model=ApiResponse[AuthMessageData])
def mfa_disable(
    payload: MFADisableRequest,
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    settings: Settings = request.app.state.settings
    svc.disable_mfa(
        db,
        settings=settings,
        user=ctx.user,
        current_password=payload.current_password,
        totp_code=payload.totp_code,
        recovery_code=payload.recovery_code,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=AuthMessageData(message="MFA disabled successfully."),
        meta=_meta(request),
    )


# ================= Session Management =================
@router.get("/sessions", response_model=ApiResponse[list[SessionItemData]])
def list_sessions(
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> ApiResponse[list[SessionItemData]]:
    sessions = svc.list_active_sessions(db, user_id=ctx.user.id, current_session_id=ctx.session.id)
    return ApiResponse(
        success=True,
        data=[SessionItemData(**item) for item in sessions],
        meta=_meta(request),
    )


@router.delete("/sessions/{session_id}", response_model=ApiResponse[AuthMessageData])
def revoke_session(
    session_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_csrf),
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    svc.revoke_own_session(
        db,
        user_id=ctx.user.id,
        target_session_id=session_id,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True, data=AuthMessageData(message="Session revoked."), meta=_meta(request)
    )


# ================= RBAC Admin Security Endpoints =================
@router.post("/admin/users/{user_id}/suspend", response_model=ApiResponse[AuthMessageData])
def admin_suspend(
    user_id: str,
    payload: AdminSuspendRequest,
    request: Request,
    ctx: AuthContext = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    svc.suspend_user_account(
        db,
        actor=ctx.user,
        target_user_id=user_id,
        reason=payload.reason,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True, data=AuthMessageData(message="Account suspended."), meta=_meta(request)
    )


@router.post("/admin/users/{user_id}/activate", response_model=ApiResponse[AuthMessageData])
def admin_activate(
    user_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
) -> ApiResponse[AuthMessageData]:
    svc.activate_user_account(
        db,
        actor=ctx.user,
        target_user_id=user_id,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True, data=AuthMessageData(message="Account activated."), meta=_meta(request)
    )


@router.post("/admin/users/{user_id}/roles", response_model=ApiResponse[AdminRoleAssignData])
def admin_assign_role(
    user_id: str,
    payload: AdminRoleAssignRequest,
    request: Request,
    ctx: AuthContext = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
) -> ApiResponse[AdminRoleAssignData]:
    roles = svc.assign_role(
        db,
        actor=ctx.user,
        target_user_id=user_id,
        role_code=payload.role_code,
        ip_address=client_ip(request),
        user_agent=request.headers.get("user-agent"),
        request_id=_req_id(request),
    )
    return ApiResponse(
        success=True,
        data=AdminRoleAssignData(user_id=user_id, roles=roles),
        meta=_meta(request),
    )


@router.get("/admin/audit-logs", response_model=ApiResponse[list[AuditLogItemData]])
def admin_audit_logs(
    request: Request,
    limit: int = 50,
    _ctx: AuthContext = Depends(require_roles("SUPER_ADMIN")),
    db: Session = Depends(get_db),
) -> ApiResponse[list[AuditLogItemData]]:
    safe_limit = max(1, min(limit, 200))
    rows = (
        db.execute(select(UserAuditLog).order_by(UserAuditLog.created_at.desc()).limit(safe_limit))
        .scalars()
        .all()
    )
    items = [
        AuditLogItemData(
            id=row.id,
            user_id=row.user_id,
            actor_user_id=row.actor_user_id,
            event_type=row.event_type,
            ip_masked=row.ip_masked,
            request_id=row.request_id,
            created_at=row.created_at
            if row.created_at.tzinfo
            else row.created_at.replace(tzinfo=UTC),
        )
        for row in rows
    ]
    return ApiResponse(success=True, data=items, meta=_meta(request))
