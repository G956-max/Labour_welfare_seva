# Phase 8 — Employee Management, Attendance, Leave, Shifts & Payroll

## Overview
Phase 8 adds tenant-isolated workforce operations on top of Phases 1–7 (`0009_employee_workforce`), reusing Phase 2 authentication, Phase 3 `centre_invitations`/`centre_members`, Phase 5 private object storage conventions, Phase 6 cash session integration, and Phase 7 post-commit notifications. Existing `employees` (Phase 3 composite FK stub) remains untouched.

## Key Modules
- Models: [workforce.py](file:///d:/sevaflow/seva-flow/backend/app/models/workforce.py) (17 tables with composite `(tenant_id, ...)` FKs and PostgreSQL `ENABLE + FORCE ROW LEVEL SECURITY` DDL; append-only `attendance_corrections`, `payroll_adjustments`, `employee_audit_logs`).
- Schemas: [workforce.py](file:///d:/sevaflow/seva-flow/backend/app/schemas/workforce.py)
- Service: [workforce_service.py](file:///d:/sevaflow/seva-flow/backend/app/services/workforce_service.py)
- Endpoints: [workforce.py](file:///d:/sevaflow/seva-flow/backend/app/api/v1/endpoints/workforce.py)

## RBAC & Granular Permissions
Deny-by-default permissions (`employee.*`, `attendance.*`, `payroll.*`, `application.*`, `finance.*`) combine `ROLE_DEFAULT_PERMISSIONS` with tenant-scoped `employee_permissions` overrides. Protected permissions (`payroll.approve`, `payroll.process`, `employee.deactivate`) can only be granted or revoked by `CENTRE_OWNER`. Employees can view only their own profile/salary history unless granted `payroll.view`.

## Invitations, Shifts, Attendance & Leave
- **Invitations:** Reuse `centre_invitations` (SHA-256 hashed one-time expiring tokens, email mismatch protection, duplicate active membership block, auto-creating `centre_employees` on accept). Raw tokens are never logged.
- **Shifts & Schedules:** `HH:MM` validation, overnight shift duration calculation, centre timezone (`Asia/Kolkata`), break & grace period settings. Late arrivals do not automatically trigger salary deductions.
- **Attendance:** Unique `(tenant_id, employee_id, attendance_date)` prevents duplicates. No GPS tracking or biometric monitoring is implemented. Manual corrections record immutable `attendance_corrections` rows.
- **Leave:** Centre-configurable `leave_types` (`CASUAL_LEAVE`, `SICK_LEAVE`, `EARNED_LEAVE`, `UNPAID_LEAVE`, `OTHER`), overlap conflict checks, automatic `employee_leave_balances` updates, and `ON_LEAVE` attendance syncing on approval.

## Payroll, Salary Payments & Advances (DECIMAL-Safe)
- Formula (`NUMERIC(12,2)`, zero floating-point arithmetic):
  - `Gross = Basic + Allowances + Incentives + Overtime + OtherEarnings`
  - `TotalDeductions = UnpaidLeaveDeductions + AdvanceRecovery + OtherDeductions`
  - `Net = max(0.00, Gross - TotalDeductions)`
- No automatic statutory deductions are applied without explicit configuration and legal review.
- `payroll_records` enforces `UNIQUE (tenant_id, employee_id, payroll_month)` and sets `is_locked=true` upon approval. Post-approval edits use append-only `payroll_adjustments`.
- `advance_recoveries` enforces `UNIQUE (tenant_id, advance_id, payroll_id)` to prevent duplicate advance deductions.
- `salary_payments` requires `APPROVED` / `PARTIALLY_PAID` status, rejects overpayment, deduplicates via `Idempotency-Key`, sets `is_manual_payment=true` (never claims automated bank transfer verification), and posts a `CASH` `EXPENSE` movement into an open daily cash session when `method=CASH`.

## Notifications & Privacy
Post-commit Phase 7 in-app notices trigger for invitations, leave decisions, attendance corrections, shift updates, payroll generation/approval, and salary payment recording. Salary amounts are never included in notification text.

## Known Limitations & Production Blockers
- Live PostgreSQL RLS verification for revision `0009_employee_workforce` under `sevaflow_app` remains pending a real PostgreSQL instance.
- Automated bank transfer payouts and statutory tax/PF/ESI calculations are intentionally not claimed or enabled without configuration/legal review.
- Employee document binary upload endpoint wiring to R2/ClamAV shares Phase 5 storage services and awaits live R2/ClamAV verification.
