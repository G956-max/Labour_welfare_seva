# SevaFlow Phase 3 — Centre Management & Settings

## Centre Lifecycle

| Status | Meaning | Operational Endpoints |
|---|---|---|
| `pending` | Created by user; awaiting platform verification/activation | Blocked (`403 CENTRE_INACTIVE`); profile/settings view & edit allowed |
| `active` | Verified/activated by MFA-protected `SUPER_ADMIN` | Allowed |
| `suspended` | Temporarily frozen by platform admin (reason recorded) | Blocked (`403 CENTRE_INACTIVE`) |
| `deactivated` | Permanently closed (no destructive DELETE on `centres`) | Blocked (`403 CENTRE_INACTIVE`) |

- `POST /api/v1/centres` always initializes `status = 'pending'`, `verification_status = 'unverified'`, and `subscription_status = 'trial'`.
- `centre_code` is normalized to uppercase and enforced unique at the database level (`409 DUPLICATE_CENTRE_CODE`).
- `PATCH /api/v1/centres/{centre_id}` uses `extra="forbid"` so owners/managers cannot alter `status`, `verification_status`, `subscription_status`, or `owner_user_id`.

## Centre Settings

Each centre owns an isolated row in `centre_settings` (`tenant_id` primary key):

- Display name, contact email/phone, address
- Receipt & application number prefixes and sequential counters (`next_application_seq`, `next_receipt_seq`)
- Timezone (default `Asia/Kolkata`)
- JSON `notifications` and `operational` maps (redacted before persistence if sensitive keys appear)

Every update writes an immutable record to `centre_settings_history` and a `CENTRE_SETTINGS_UPDATED` event to `centre_audit_logs`.
