"""Binary file validation (magic bytes, MIME, PDF sanity) & EXIF-stripped image processing."""

from __future__ import annotations

import hashlib
import io
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from PIL import Image, ImageOps, UnidentifiedImageError

ALLOWED_EXTENSIONS = frozenset({".pdf", ".jpg", ".jpeg", ".png"})
ALLOWED_MIME_TYPES = frozenset({"application/pdf", "image/jpeg", "image/png"})

_EXT_TO_MIME = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}

_PDF_FORBIDDEN_TOKENS = (b"/JavaScript", b"/JS ", b"/JS\n", b"/Launch", b"/EmbeddedFile")


class FileValidationError(ValueError):
    """Raised when uploaded file bytes fail format, signature, size, or safety checks."""


@dataclass(frozen=True)
class ValidatedUploadInfo:
    detected_mime_type: str
    file_size_bytes: int
    checksum_sha256: str


@dataclass(frozen=True)
class ProcessedImageCopies:
    processed_bytes: bytes
    processed_mime: str
    thumbnail_bytes: bytes
    thumbnail_mime: str


def detect_mime_from_signature(head: bytes) -> str | None:
    """Detect supported document format strictly from magic bytes (never extension)."""
    if head.startswith(b"%PDF-"):
        return "application/pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    return None


def validate_pdf_stream(stream: BinaryIO, file_size: int) -> None:
    """Validate basic PDF structure and block risky executable/embedded payloads."""
    if file_size < 32:
        raise FileValidationError("PDF file is truncated or malformed.")
    stream.seek(0)
    header = stream.read(16)
    if not header.startswith(b"%PDF-1.") and not header.startswith(b"%PDF-2."):
        raise FileValidationError("Unsupported or malformed PDF header.")

    stream.seek(max(0, file_size - 2048))
    tail = stream.read(2048)
    if b"%%EOF" not in tail:
        raise FileValidationError("PDF is missing EOF trailer and appears malformed.")

    # Scan bounded chunks with overlap for disallowed active PDF tokens.
    stream.seek(0)
    prev = b""
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        window = prev + chunk
        for token in _PDF_FORBIDDEN_TOKENS:
            if token in window:
                raise FileValidationError("PDF contains disallowed active/embedded content.")
        prev = chunk[-64:]
    stream.seek(0)


def validate_image_stream(stream: BinaryIO, expected_mime: str) -> None:
    """Verify image integrity with Pillow without silently ignoring corrupt images."""
    stream.seek(0)
    try:
        with Image.open(stream) as img:
            fmt = (img.format or "").upper()
            if expected_mime == "image/jpeg" and fmt != "JPEG":
                raise FileValidationError("Image content does not match JPEG signature.")
            if expected_mime == "image/png" and fmt != "PNG":
                raise FileValidationError("Image content does not match PNG signature.")
            img.verify()
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        if isinstance(exc, FileValidationError):
            raise
        raise FileValidationError("Corrupted or invalid image content.") from exc
    stream.seek(0)


def process_image_copy(raw_bytes: bytes, mime_type: str) -> ProcessedImageCopies:
    """Produce orientation-corrected, EXIF-stripped compressed copy + thumbnail.

    Original file bytes are NEVER modified by this helper.
    """
    with Image.open(io.BytesIO(raw_bytes)) as src:
        oriented = ImageOps.exif_transpose(src)
        # Reconstruct fresh pixel buffer so ALL EXIF/GPS/camera metadata is stripped.
        if mime_type == "image/png":
            clean = oriented.convert("RGBA" if oriented.mode in ("RGBA", "LA") else "RGB")
            proc_buf = io.BytesIO()
            clean.save(proc_buf, format="PNG", optimize=True)
            proc_mime = "image/png"
        else:
            clean = oriented.convert("RGB")
            proc_buf = io.BytesIO()
            clean.save(proc_buf, format="JPEG", quality=82, optimize=True)
            proc_mime = "image/jpeg"

        thumb = clean.convert("RGB")
        thumb.thumbnail((320, 320))
        thumb_buf = io.BytesIO()
        thumb.save(thumb_buf, format="JPEG", quality=75, optimize=True)

    return ProcessedImageCopies(
        processed_bytes=proc_buf.getvalue(),
        processed_mime=proc_mime,
        thumbnail_bytes=thumb_buf.getvalue(),
        thumbnail_mime="image/jpeg",
    )


def spool_and_validate_upload(
    source_stream: BinaryIO,
    *,
    filename: str,
    declared_content_type: str | None,
    max_bytes: int,
) -> tuple[tempfile.SpooledTemporaryFile[bytes], ValidatedUploadInfo]:
    """Stream upload into disk-backed spool, enforce size limit, compute SHA-256 & validate."""
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise FileValidationError(
            "Unsupported file extension. Allowed formats: PDF, JPEG, JPG, PNG."
        )

    spool: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(  # noqa: SIM115
        max_size=1024 * 1024
    )
    hasher = hashlib.sha256()
    total = 0
    try:
        while True:
            chunk = source_stream.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise FileValidationError(
                    f"File exceeds maximum allowed size of {max_bytes} bytes."
                )
            spool.write(chunk)
            hasher.update(chunk)

        if total == 0:
            raise FileValidationError("Uploaded file is empty.")

        spool.seek(0)
        head = spool.read(32)
        detected = detect_mime_from_signature(head)
        if detected is None or detected not in ALLOWED_MIME_TYPES:
            raise FileValidationError("Unsupported or unrecognized file signature.")

        expected_mime = _EXT_TO_MIME[ext]
        if detected != expected_mime:
            raise FileValidationError("File extension does not match actual file content.")

        if declared_content_type:
            clean_declared = declared_content_type.split(";", 1)[0].strip().lower()
            if clean_declared and clean_declared not in {detected, "application/octet-stream"}:
                raise FileValidationError("Declared MIME type does not match actual file content.")

        if detected == "application/pdf":
            validate_pdf_stream(spool, total)
        else:
            validate_image_stream(spool, detected)

        spool.seek(0)
        return spool, ValidatedUploadInfo(
            detected_mime_type=detected,
            file_size_bytes=total,
            checksum_sha256=hasher.hexdigest(),
        )
    except Exception:
        spool.close()
        raise
