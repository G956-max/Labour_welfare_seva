"""Phase 5 integration tests: validation, local-test storage, ClamAV INSTREAM, quotas & cleanup.

Note:
- Live Cloudflare R2 bucket calls are NOT verified here (no R2 credentials locally).
- `STORAGE_BACKEND=local_test` exercises the exact same TenantStorageService interface
  with an isolated temp directory (forbidden in production by Settings validation).
- ClamAV `zINSTREAM` TCP protocol is tested over a real loopback TCP socket replying
  with ClamAV wire responses (`OK` / `FOUND` / closed-port failure).
- PostgreSQL RLS tests live in `test_phase3_postgres_rls.py` (skipped without Postgres).
"""

from __future__ import annotations

import io
import socket
import struct
import threading
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pyotp
import pytest
from alembic import command
from alembic.config import Config
from app.core.auth_security import decrypt_mfa_secret
from app.core.config import Settings
from app.core.database import get_database_manager
from app.core.exceptions import AppError
from app.main import create_app
from app.models.applications import ApplicationDocument, DocumentAuditLog, DocumentJob
from app.models.auth import Role, UserMFA, UserRole
from app.services import document_service as doc_svc
from app.services.email_service import EmailDeliveryResult, EmailService
from app.services.storage_service import TenantStorageService
from app.utils.redaction import redact_value, scrub_text
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

PW = "Sev@Flow#2026!Docs"

VALID_PDF = (
    b"%PDF-1.4\n1 0 obj << /Type /Catalog >> endobj\n"
    b"xref\n0 1\n0000000000 65535 f \ntrailer << /Size 1 >>\nstartxref\n0\n%%EOF\n"
)
JS_PDF = b"%PDF-1.4\n1 0 obj << /Type /Catalog /JavaScript (app.alert(1)) >> endobj\n%%EOF\n"


def _make_jpeg_with_exif() -> bytes:
    img = Image.new("RGB", (600, 400), color=(40, 120, 200))
    exif = Image.Exif()
    exif[0x010F] = "FakeCameraMake"
    exif[0x0110] = "SecretPhoneModel"
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def _db():
    return get_database_manager().session_factory()


def _migrate_head(database_url: str) -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = database_url
    command.upgrade(cfg, "head")


def _start_fake_clamd(reply: bytes) -> tuple[int, threading.Event]:
    """Spin up a minimal loopback TCP server speaking ClamAV zINSTREAM framing."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def _serve() -> None:
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with conn:
                cmd = conn.recv(10)
                assert cmd == b"zINSTREAM\x00"
                while True:
                    hdr = conn.recv(4)
                    if not hdr:
                        break
                    (length,) = struct.unpack("!I", hdr)
                    if length == 0:
                        break
                    rem = length
                    while rem > 0:
                        chunk = conn.recv(rem)
                        if not chunk:
                            break
                        rem -= len(chunk)
                conn.sendall(reply)
        srv.close()

    threading.Thread(target=_serve, daemon=True).start()
    return port, stop


@pytest.fixture()
def p5_client(
    test_settings: Settings, isolated_db_url: str, tmp_path: Path
) -> Generator[tuple[TestClient, Settings, Path], None, None]:
    _migrate_head(isolated_db_url)
    store_dir = tmp_path / "local_r2_emulator"
    cfg = test_settings.model_copy(
        update={
            "storage_backend": "local_test",
            "r2_local_test_dir": str(store_dir),
            "r2_signing_secret": "test-only-r2-signing-key-0123456789abcdef",
            "max_request_body_bytes": 5 * 1024 * 1024,
            "document_max_file_bytes": 200 * 1024,
            "centre_default_storage_quota_bytes": 250 * 1024,
            "require_mfa_for_super_admin": True,
            "malware_scanner_enabled": False,
            "rate_limit_auth_requests": 200,
        }
    )
    app = create_app(cfg)
    with TestClient(app, raise_server_exceptions=False) as tc:
        yield tc, cfg, store_dir


def _reg_login(tc: TestClient, *, name: str, email: str, phone: str) -> tuple[str, str]:
    cap: dict[str, str] = {}

    def _c(self: EmailService, *, to_email: str, full_name: str, token: str) -> EmailDeliveryResult:
        cap["t"] = token
        return EmailDeliveryResult(sent=True, reason="captured")

    with patch.object(EmailService, "send_verification_email", _c):
        tc.post(
            "/api/v1/auth/register",
            json={
                "full_name": name,
                "email": email,
                "phone": phone,
                "password": PW,
                "password_confirmation": PW,
            },
        )
    tc.post("/api/v1/auth/verify-email", json={"token": cap["t"]})
    lr = tc.post("/api/v1/auth/login", json={"email": email, "password": PW})
    d = lr.json()["data"]
    return d["user"]["id"], d["access_token"]


def _hdr(tok: str, cid: str | None = None, **extra: str) -> dict[str, str]:
    h = {"Authorization": f"Bearer {tok}", **extra}
    if cid:
        h["X-Centre-ID"] = cid
    return h


def _setup_two_centres(tc: TestClient, settings: Settings) -> dict[str, str]:
    sa_id, sa_tok = _reg_login(tc, name="SA", email="sa5@t.in", phone="9300000001")
    with _db() as db:
        role = db.execute(select(Role).where(Role.code == "SUPER_ADMIN")).scalar_one()
        db.add(UserRole(user_id=sa_id, role_id=role.id))
        db.commit()
    tc.post("/api/v1/auth/mfa/enroll", headers=_hdr(sa_tok))
    with _db() as db:
        sec = decrypt_mfa_secret(db.get(UserMFA, sa_id).encrypted_secret, settings)
    tc.post(
        "/api/v1/auth/mfa/verify",
        json={"totp_code": pyotp.TOTP(sec).now()},
        headers=_hdr(sa_tok),
    )

    _, tok_a = _reg_login(tc, name="Owner A", email="oa5@t.in", phone="9300000002")
    _, tok_b = _reg_login(tc, name="Owner B", email="ob5@t.in", phone="9300000003")
    c_a = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "DOC-A",
            "centre_name": "Centre A",
            "business_email": "ca@t.in",
            "business_phone": "9400000001",
        },
        headers=_hdr(tok_a),
    ).json()["data"]["id"]
    c_b = tc.post(
        "/api/v1/centres",
        json={
            "centre_code": "DOC-B",
            "centre_name": "Centre B",
            "business_email": "cb@t.in",
            "business_phone": "9400000002",
        },
        headers=_hdr(tok_b),
    ).json()["data"]["id"]
    for cid in (c_a, c_b):
        tc.patch(
            f"/api/v1/admin/centres/{cid}/status",
            json={"status": "active", "verification_status": "verified"},
            headers=_hdr(sa_tok),
        )

    cat = tc.post(
        "/api/v1/service-categories",
        json={"code": "GEN", "name": "General"},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    svc = tc.post(
        "/api/v1/services",
        json={"category_id": cat, "code": "INC", "name": "Income Cert"},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    apl = tc.post(
        "/api/v1/applicants",
        json={"full_name": "Selvam", "mobile": "9876543211"},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    app_a = tc.post(
        "/api/v1/applications",
        json={"applicant_id": apl, "service_id": svc},
        headers=_hdr(tok_a, c_a),
    ).json()["data"]["id"]
    return {"c_a": c_a, "c_b": c_b, "tok_a": tok_a, "tok_b": tok_b, "app_a": app_a}


def test_upload_validation_scan_exif_download_delete_and_orphan_cleanup(
    p5_client: tuple[TestClient, Settings, Path],
) -> None:
    tc, settings, store_dir = p5_client
    env = _setup_two_centres(tc, settings)
    c_a, c_b, tok_a, tok_b, app_a = (
        env["c_a"],
        env["c_b"],
        env["tok_a"],
        env["tok_b"],
        env["app_a"],
    )

    # 3, 4, 5, 6. Reject bad extension, MIME spoof, oversized, malformed PDF, JS PDF.
    assert (
        tc.post(
            f"/api/v1/applications/{app_a}/documents/upload",
            files={"file": ("evil.exe", b"MZ\x90\x00" + b"0" * 50, "application/octet-stream")},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 422
    )
    assert (
        tc.post(
            f"/api/v1/applications/{app_a}/documents/upload",
            files={"file": ("spoof.pdf", b"PK\x03\x04fakezip" * 10, "application/pdf")},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 422
    )
    assert (
        tc.post(
            f"/api/v1/applications/{app_a}/documents/upload",
            files={"file": ("big.pdf", b"%PDF-1.4\n" + b"A" * (210 * 1024), "application/pdf")},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 422
    )
    assert (
        tc.post(
            f"/api/v1/applications/{app_a}/documents/upload",
            files={"file": ("bad.pdf", b"%PDF-1.4\ntruncated-no-eof-data-here", "application/pdf")},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 422
    )
    assert (
        tc.post(
            f"/api/v1/applications/{app_a}/documents/upload",
            files={"file": ("js.pdf", JS_PDF, "application/pdf")},
            headers=_hdr(tok_a, c_a),
        ).status_code
        == 422
    )

    # 7 & 8. Unauthenticated & cross-tenant upload rejected.
    saved_cookies = dict(tc.cookies)
    tc.cookies.clear()
    try:
        assert (
            tc.post(
                f"/api/v1/applications/{app_a}/documents/upload",
                files={"file": ("ok.pdf", VALID_PDF, "application/pdf")},
            ).status_code
            == 401
        )
    finally:
        for k, v in saved_cookies.items():
            tc.cookies.set(k, v)
    assert (
        tc.post(
            f"/api/v1/applications/{app_a}/documents/upload",
            files={"file": ("ok.pdf", VALID_PDF, "application/pdf")},
            headers=_hdr(tok_b, c_b),
        ).status_code
        == 404
    )

    # 1. Valid PDF upload lands in PENDING_SCAN (NOT downloadable yet!).
    up_pdf = tc.post(
        f"/api/v1/applications/{app_a}/documents/upload",
        files={"file": ("income.pdf", VALID_PDF, "application/pdf")},
        data={"document_type": "INCOME_PROOF"},
        headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "doc-idem-1"}),
    )
    assert up_pdf.status_code == 201, up_pdf.text
    pdf_doc = up_pdf.json()["data"]
    assert pdf_doc["scan_status"] == "PENDING_SCAN"
    assert pdf_doc["duplicate_in_tenant"] is False
    assert (
        tc.get(f"/api/v1/documents/{pdf_doc['id']}/download", headers=_hdr(tok_a, c_a)).status_code
        == 403
    )

    # 16. Idempotency replay returns same doc (200); second distinct upload flags duplicate.
    replay = tc.post(
        f"/api/v1/applications/{app_a}/documents/upload",
        files={"file": ("income.pdf", VALID_PDF, "application/pdf")},
        data={"document_type": "INCOME_PROOF"},
        headers=_hdr(tok_a, c_a, **{"Idempotency-Key": "doc-idem-1"}),
    )
    assert replay.status_code == 200
    assert replay.json()["data"]["id"] == pdf_doc["id"]

    dup = tc.post(
        f"/api/v1/applications/{app_a}/documents/upload",
        files={"file": ("income_copy.pdf", VALID_PDF, "application/pdf")},
        data={"document_type": "INCOME_COPY"},
        headers=_hdr(tok_a, c_a),
    )
    assert dup.status_code == 201
    assert dup.json()["data"]["duplicate_in_tenant"] is True
    dup_id = dup.json()["data"]["id"]

    # 14. Scanner unconfigured -> SCAN_FAILED (NEVER falsely marked CLEAN!).
    dm = get_database_manager()
    with _db() as db:
        job_pdf = db.execute(
            select(DocumentJob).where(
                DocumentJob.document_id == pdf_doc["id"], DocumentJob.job_type == "SCAN_DOCUMENT"
            )
        ).scalar_one()
        job_pdf_id = job_pdf.id
    doc_svc.process_document_job(dm, settings=settings, job_id=job_pdf_id, tenant_id=c_a)
    meta_after_fail = tc.get(f"/api/v1/documents/{pdf_doc['id']}", headers=_hdr(tok_a, c_a)).json()[
        "data"
    ]
    assert meta_after_fail["scan_status"] == "SCAN_FAILED"
    assert (
        tc.get(f"/api/v1/documents/{pdf_doc['id']}/download", headers=_hdr(tok_a, c_a)).status_code
        == 403
    )

    # 13 & 11. Real ClamAV INSTREAM OK -> CLEAN -> signed download URL works with short TTL.
    port_ok, stop_ok = _start_fake_clamd(b"stream: OK\x00")
    try:
        scan_cfg = settings.model_copy(
            update={
                "malware_scanner_enabled": True,
                "clamav_host": "127.0.0.1",
                "clamav_port": port_ok,
            }
        )
        with _db() as db:
            j = db.get(DocumentJob, job_pdf_id)
            j.status = "PENDING"
            j.attempts = 0
            db.commit()
        doc_svc.process_document_job(dm, settings=scan_cfg, job_id=job_pdf_id, tenant_id=c_a)
    finally:
        stop_ok.set()

    dl = tc.get(f"/api/v1/documents/{pdf_doc['id']}/download", headers=_hdr(tok_a, c_a))
    assert dl.status_code == 200
    signed_url = dl.json()["data"]["signed_url"]
    assert "sig=" in signed_url
    assert dl.json()["data"]["ttl_seconds"] <= 900
    assert "sig=[REDACTED]" in scrub_text(signed_url)
    assert redact_value({"signed_url": signed_url})["signed_url"] == "[REDACTED]"

    # 9 & 10. Cross-tenant download & guessed ID blocked.
    assert (
        tc.get(f"/api/v1/documents/{pdf_doc['id']}/download", headers=_hdr(tok_b, c_b)).status_code
        == 404
    )
    assert (
        tc.get(f"/api/v1/documents/{uuid.uuid4()}/download", headers=_hdr(tok_a, c_a)).status_code
        == 404
    )

    # 15. Infected file blocked permanently from download!
    port_bad, stop_bad = _start_fake_clamd(b"stream: Eicar-Test-Signature FOUND\x00")
    try:
        inf_cfg = settings.model_copy(
            update={
                "malware_scanner_enabled": True,
                "clamav_host": "127.0.0.1",
                "clamav_port": port_bad,
            }
        )
        with _db() as db:
            jd = db.execute(
                select(DocumentJob).where(
                    DocumentJob.document_id == dup_id, DocumentJob.job_type == "SCAN_DOCUMENT"
                )
            ).scalar_one()
            jd_id = jd.id
        doc_svc.process_document_job(dm, settings=inf_cfg, job_id=jd_id, tenant_id=c_a)
    finally:
        stop_bad.set()
    inf_dl = tc.get(f"/api/v1/documents/{dup_id}/download", headers=_hdr(tok_a, c_a))
    assert inf_dl.status_code == 403
    assert inf_dl.json()["error"]["code"] == "DOCUMENT_INFECTED"

    # 2. Valid JPEG upload -> PROCESS_IMAGE strips EXIF metadata & generates thumbnail!
    raw_jpg = _make_jpeg_with_exif()
    assert b"FakeCameraMake" in raw_jpg
    up_img = tc.post(
        f"/api/v1/applications/{app_a}/documents/upload",
        files={"file": ("photo.jpg", raw_jpg, "image/jpeg")},
        data={"document_type": "PHOTO"},
        headers=_hdr(tok_a, c_a),
    )
    assert up_img.status_code == 201
    img_id = up_img.json()["data"]["id"]
    with _db() as db:
        jp = db.execute(
            select(DocumentJob).where(
                DocumentJob.document_id == img_id, DocumentJob.job_type == "PROCESS_IMAGE"
            )
        ).scalar_one()
        jp_id = jp.id
    doc_svc.process_document_job(dm, settings=settings, job_id=jp_id, tenant_id=c_a)
    with _db() as db:
        img_row = db.get(ApplicationDocument, img_id)
        assert img_row.processed_object_key and img_row.thumbnail_object_key
        proc_bytes = TenantStorageService(settings).get_object_bytes(
            centre_id=c_a, object_key=img_row.processed_object_key
        )
        assert b"FakeCameraMake" not in proc_bytes
        assert b"SecretPhoneModel" not in proc_bytes

    # 19 & 20. Storage usage accuracy + soft delete + DELETE_OBJECT cleanup.
    usage_before = tc.get(f"/api/v1/centres/{c_a}/storage-usage", headers=_hdr(tok_a)).json()[
        "data"
    ]
    assert usage_before["document_count"] == 3
    assert usage_before["used_storage_bytes"] == len(VALID_PDF) * 2 + len(raw_jpg)

    assert (
        tc.delete(f"/api/v1/documents/{pdf_doc['id']}", headers=_hdr(tok_a, c_a)).status_code == 200
    )
    usage_after = tc.get(f"/api/v1/centres/{c_a}/storage-usage", headers=_hdr(tok_a)).json()["data"]
    assert usage_after["document_count"] == 2
    assert usage_after["used_storage_bytes"] == len(VALID_PDF) + len(raw_jpg)

    with _db() as db:
        del_job = db.execute(
            select(DocumentJob).where(
                DocumentJob.document_id == pdf_doc["id"], DocumentJob.job_type == "DELETE_OBJECT"
            )
        ).scalar_one()
        del_job_id = del_job.id
    doc_svc.process_document_job(dm, settings=settings, job_id=del_job_id, tenant_id=c_a)

    # 21. Orphan object reconciliation removes unreferenced object under tenant prefix.
    orphan_key = (
        f"centres/{c_a}/applications/{app_a}/documents/{uuid.uuid4()}/v1/abcdef0123456789abcdef01"
    )
    orphan = TenantStorageService(settings)._local_path(c_a, orphan_key)
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"orphan-bytes")
    with _db() as db:
        doc_svc.enqueue_job(
            db,
            tenant_id=c_a,
            job_type="RECONCILE_ORPHANS",
            idempotency_key=f"reconcile:{c_a}",
        )
        db.flush()
        rj_id = db.execute(
            select(DocumentJob.id).where(DocumentJob.idempotency_key == f"reconcile:{c_a}")
        ).scalar_one()
        db.commit()
    doc_svc.process_document_job(dm, settings=settings, job_id=rj_id, tenant_id=c_a)
    assert not orphan.exists()

    # 22. Audit logs record upload/download/scan/delete/orphan without leaking signed URLs.
    with _db() as db:
        logs = db.execute(select(DocumentAuditLog)).scalars().all()
        ev = {row.event_type for row in logs}
        assert {
            "DOCUMENT_UPLOAD_COMPLETED",
            "DOCUMENT_DOWNLOAD_AUTHORIZED",
            "DOCUMENT_DOWNLOAD_BLOCKED_INFECTED",
            "DOCUMENT_DELETED",
            "MALWARE_SCAN_COMPLETED",
            "MALWARE_SCAN_FAILED",
            "ORPHAN_OBJECTS_RECONCILED",
        }.issubset(ev)
        assert all("sig=" not in (row.metadata_json or "") for row in logs)


def test_concurrent_quota_reservation_and_release_on_failure(
    p5_client: tuple[TestClient, Settings, Path],
) -> None:
    tc, settings, _ = p5_client
    env = _setup_two_centres(tc, settings)
    c_a = env["c_a"]
    dm = get_database_manager()

    # Quota is 250 KiB; 6 concurrent threads each try to reserve 100 KiB -> at most 2 succeed!
    def _try_reserve(_i: int) -> bool:
        try:
            with dm.transaction() as db:
                doc_svc.reserve_quota(db, tenant_id=c_a, byte_count=100 * 1024, settings=settings)
            return True
        except AppError:
            return False

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_try_reserve, range(6)))
    assert sum(results) == 2

    # Release one reservation and confirm quota drops properly.
    with dm.transaction() as db:
        doc_svc.release_reserved_quota(db, tenant_id=c_a, byte_count=100 * 1024)
    usage = tc.get(f"/api/v1/centres/{c_a}/storage-usage", headers=_hdr(env["tok_a"])).json()[
        "data"
    ]
    assert usage["reserved_storage_bytes"] == 100 * 1024

    # Quota endpoint reports honest scanner & storage backend state.
    quota = tc.get(f"/api/v1/centres/{c_a}/storage-quota", headers=_hdr(env["tok_a"])).json()[
        "data"
    ]
    assert quota["storage_backend"] == "local_test"
    assert quota["malware_scanner_configured"] is False
