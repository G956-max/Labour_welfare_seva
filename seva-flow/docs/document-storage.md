# SevaFlow Phase 5 — Secure Document Management & Cloud Storage

This document covers the private Cloudflare R2 storage integration (`boto3` S3v4), binary validation, ClamAV malware scanning, EXIF-stripped image processing, centre storage quotas, retention/cleanup jobs, and honest environment limitations.

## Current Verification Status

| Component | Status |
|---|---|
| Cloudflare R2 S3v4 client (`TenantStorageService`) | Implemented via `boto3==1.45.8` (live R2 bucket **NOT yet verified** — credentials unset) |
| Local S3-compatible emulator (`STORAGE_BACKEND=local_test`) | Tested end-to-end in isolated tests (**strictly rejected** in production) |
| ClamAV `zINSTREAM` TCP client (`MalwareScanner`) | Tested over real loopback TCP socket replies (`OK` / `FOUND` / failure); **no live `clamd` installed locally** |
| PostgreSQL RLS on `centre_storage_quotas`, `document_audit_logs`, `document_jobs` | Migration `0006_document_cloud_storage` written; live PG execution pending PostgreSQL access |

## Cloudflare R2 Setup & Bucket Privacy

1. Create a **private** Cloudflare R2 bucket (disable public `r2.dev` access and custom public domains).
2. Create an R2 API token scoped strictly to `Object Read & Write` on that single bucket.
3. Configure environment variables via secret manager (see `backend/.env.example`):
   - `STORAGE_BACKEND=r2`
   - `R2_ACCOUNT_ID`, `R2_BUCKET_NAME`, `R2_ENDPOINT_URL` (optional; defaults to `https://<account>.r2.cloudflarestorage.com`)
   - `R2_REGION=auto`
   - `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`
   - `R2_SIGNED_URL_TTL_SECONDS=300` (clamped between `30` and `900`)
   - `DOCUMENT_MAX_FILE_BYTES=10485760` (also raise `MAX_REQUEST_BODY_BYTES` above this value for multipart uploads)
   - `CENTRE_DEFAULT_STORAGE_QUOTA_BYTES=524288000` (500 MiB default per centre)
   - `DOCUMENT_DEFAULT_RETENTION_DAYS=2555`
4. Object keys are generated solely on the server:
   `centres/{tenant_id}/applications/{application_id}/documents/{document_id}/v{version}/{random_hex}[_proc|_thumb]`
5. Zero binary file data is ever stored inside PostgreSQL.

## Upload & Malware Scanning Workflow

1. `POST /api/v1/applications/{application_id}/documents/upload` streams multipart chunks into a disk-backed `SpooledTemporaryFile` (`max_size=1 MiB`), computes server-side SHA-256, and enforces:
   - Allowed extensions & magic-byte signatures only: **PDF**, **JPEG**, **JPG**, **PNG**.
   - Declared MIME vs magic-byte match; rejects ZIP, EXE, spoofed extensions, truncated PDFs, and PDFs containing `/JavaScript`, `/JS`, `/Launch`, or `/EmbeddedFile`.
   - Filename sanitization (rejects `..`, `/`, `\`, null bytes).
2. Atomically reserves quota bytes in `centre_storage_quotas` (`used + reserved + size <= max_storage_bytes`). Concurrent uploads cannot bypass the quota.
3. Uploads original bytes with `ACL="private"` and verifies exact stored size via `head_object`. Failures clean up partial objects and release reserved quota.
4. Persists `application_documents` with `scan_status = 'PENDING_SCAN'` and enqueues idempotent jobs in `document_jobs` (`SCAN_DOCUMENT`, plus `PROCESS_IMAGE` for JPEG/PNG).
5. `MalwareScanner` speaks ClamAV `zINSTREAM` TCP (`MALWARE_SCANNER_ENABLED=true`, `CLAMAV_HOST`, `CLAMAV_PORT=3310`). If ClamAV is unconfigured or unreachable, files stay **`SCAN_FAILED`** and are **never** falsely marked `CLEAN`.
6. `PROCESS_IMAGE` corrects orientation (`ImageOps.exif_transpose`), strips **all EXIF/GPS metadata**, saves a compressed copy (`_proc`) and thumbnail (`_thumb`), and preserves the untouched original bytes.

## Download Authorization

- `GET /api/v1/documents/{document_id}/download` verifies authentication, active centre membership, application ownership (employees restricted to assigned/created apps; accountants blocked), `deleted_at IS NULL`, and **`scan_status == 'CLEAN'`**.
- `PENDING_SCAN`, `SCAN_FAILED`, and `INFECTED` documents return `403`.
- Signed URLs are short-lived and are **never** logged in `document_audit_logs` or app logs (`app/utils/redaction.py` also masks `X-Amz-Signature` and `sig=` parameters).

## Deletion, Retention, Orphans & Background Workers

- `DELETE /api/v1/documents/{document_id}` soft-deletes metadata (`deleted_at`, `scan_status='DELETED'`), decrements used quota, and enqueues `DELETE_OBJECT` (retried up to `max_attempts=3`).
- `RECONCILE_ORPHANS` lists tenant prefix objects and deletes unreferenced orphaned objects.
- Jobs execute strictly via `run_in_tenant_context(...)` carrying trusted `tenant_id`.

## API Endpoints

| Method | Path | Roles |
|---|---|---|
| `POST` | `/api/v1/applications/{application_id}/documents/upload` | Owner, Manager, Employee |
| `GET` | `/api/v1/applications/{application_id}/documents` | Owner, Manager, Employee |
| `GET` | `/api/v1/documents/{document_id}` | Owner, Manager, Employee |
| `GET` | `/api/v1/documents/{document_id}/download` | Owner, Manager, Employee (`CLEAN` only) |
| `DELETE` | `/api/v1/documents/{document_id}` | Owner, Manager |
| `GET` | `/api/v1/centres/{centre_id}/storage-usage` | Owner, Manager, Accountant |
| `GET` | `/api/v1/centres/{centre_id}/storage-quota` | Owner, Manager, Accountant |

## Frontend Compatibility

Existing Labour Welfare Seva UI (`d:/sevaflow/sevaflow/web/public/`) has no binary document upload API calls (it stores base64 staff photos/signatures via `/api/users`), so zero existing frontend routes or behaviors were altered.

## ClamAV Installation (Production Linux / Docker)

```bash
apt-get install -y clamav-daemon clamav-freshclam
freshclam && systemctl enable --now clamav-daemon
# Expose clamd TCP ONLY on an internal private network / loopback (port 3310)
```

## Backup, Recovery & Production Blockers

- Enable R2 object versioning or periodic cross-region replication alongside automated PostgreSQL backups.
- **Unresolved before production launch:**
  1. Provision real Cloudflare R2 private bucket & run live upload/head/presigned-GET/delete test.
  2. Deploy real `clamd` ClamAV daemon and verify EICAR test signature blocking end-to-end.
  3. Run PostgreSQL migrations (`0004`–`0006`) + `setup_postgres_rls_role.sql` + `test_phase3_postgres_rls.py` under restricted `sevaflow_app` role.
  4. Monitor `pillow==13.0.0` advisory `GHSA-rr9w-vmjp-9cg9` (no patched version on PyPI yet — consider isolating image decoding in a sandboxed worker container in production).
