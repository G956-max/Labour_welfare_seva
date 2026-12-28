"""Tenant-isolated Cloudflare R2 (S3v4) & local-test object storage service.

- Private bucket only (zero public URLs).
- Server-generated random tenant-scoped object keys.
- Live Cloudflare R2 uploads/downloads use boto3 S3v4 when STORAGE_BACKEND=r2.
- `STORAGE_BACKEND=local_test` is strictly rejected in production and exists solely
  for isolated development/integration testing without live R2 credentials.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from urllib.parse import urlencode

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from app.core.config import Settings

_ID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9._ -]{1,120}$")
_VER_RE = re.compile(r"^v\d{1,6}$")
_HEX_RE = re.compile(r"^[0-9a-f]{16,64}$")


class StorageSecurityError(ValueError):
    """Raised when an object key or filename fails tenant isolation validation."""


class StorageNotConfiguredError(RuntimeError):
    """Raised when live Cloudflare R2 credentials are absent."""


@dataclass(frozen=True)
class SignedDocumentAccess:
    storage_key: str
    signed_url: str
    expires_at: int
    ttl_seconds: int
    provider: str


def _validate_id(value: str, label: str) -> str:
    clean = (value or "").strip()
    if not _ID_RE.fullmatch(clean):
        raise StorageSecurityError(f"Invalid {label} identifier.")
    return clean


def sanitize_filename(filename: str) -> str:
    """Strip directory components and block traversal / unsafe characters."""
    raw = (filename or "").strip()
    if not raw or ".." in raw or "/" in raw or "\\" in raw or "\x00" in raw:
        raise StorageSecurityError("Invalid filename (path traversal or separators disallowed).")
    if not _SAFE_FILENAME_RE.fullmatch(raw):
        raise StorageSecurityError("Filename contains disallowed characters.")
    return raw


def build_document_storage_key(*, centre_id: str, application_id: str, document_id: str) -> str:
    """Generate canonical tenant-scoped private R2 object key on the server only."""
    cid = _validate_id(centre_id, "centre_id")
    aid = _validate_id(application_id, "application_id")
    did = _validate_id(document_id, "document_id")
    return f"centres/{cid}/applications/{aid}/documents/{did}"


def build_versioned_object_key(
    *,
    centre_id: str,
    application_id: str,
    document_id: str,
    version_number: int = 1,
    variant: str = "",
) -> str:
    """Generate random server-side versioned object key strictly scoped to one tenant."""
    cid = _validate_id(centre_id, "centre_id")
    aid = _validate_id(application_id, "application_id")
    did = _validate_id(document_id, "document_id")
    ver = max(1, int(version_number))
    rand = secrets.token_hex(12)
    suffix = f"_{variant}" if variant in {"proc", "thumb"} else ""
    return f"centres/{cid}/applications/{aid}/documents/{did}/v{ver}/{rand}{suffix}"


def verify_key_belongs_to_tenant(storage_key: str, *, centre_id: str) -> bool:
    """Ensure a stored key strictly matches the authorized tenant prefix with no traversal."""
    if not storage_key or ".." in storage_key or "\\" in storage_key or "\x00" in storage_key:
        return False
    cid = _validate_id(centre_id, "centre_id")
    prefix = f"centres/{cid}/applications/"
    if not storage_key.startswith(prefix):
        return False
    parts = storage_key.split("/")
    if len(parts) == 6:
        return (
            parts[0] == "centres"
            and parts[1] == cid
            and parts[2] == "applications"
            and bool(_ID_RE.fullmatch(parts[3]))
            and parts[4] == "documents"
            and bool(_ID_RE.fullmatch(parts[5]))
        )
    if len(parts) == 8:
        leaf = parts[7].split("_", 1)[0]
        return (
            parts[0] == "centres"
            and parts[1] == cid
            and parts[2] == "applications"
            and bool(_ID_RE.fullmatch(parts[3]))
            and parts[4] == "documents"
            and bool(_ID_RE.fullmatch(parts[5]))
            and bool(_VER_RE.fullmatch(parts[6]))
            and bool(_HEX_RE.fullmatch(leaf))
        )
    return False


class TenantStorageService:
    """Private Cloudflare R2 (S3v4) object storage + isolated local-test emulator."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._s3_client = None

    @property
    def backend(self) -> str:
        return self._settings.storage_backend

    @property
    def is_r2_configured(self) -> bool:
        endpoint = self._settings.r2_endpoint_url.strip() or self._settings.r2_account_id.strip()
        return bool(
            endpoint
            and self._settings.r2_bucket_name.strip()
            and self._settings.r2_access_key_id.strip()
            and self._settings.r2_secret_access_key.strip()
        )

    def _endpoint_url(self) -> str:
        explicit = self._settings.r2_endpoint_url.strip()
        if explicit:
            return explicit
        return f"https://{self._settings.r2_account_id.strip()}.r2.cloudflarestorage.com"

    def _get_s3(self):
        if self._s3_client is None:
            if not self.is_r2_configured:
                raise StorageNotConfiguredError("Cloudflare R2 credentials are not configured.")
            self._s3_client = boto3.client(
                "s3",
                endpoint_url=self._endpoint_url(),
                aws_access_key_id=self._settings.r2_access_key_id.strip(),
                aws_secret_access_key=self._settings.r2_secret_access_key.strip(),
                region_name=self._settings.r2_region or "auto",
                config=BotoConfig(
                    signature_version="s3v4",
                    connect_timeout=10,
                    read_timeout=30,
                    retries={"max_attempts": 3, "mode": "standard"},
                ),
            )
        return self._s3_client

    def _local_root(self) -> Path:
        root_str = self._settings.r2_local_test_dir.strip()
        if not root_str:
            raise StorageNotConfiguredError("R2_LOCAL_TEST_DIR is not configured.")
        root = Path(root_str).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _win_long(self, p: Path) -> Path:
        raw = str(p)
        if os.name == "nt" and len(raw) >= 230 and not raw.startswith("\\\\?\\"):
            return Path("\\\\?\\" + raw)
        return p

    def _local_path(self, centre_id: str, object_key: str) -> Path:
        if not verify_key_belongs_to_tenant(object_key, centre_id=centre_id):
            raise StorageSecurityError("Object key does not belong to the authorized centre.")
        root = self._local_root()
        target = (root / object_key).resolve()
        if not str(target).startswith(str(root)):
            raise StorageSecurityError("Resolved storage path escapes root directory.")
        return self._win_long(target)

    def put_object_stream(
        self,
        *,
        centre_id: str,
        object_key: str,
        stream: BinaryIO,
        content_type: str,
        content_length: int,
    ) -> None:
        if not verify_key_belongs_to_tenant(object_key, centre_id=centre_id):
            raise StorageSecurityError("Object key does not belong to the authorized centre.")
        stream.seek(0)
        if self.backend == "r2":
            self._get_s3().put_object(
                Bucket=self._settings.r2_bucket_name.strip(),
                Key=object_key,
                Body=stream,
                ContentType=content_type,
                ContentLength=content_length,
                ACL="private",
            )
            return
        if self.backend == "local_test":
            path = self._local_path(centre_id, object_key)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("wb") as out:
                shutil.copyfileobj(stream, out, length=65536)
            return
        raise StorageNotConfiguredError(
            "Object storage is disabled (configure STORAGE_BACKEND=r2 in production)."
        )

    def head_object(self, *, centre_id: str, object_key: str) -> int | None:
        """Verify stored object exists and return its exact byte size."""
        if not verify_key_belongs_to_tenant(object_key, centre_id=centre_id):
            raise StorageSecurityError("Object key does not belong to the authorized centre.")
        if self.backend == "r2":
            try:
                res = self._get_s3().head_object(
                    Bucket=self._settings.r2_bucket_name.strip(), Key=object_key
                )
                return int(res["ContentLength"])
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code in {"404", "NoSuchKey", "NotFound"}:
                    return None
                raise
        if self.backend == "local_test":
            path = self._local_path(centre_id, object_key)
            return path.stat().st_size if path.is_file() else None
        raise StorageNotConfiguredError("Object storage is disabled.")

    def get_object_bytes(self, *, centre_id: str, object_key: str) -> bytes:
        if not verify_key_belongs_to_tenant(object_key, centre_id=centre_id):
            raise StorageSecurityError("Object key does not belong to the authorized centre.")
        if self.backend == "r2":
            res = self._get_s3().get_object(
                Bucket=self._settings.r2_bucket_name.strip(), Key=object_key
            )
            return res["Body"].read()
        if self.backend == "local_test":
            path = self._local_path(centre_id, object_key)
            return path.read_bytes()
        raise StorageNotConfiguredError("Object storage is disabled.")

    def delete_object(self, *, centre_id: str, object_key: str) -> bool:
        if not verify_key_belongs_to_tenant(object_key, centre_id=centre_id):
            raise StorageSecurityError("Object key does not belong to the authorized centre.")
        if self.backend == "r2":
            try:
                self._get_s3().delete_object(
                    Bucket=self._settings.r2_bucket_name.strip(), Key=object_key
                )
                return True
            except (BotoCoreError, ClientError):
                return False
        if self.backend == "local_test":
            path = self._local_path(centre_id, object_key)
            if path.is_file():
                path.unlink()
            return True
        raise StorageNotConfiguredError("Object storage is disabled.")

    def list_keys_for_tenant(self, *, centre_id: str) -> list[str]:
        cid = _validate_id(centre_id, "centre_id")
        prefix = f"centres/{cid}/applications/"
        if self.backend == "r2":
            s3 = self._get_s3()
            paginator = s3.get_paginator("list_objects_v2")
            keys: list[str] = []
            for page in paginator.paginate(
                Bucket=self._settings.r2_bucket_name.strip(), Prefix=prefix
            ):
                for obj in page.get("Contents", []):
                    keys.append(str(obj["Key"]))
            return keys
        if self.backend == "local_test":
            root = self._local_root()
            base = self._win_long(root / "centres" / cid / "applications")
            if not base.is_dir():
                return []
            prefix_cmp = str(root).removeprefix("\\\\?\\")
            results: list[str] = []
            for dirpath, _dirnames, filenames in os.walk(str(base)):
                clean_dir = dirpath.removeprefix("\\\\?\\")
                for fname in filenames:
                    full = os.path.join(clean_dir, fname)
                    results.append(os.path.relpath(full, prefix_cmp).replace("\\", "/"))
            return results
        return []

    def create_signed_download_descriptor(
        self,
        *,
        centre_id: str,
        storage_key: str,
        ttl_seconds: int | None = None,
    ) -> SignedDocumentAccess:
        """Issue a short-lived private signed URL (never permanent/public)."""
        if not verify_key_belongs_to_tenant(storage_key, centre_id=centre_id):
            raise StorageSecurityError("Object key does not belong to the authorized centre.")

        ttl = min(max(ttl_seconds or self._settings.r2_signed_url_ttl_seconds, 30), 900)
        expires_at = int(time.time()) + ttl

        if self.backend == "r2" and self.is_r2_configured:
            url = self._get_s3().generate_presigned_url(
                ClientMethod="get_object",
                Params={
                    "Bucket": self._settings.r2_bucket_name.strip(),
                    "Key": storage_key,
                },
                ExpiresIn=ttl,
            )
            return SignedDocumentAccess(
                storage_key=storage_key,
                signed_url=url,
                expires_at=expires_at,
                ttl_seconds=ttl,
                provider="cloudflare_r2_private",
            )

        signing_secret = (
            self._settings.r2_secret_access_key.strip() or self._settings.r2_signing_secret.strip()
        )
        if not signing_secret:
            raise StorageNotConfiguredError(
                "Cloudflare R2 credentials are not configured; private document downloads "
                "are unavailable until R2 provisioning."
            )
        msg = f"GET\n{storage_key}\n{expires_at}".encode()
        sig = hmac.new(signing_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
        query = urlencode({"expires": expires_at, "sig": sig})
        scheme = (
            "local-private://emulator" if self.backend == "local_test" else "r2-private://local"
        )
        provider = (
            "local_test_emulator" if self.backend == "local_test" else "r2_prepared_unconfigured"
        )
        return SignedDocumentAccess(
            storage_key=storage_key,
            signed_url=f"{scheme}/{storage_key}?{query}",
            expires_at=expires_at,
            ttl_seconds=ttl,
            provider=provider,
        )
