"""End-to-end integration tests for the connected frontend compatibility API."""

from __future__ import annotations

import base64
from pathlib import Path

from alembic import command
from alembic.config import Config
from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient

CSRF = {"X-Requested-With": "maiyam"}
TINY_PNG = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
TINY_DOCS = {
    "aadhaar": {"dataUrl": TINY_PNG, "name": "aadhaar.jpg", "sizeBytes": 68},
    "rationCard": {"dataUrl": TINY_PNG, "name": "ration.jpg", "sizeBytes": 68},
    "passbook": {"dataUrl": TINY_PNG, "name": "passbook.jpg", "sizeBytes": 68},
}
OVERSIZED_DOC_URL = "data:image/jpeg;base64," + base64.b64encode(b"\xff" * (51 * 1024)).decode()


def _migrated_settings(db_url: str) -> Settings:
    backend_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(backend_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_dir / "migrations"))
    cfg.attributes["database_url"] = db_url
    command.upgrade(cfg, "head")

    fe_dir = Path("d:/sevaflow/sevaflow/web/public")
    return Settings(
        _env_file=None,
        app_env="testing",
        database_url=db_url,
        allowed_hosts=["testserver", "127.0.0.1", "localhost"],
        frontend_dir=str(fe_dir) if fe_dir.is_dir() else "",
        secret_key="test-secret-key-for-aes-gcm-only",
        admin_username="admin",
        admin_password="TestAdminPass!2026",
        cookie_secure=False,
    )


def test_full_connected_auth_users_sync_qr_leaderboard_flow(isolated_db_url: str) -> None:
    settings = _migrated_settings(isolated_db_url)
    app = create_app(settings)

    with TestClient(app) as tc:
        # Health & readiness stay healthy alongside compat API
        assert tc.get("/api/v1/health").status_code == 200
        assert tc.get("/api/v1/ready").status_code == 200

        # Frontend routes when mounted
        if settings.frontend_dir:
            root_redir = tc.get("/", follow_redirects=False)
            assert root_redir.status_code == 302
            assert root_redir.headers["location"] == "/login"
            assert tc.get("/login").status_code == 200
            assert tc.get("/logo.jpg").status_code == 200

        # CSRF enforced on state-changing /api calls
        assert tc.post("/api/login", json={"username": "admin", "password": "x"}).status_code == 403

        # Unified Admin login & locked password
        login_res = tc.post(
            "/api/login",
            json={"username": "admin", "password": "TestAdminPass!2026"},
            headers=CSRF,
        )
        assert login_res.status_code == 200
        assert login_res.json()["user"]["role"] == "admin"

        me = tc.get("/api/me").json()["user"]
        assert me["passwordLocked"] is True

        chpw = tc.post(
            "/api/me/password",
            json={"current": "TestAdminPass!2026", "next": "another123"},
            headers=CSRF,
        )
        assert chpw.status_code == 403

        # Admin creates Manager with Aadhaar, Aadhaar Photo, Photo, Signature & details
        mgr_res = tc.post(
            "/api/users",
            json={
                "name": "Ravi Manager",
                "aadhaar": "234567890123",
                "mobile": "9876543210",
                "photo": TINY_PNG,
                "signature": TINY_PNG,
                "details": {
                    "district": "Tiruppur",
                    "qualification": "B.Com",
                    "aadhaarPhoto": TINY_PNG,
                    "aadhaarPhotoName": "ravi-aadhaar.jpg",
                    "aadhaarPhotoOrigBytes": "2500000",
                    "aadhaarPhotoBytes": "68",
                },
                "username": "ravi.mgr",
                "password": "mgrPassword1",
                "role": "manager",
            },
            headers=CSRF,
        )
        assert mgr_res.status_code == 200
        listed_mgr = next(
            u for u in tc.get("/api/users").json()["users"] if u["username"] == "ravi.mgr"
        )
        assert listed_mgr["details"]["aadhaarPhoto"] == TINY_PNG
        assert listed_mgr["details"]["aadhaarPhotoName"] == "ravi-aadhaar.jpg"

        # Oversized staff Aadhaar photo (>50 KB) must be rejected with 400
        assert (
            tc.post(
                "/api/users",
                json={
                    "name": "Bad Photo Staff",
                    "aadhaar": "987654321098",
                    "details": {"aadhaarPhoto": OVERSIZED_DOC_URL},
                    "username": "bad.photo",
                    "password": "mgrPassword1",
                    "role": "employee",
                },
                headers=CSRF,
            ).status_code
            == 400
        )

        # Incomplete new customer must be rejected with 400
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "customers": [
                            {
                                "id": "c-incomplete",
                                "name": "Incomplete",
                                "mobile": "9999999999",
                            }
                        ]
                    }
                },
                headers=CSRF,
            ).status_code
            == 400
        )

        # Missing KYC documents or oversized (>50 KB) document must be rejected with 400
        base_c1 = {
            "id": "c-nodocs",
            "name": "NoDocs",
            "mobile": "9999999999",
            "altMobile": "9888888888",
            "gender": "M",
            "dob": "1990-05-10",
            "aadhaar": "345678901234",
            "occupation": "Mason",
            "guardian": "Murugan",
            "address": "12 Main Road",
            "district": "Tiruppur",
            "taluk": "Avinashi",
            "village": "Kunnathur",
            "pincode": "638103",
            "rationNo": "TN-RC-001",
            "cardNo": "NW-2026-001",
            "cardRegDate": "2024-01-01",
            "cardExpiry": "2029-01-01",
            "bankName": "State Bank of India",
            "bankBranch": "Avinashi",
            "accNo": "123456789012",
            "ifsc": "SBIN0000001",
        }
        assert (
            tc.post(
                "/api/sync",
                json={"upserts": {"customers": [base_c1]}},
                headers=CSRF,
            ).status_code
            == 400
        )
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "customers": [
                            {
                                **base_c1,
                                "id": "c-bigdoc",
                                "documents": {
                                    **TINY_DOCS,
                                    "passbook": {"dataUrl": OVERSIZED_DOC_URL},
                                },
                            }
                        ]
                    }
                },
                headers=CSRF,
            ).status_code
            == 400
        )
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "customers": [
                            {
                                **base_c1,
                                "id": "c-extradoc",
                                "documents": {
                                    **TINY_DOCS,
                                    "otherImage": {"dataUrl": TINY_PNG},
                                },
                            }
                        ]
                    }
                },
                headers=CSRF,
            ).status_code
            == 400
        )

        # Configure UPI ID & generate dynamic QR
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {"customers": [{**base_c1, "id": "c1", "documents": TINY_DOCS}]},
                    "deletes": {},
                    "docs": {
                        "settings": {
                            "centerName": "Labour Welfare Seva",
                            "upiId": "center@okaxis",
                            "upiName": "Labour Welfare Seva",
                            "services": [],
                        }
                    },
                },
                headers=CSRF,
            ).status_code
            == 200
        )

        qr_res = tc.get("/api/upi-qr?amount=175&note=R-00001")
        assert qr_res.status_code == 200
        assert "am=175.00" in qr_res.json()["upiUrl"]
        assert qr_res.json()["qrDataUrl"].startswith("data:image/png;base64,")

        # AES-256-GCM secret roundtrip
        enc = tc.post("/api/secret/encrypt", json={"text": "portal-pw"}, headers=CSRF).json()[
            "blob"
        ]
        assert enc.startswith("gcm:")
        dec = tc.post("/api/secret/decrypt", json={"blob": enc}, headers=CSRF).json()["text"]
        assert dec == "portal-pw"

        # Atomic receipt number
        r1 = tc.post("/api/receipt-no", json={"prefix": "R"}, headers=CSRF).json()["receiptNo"]
        r2 = tc.post("/api/receipt-no", json={"prefix": "R"}, headers=CSRF).json()["receiptNo"]
        assert r1 == "R-00001" and r2 == "R-00002"

        # Manager logs in & creates Employee
        tc.post("/api/logout", json={}, headers=CSRF)
        m_log = tc.post(
            "/api/login",
            json={"username": "ravi.mgr", "password": "mgrPassword1"},
            headers=CSRF,
        )
        assert m_log.status_code == 200
        # Manager CANNOT see Admin's customer via Aadhaar lookup
        assert tc.get("/api/lookup-aadhaar?aadhaar=345678901234").json()["found"] is False

        mgr_id = m_log.json()["user"]["id"]

        # Manager creates own customer c-mgr1
        def _cust(cid: str, name: str, aadhaar: str, extra: dict | None = None) -> dict:
            base = {
                "id": cid,
                "name": name,
                "mobile": "9999999999",
                "altMobile": "9888888888",
                "gender": "M",
                "dob": "1990-05-10",
                "aadhaar": aadhaar,
                "occupation": "Mason",
                "guardian": "Murugan",
                "address": "12 Main Road",
                "district": "Tiruppur",
                "taluk": "Avinashi",
                "village": "Kunnathur",
                "pincode": "638103",
                "rationNo": "TN-RC-001",
                "cardNo": "NW-2026-001",
                "cardRegDate": "2024-01-01",
                "cardExpiry": "2029-01-01",
                "bankName": "State Bank of India",
                "bankBranch": "Avinashi",
                "accNo": "123456789012",
                "ifsc": "SBIN0000001",
                "documents": TINY_DOCS,
            }
            if extra:
                base.update(extra)
            return base

        assert (
            tc.post(
                "/api/sync",
                json={"upserts": {"customers": [_cust("c-mgr1", "MgrCust", "612345678901")]}},
                headers=CSRF,
            ).status_code
            == 200
        )

        emp_res = tc.post(
            "/api/users",
            json={
                "name": "Divya Emp",
                "aadhaar": "456789012345",
                "username": "divya.emp",
                "password": "empPassword1",
                "role": "employee",
            },
            headers=CSRF,
        )
        assert emp_res.status_code == 200
        emp_id = emp_res.json()["user"]["id"]

        # Employee logs in: CANNOT see Admin's or Manager's customer, CAN create own customer
        tc.post("/api/logout", json={}, headers=CSRF)
        e_log = tc.post(
            "/api/login",
            json={"username": "divya.emp", "password": "empPassword1"},
            headers=CSRF,
        )
        assert e_log.status_code == 200
        assert tc.get("/api/data").json()["customers"] == []
        # Cross-scope hijack blocked with 403
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "applications": [
                            {
                                "id": "app-hijack",
                                "customerId": "c-mgr1",
                                "service": "Blocked",
                                "fee": 100,
                                "paid": 100,
                            }
                        ]
                    }
                },
                headers=CSRF,
            ).status_code
            == 403
        )
        # Spoofed createdById is overwritten server-side with emp_id
        from datetime import UTC, datetime

        now_iso = datetime.now(tz=UTC).isoformat().replace("+00:00", "Z")
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "customers": [
                            _cust("c-emp1", "EmpCust", "712345678901", {"createdById": mgr_id})
                        ],
                        "applications": [
                            {
                                "id": "app1",
                                "customerId": "c-emp1",
                                "service": "Income Certificate",
                                "fee": 250,
                                "paid": 250,
                                "receiptNo": r1,
                                "handledBy": "Divya Emp",
                                "status": "Completed",
                                "createdAt": now_iso,
                            }
                        ],
                    },
                    "deletes": {},
                    "docs": {},
                },
                headers=CSRF,
            ).status_code
            == 200
        )
        emp_custs = tc.get("/api/data").json()["customers"]
        assert [c["id"] for c in emp_custs] == ["c-emp1"]
        assert emp_custs[0]["createdById"] == emp_id
        # Manager 1 sees ONLY own customer in /api/data (NOT Employee's details or Admin's c1)
        # AND sees team COUNTS ONLY via /api/counts (NO customer details, NO amounts!)
        tc.post("/api/logout", json={}, headers=CSRF)
        assert (
            tc.post(
                "/api/login",
                json={"username": "ravi.mgr", "password": "mgrPassword1"},
                headers=CSRF,
            ).status_code
            == 200
        )
        m1_ids = {c["id"] for c in tc.get("/api/data").json()["customers"]}
        assert m1_ids == {"c-mgr1"}
        assert tc.get("/api/lookup-aadhaar?aadhaar=712345678901").json()["found"] is False
        m1_counts = tc.get("/api/counts").json()
        assert m1_counts["scope"] == "team"
        assert m1_counts["includeRevenue"] is False
        assert m1_counts["totals"]["customers"] == 2
        assert m1_counts["totals"]["totalForms"] == 1
        assert "income" not in str(m1_counts).lower()
        assert "amount" not in str(m1_counts).lower()
        assert "EmpCust" not in str(m1_counts)
        assert "712345678901" not in str(m1_counts)

        # Admin sees ONLY own customer in /api/data (c1) & ALL users' counts via /api/counts
        # (NO other users' customer details or amounts, even in /api/backup!)
        tc.post("/api/logout", json={}, headers=CSRF)
        assert (
            tc.post(
                "/api/login",
                json={"username": "admin", "password": "TestAdminPass!2026"},
                headers=CSRF,
            ).status_code
            == 200
        )
        assert {c["id"] for c in tc.get("/api/data").json()["customers"]} == {"c1"}
        admin_backup = tc.get("/api/backup").json()
        assert {c["id"] for c in admin_backup["customers"]} == {"c1"}
        admin_counts = tc.get("/api/counts").json()
        assert admin_counts["scope"] == "all"
        assert admin_counts["includeRevenue"] is True
        assert admin_counts["totals"]["customers"] == 3
        assert admin_counts["totals"]["totalForms"] == 1
        assert "totalIncome" in admin_counts["totals"]
        assert "dailyIncome" in admin_counts and "monthlyIncome" in admin_counts
        assert "EmpCust" not in str(admin_counts)
        assert "MgrCust" not in str(admin_counts)
        assert (
            tc.post(
                "/api/users",
                json={
                    "name": "Karthik Mgr2",
                    "aadhaar": "812345678901",
                    "username": "karthik.mgr2",
                    "password": "mgrPassword2",
                    "role": "manager",
                },
                headers=CSRF,
            ).status_code
            == 200
        )
        tc.post("/api/logout", json={}, headers=CSRF)
        assert (
            tc.post(
                "/api/login",
                json={"username": "karthik.mgr2", "password": "mgrPassword2"},
                headers=CSRF,
            ).status_code
            == 200
        )
        assert tc.get("/api/data").json()["customers"] == []
        assert [
            r for r in tc.get("/api/changes?since=0").json()["records"] if r["coll"] != "doc"
        ] == []
        assert tc.get("/api/counts").json()["totals"]["customers"] == 0
        assert tc.get("/api/lookup-aadhaar?aadhaar=712345678901").json()["found"] is False
        assert (
            tc.post(
                "/api/sync",
                json={"upserts": {}, "deletes": {"customers": ["c-emp1"]}},
                headers=CSRF,
            ).status_code
            == 403
        )

        # Back to Employee 1 for leaderboard (COUNT-ONLY, zero amounts!) & regression checks
        tc.post("/api/logout", json={}, headers=CSRF)
        e_log = tc.post(
            "/api/login",
            json={"username": "divya.emp", "password": "empPassword1"},
            headers=CSRF,
        )
        assert e_log.status_code == 200
        lb = tc.get("/api/leaderboard").json()
        assert lb["topEmployee"]["name"] == "Divya Emp"
        assert lb["topEmployee"]["forms"] == 1
        assert lb["topTeam"]["managerName"] == "Ravi Manager"
        assert lb["topTeam"]["teamForms"] == 1
        assert "income" not in str(lb).lower()
        assert "amount" not in str(lb).lower()
        assert "250" not in str(lb)
        assert "456789012345" not in str(lb)
        assert "234567890123" not in str(lb)
        assert tc.get("/api/data").json()["ledger"] == []
        # Employee CAN save & read their OWN ledger entry (amounts visible ONLY to creator!)
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "ledger": [
                            {
                                "id": "led-emp1",
                                "type": "income",
                                "amount": 250,
                                "date": now_iso[:10],
                                "note": "Own entry",
                                "appId": "app1",
                            }
                        ]
                    }
                },
                headers=CSRF,
            ).status_code
            == 200
        )
        assert [x["id"] for x in tc.get("/api/data").json()["ledger"]] == ["led-emp1"]
        assert (
            tc.post(
                "/api/sync",
                json={"upserts": {}, "deletes": {"applications": ["app1"]}, "docs": {}},
                headers=CSRF,
            ).status_code
            == 403
        )

        # Regression checks: malformed JSON, non-dict payloads, bad money, duplicate user
        assert (
            tc.post(
                "/api/sync",
                content=b"{bad",
                headers={**CSRF, "Content-Type": "application/json"},
            ).status_code
            == 400
        )
        assert (
            tc.post(
                "/api/sync",
                json=["not", "a", "dict"],
                headers=CSRF,
            ).status_code
            == 400
        )
        assert (
            tc.post(
                "/api/sync",
                json={"upserts": ["bad"]},
                headers=CSRF,
            ).status_code
            == 400
        )
        # Reject fractional (paise) and NaN amounts when creating a new application
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "applications": [
                            {
                                "id": "app-paise-bad",
                                "customerId": "c-emp1",
                                "service": "Test",
                                "fee": 100.50,
                                "paid": 100.50,
                                "handledBy": "Divya Emp",
                                "createdAt": now_iso,
                            }
                        ]
                    }
                },
                headers=CSRF,
            ).status_code
            == 400
        )
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "applications": [
                            {
                                "id": "app-nan-paid",
                                "customerId": "c-emp1",
                                "service": "Test2",
                                "paid": "NaN",
                                "handledBy": "Divya Emp",
                                "createdAt": now_iso,
                            }
                        ]
                    }
                },
                headers=CSRF,
            ).status_code
            == 400
        )
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "applications": [
                            {
                                "id": "app-bad-paid",
                                "customerId": "c-emp1",
                                "service": "Test",
                                "paid": "not-a-number",
                                "handledBy": "Divya Emp",
                                "createdAt": now_iso,
                            }
                        ]
                    }
                },
                headers=CSRF,
            ).status_code
            == 400
        )
        assert (
            tc.post(
                "/api/sync",
                json={
                    "upserts": {
                        "applications": [
                            {
                                "id": "app-p1",
                                "customerId": "c-emp1",
                                "service": "Whole1",
                                "paid": "10",
                                "handledBy": "Divya Emp",
                                "createdAt": now_iso,
                            },
                            {
                                "id": "app-p2",
                                "customerId": "c-emp1",
                                "service": "Whole2",
                                "paid": "20",
                                "handledBy": "Divya Emp",
                                "createdAt": now_iso,
                            },
                        ]
                    }
                },
                headers=CSRF,
            ).status_code
            == 200
        )
        lb2 = tc.get("/api/leaderboard").json()
        assert lb2["topEmployee"]["forms"] == 3
        assert "income" not in str(lb2).lower()
        assert "amount" not in str(lb2).lower()

        # Admin checks: duplicate username -> 409, bad restore counter -> 400
        tc.post("/api/logout", json={}, headers=CSRF)
        assert (
            tc.post(
                "/api/login",
                json={"username": "admin", "password": "TestAdminPass!2026"},
                headers=CSRF,
            ).status_code
            == 200
        )
        dup_u = tc.post(
            "/api/users",
            json={
                "name": "Dup User",
                "aadhaar": "567890123456",
                "username": "ravi.mgr",
                "password": "mgrPassword2",
                "role": "manager",
            },
            headers=CSRF,
        )
        assert dup_u.status_code == 409
        bad_restore = tc.post(
            "/api/restore",
            json={"schema": 1, "customers": [], "counters": {"receipt": "oops"}},
            headers=CSRF,
        )
        assert bad_restore.status_code == 400

        # Bank Account + IFSC fallback QR (no upiId) + non-admin masking
        assert (
            tc.post(
                "/api/sync",
                json={
                    "docs": {
                        "settings": {
                            "centerName": "Labour Welfare Seva",
                            "upiId": "",
                            "bankName": "Test Bank",
                            "bankAccountHolder": "TEST HOLDER",
                            "bankAccountNo": "123456789012",
                            "bankIfsc": "SBIN0000001",
                            "services": [],
                        }
                    }
                },
                headers=CSRF,
            ).status_code
            == 200
        )
        bank_qr = tc.get("/api/upi-qr?amount=350.50&note=R-00010")
        assert bank_qr.status_code == 200
        bj = bank_qr.json()
        assert bj["mode"] == "bank"
        assert "123456789012%40SBIN0000001.ifsc.npci" in bj["upiUrl"]
        assert "am=350.50" in bj["upiUrl"]
        assert "****9012" in bj["displayId"]
        assert bj["qrDataUrl"].startswith("data:image/png;base64,")

        # Employee receives masked account number on /api/data but can still generate QR
        tc.post("/api/logout", json={}, headers=CSRF)
        assert (
            tc.post(
                "/api/login",
                json={"username": "divya.emp", "password": "empPassword1"},
                headers=CSRF,
            ).status_code
            == 200
        )
        emp_settings = tc.get("/api/data").json()["docs"]["settings"]
        assert emp_settings["bankAccountNo"] == "****9012"
        assert tc.get("/api/upi-qr?amount=100&note=EmpTest").status_code == 200
