"""Centralized Phase 4 application lifecycle workflow validation & role enforcement."""

from __future__ import annotations

from app.core.exceptions import AppError

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "DRAFT": frozenset({"SUBMITTED", "CANCELLED"}),
    "SUBMITTED": frozenset({"UNDER_REVIEW", "DOCUMENT_REQUIRED", "CANCELLED"}),
    "UNDER_REVIEW": frozenset(
        {"DOCUMENT_REQUIRED", "DOCUMENT_VERIFICATION", "APPROVED", "REJECTED", "CANCELLED"}
    ),
    "DOCUMENT_REQUIRED": frozenset({"DOCUMENT_VERIFICATION", "UNDER_REVIEW", "CANCELLED"}),
    "DOCUMENT_VERIFICATION": frozenset(
        {"DOCUMENT_REQUIRED", "UNDER_REVIEW", "APPROVED", "REJECTED"}
    ),
    "APPROVED": frozenset({"COMPLETED", "REJECTED"}),
    "REJECTED": frozenset(),
    "COMPLETED": frozenset(),
    "CANCELLED": frozenset(),
}

TRANSITION_ROLES: dict[str, frozenset[str]] = {
    "SUBMITTED": frozenset({"CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"}),
    "UNDER_REVIEW": frozenset({"CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"}),
    "DOCUMENT_REQUIRED": frozenset({"CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"}),
    "DOCUMENT_VERIFICATION": frozenset({"CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"}),
    "APPROVED": frozenset({"CENTRE_OWNER", "CENTRE_MANAGER"}),
    "REJECTED": frozenset({"CENTRE_OWNER", "CENTRE_MANAGER"}),
    "COMPLETED": frozenset({"CENTRE_OWNER", "CENTRE_MANAGER"}),
    "CANCELLED": frozenset({"CENTRE_OWNER", "CENTRE_MANAGER", "EMPLOYEE"}),
}

REASON_REQUIRED_STATUSES = frozenset({"DOCUMENT_REQUIRED", "REJECTED"})


def normalize_status(status: str) -> str:
    return (status or "").strip().upper()


def validate_transition(
    *,
    current_status: str,
    target_status: str,
    actor_role: str,
    reason: str = "",
    creator_user_id: str | None = None,
    actor_user_id: str | None = None,
    require_distinct_approver: bool = False,
) -> tuple[str, str]:
    """Validate workflow transition, role gate, reason requirement & maker-checker rule."""
    curr = normalize_status(current_status)
    nxt = normalize_status(target_status)

    allowed = ALLOWED_TRANSITIONS.get(curr, frozenset())
    if nxt not in allowed:
        raise AppError(
            f"Invalid status transition from {curr} to {nxt}.",
            status_code=409,
            code="INVALID_STATUS_TRANSITION",
        )

    roles_allowed = TRANSITION_ROLES.get(nxt, frozenset())
    if actor_role not in roles_allowed:
        raise AppError(
            f"Role {actor_role} is not authorized to transition application to {nxt}.",
            status_code=403,
            code="FORBIDDEN",
        )

    if nxt in REASON_REQUIRED_STATUSES and len(reason.strip()) < 3:
        raise AppError(
            f"A reason is required to transition application to {nxt}.",
            status_code=422,
            code="REASON_REQUIRED",
        )

    if (
        nxt == "APPROVED"
        and require_distinct_approver
        and creator_user_id
        and actor_user_id
        and creator_user_id == actor_user_id
    ):
        raise AppError(
            "This service requires a distinct approver (maker-checker policy).",
            status_code=403,
            code="SELF_APPROVAL_FORBIDDEN",
        )

    return curr, nxt
