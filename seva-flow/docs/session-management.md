# SevaFlow Phase 2 — Session Management

## Persistent Session Model

Every login creates a server-side row in `user_sessions` linked to a refresh-token family in `refresh_tokens`:

- `id` — UUID session identifier, embedded as `sid` in access JWTs.
- `user_id` — Owner FK (`ON DELETE CASCADE`).
- `created_at`, `last_activity_at`, `expires_at` — UTC timestamps.
- `revoked_at`, `revoke_reason` — Populated on logout, rotation reuse, password change/reset, user revocation, or admin suspension.
- `user_agent` — Truncated to 300 characters.
- `ip_masked` — Privacy-masked network prefix (`/24` IPv4, `/48` IPv6). Raw IP addresses are never stored.

## Operations

| Endpoint | Method | Behavior |
|---|---|---|
| `/api/v1/auth/sessions` | `GET` | Lists only active, unrevoked, unexpired sessions owned by the caller with `is_current` flag. |
| `/api/v1/auth/sessions/{session_id}` | `DELETE` | Revokes a specific session owned by the caller (returns `404` if missing or owned by another user, preventing IDOR). |
| `/api/v1/auth/logout` | `POST` | Revokes the current session and all its refresh tokens; clears `sf_access`, `sf_refresh`, `sf_csrf` cookies. |
| `/api/v1/auth/logout-all` | `POST` | Revokes every active session and refresh token belonging to the user; clears cookies. |

## Automatic & Security-Driven Revocation

Sessions are invalidated immediately when:

1. The user calls `/logout`, `/logout-all`, or `DELETE /sessions/{id}`.
2. A rotated or revoked refresh token is replayed (`reason = refresh_token_reuse_detected`), invalidating the entire token family and session.
3. Password reset completes (`reason = password_reset` — revokes **all** sessions).
4. Password change completes (`reason = password_changed` — revokes all **other** sessions, keeps current session).
5. A `SUPER_ADMIN` suspends the account (`reason = account_suspended` — revokes **all** sessions).
6. `expires_at` passes.

## Suspicious Sign-In Detection

On successful password login, the service compares the masked IP prefix against the user's prior 20 sessions. If a previously unseen IP prefix appears, `new_ip_prefix: true` is recorded in the `LOGIN_SUCCEEDED` audit event metadata for monitoring and future alerting.

## Cookie Cleanup & Expiry Policy

Access tokens expire after 15 minutes (`ACCESS_TOKEN_EXPIRE_MINUTES`) and refresh sessions expire after 14 days (`REFRESH_TOKEN_EXPIRE_DAYS`). Periodically prune expired revoked `user_sessions`, `refresh_tokens`, and stale `rate_limits` buckets in production via a scheduled DB maintenance job (outside request paths).
