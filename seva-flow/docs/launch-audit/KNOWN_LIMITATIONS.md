# Known Limitations

1. **No Local Infrastructure Services:** `docker`, `psql` (PostgreSQL), `k6`, and `clamd` (ClamAV) are not installed on this Windows host.
2. **External Integrations Disabled / Unverified Locally:** Cloudflare R2 (`STORAGE_BACKEND=disabled`), ClamAV (`MALWARE_SCANNER_ENABLED=false`), SMTP (`EMAIL_PROVIDER=disabled`), India DLT SMS (`SMS_PROVIDER=disabled`), Meta WhatsApp Cloud API (`WHATSAPP_PROVIDER=disabled`), Phase 6 Payment Gateway (`PAYMENT_GATEWAY_PROVIDER=none`), Phase 10 Subscription Gateway (`SUBSCRIPTION_GATEWAY_PROVIDER=none`).
3. **Frontend Integration Gap:** Existing `d:\sevaflow\sevaflow\web\public\` interacts solely with legacy `/api/*` (`compat.py`) and does not yet expose UI screens for Phases 2–10 `/api/v1/*`.
4. **Live Browser Audit Blocked:** Chrome remote debugging (`DevToolsActivePort`) was unavailable during this audit session.
5. **No Worker Daemons Running:** Document scanning/processing, notification dispatch, scheduled report generation, and subscription renewal/trial-expiry sweeps require dedicated background worker processes in deployment.
6. **Pillow Upstream Advisory:** `pillow==13.0.0` (`GHSA-rr9w-vmjp-9cg9`) has no published patched version yet on OSV/PyPI at audit time.
7. **Tax Compliance Pending:** Subscription invoices default to non-GST-verified proforma status (`SUBSCRIPTION_GST_VERIFIED_BILLING=false`) pending professional CA review.
8. **No Automated Bank Payouts or Statutory Payroll Deductions:** Salary payments are manually recorded and verified; PF/ESI/TDS calculations are intentionally disabled pending explicit configuration and legal review.
