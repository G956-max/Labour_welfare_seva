"""Pydantic v2 schemas for Phase 5 secure document storage & centre quotas."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class StoredDocumentData(BaseModel):
    id: str
    tenant_id: str
    application_id: str
    document_type: str
    label: str
    document_category: str
    original_filename: str | None
    detected_mime_type: str | None
    file_size_bytes: int
    checksum_sha256: str | None
    scan_status: str
    scan_result: str | None
    scan_completed_at: datetime | None
    version_number: int
    has_thumbnail: bool
    has_processed_copy: bool
    retention_until: datetime | None
    deleted_at: datetime | None
    duplicate_in_tenant: bool = False
    created_at: datetime
    updated_at: datetime


class DocumentDownloadUrlData(BaseModel):
    document_id: str
    signed_url: str
    expires_at: int
    ttl_seconds: int
    provider: str


class CentreStorageUsageData(BaseModel):
    tenant_id: str
    used_storage_bytes: int
    reserved_storage_bytes: int
    max_storage_bytes: int
    remaining_storage_bytes: int
    document_count: int
    total_uploaded_files: int
    updated_at: datetime


class CentreStorageQuotaData(BaseModel):
    tenant_id: str
    max_storage_bytes: int
    default_retention_days: int
    max_single_file_bytes: int
    storage_backend: str
    malware_scanner_configured: bool
