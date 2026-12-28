"""Provider-independent adapters for Email, India DLT SMS, and WhatsApp Business Platform.

No adapter fakes delivery or marks external messages DELIVERED on API acceptance.
Real credentials/approvals are required for live dispatch.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import smtplib
import time
import urllib.error
import urllib.request
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import make_msgid

from app.core.config import Settings
from app.services.email_service import EmailService
from app.utils.redaction import scrub_text


@dataclass(frozen=True)
class ProviderResult:
    accepted: bool
    provider_name: str
    provider_message_id: str | None = None
    http_status: int | None = None
    latency_ms: int = 0
    retryable: bool = False
    error_code: str | None = None
    error_detail: str | None = None


class NotificationChannelProvider(ABC):
    channel: str
    name: str

    @property
    @abstractmethod
    def is_configured(self) -> bool: ...

    @abstractmethod
    def send(
        self,
        *,
        destination: str,
        subject: str,
        text_body: str,
        html_body: str | None = None,
        language: str = "en",
        provider_template_id: str | None = None,
        template_vars: list[str] | None = None,
    ) -> ProviderResult: ...


class EmailProvider(NotificationChannelProvider):
    """SMTP TLS adapter reusing Phase 2 EmailService configuration."""

    channel = "EMAIL"
    name = "SMTP"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._legacy_service = EmailService(settings)

    @property
    def is_configured(self) -> bool:
        return self._legacy_service.is_configured

    def send(
        self,
        *,
        destination: str,
        subject: str,
        text_body: str,
        html_body: str | None = None,
        language: str = "en",
        provider_template_id: str | None = None,
        template_vars: list[str] | None = None,
    ) -> ProviderResult:
        _ = (language, provider_template_id, template_vars)
        if not self.is_configured:
            return ProviderResult(
                accepted=False,
                provider_name="SMTP",
                retryable=False,
                error_code="PROVIDER_NOT_CONFIGURED",
                error_detail="SMTP provider credentials are not configured.",
            )

        msg = EmailMessage()
        msg_id = make_msgid(domain="sevaflow.local")
        msg["Message-ID"] = msg_id
        msg["Subject"] = subject
        msg["From"] = f"{self._settings.smtp_from_name} <{self._settings.smtp_from_email}>"
        msg["To"] = destination
        msg.set_content(text_body, subtype="plain", charset="utf-8")
        if html_body:
            msg.add_alternative(html_body, subtype="html", charset="utf-8")

        start = time.perf_counter()
        try:
            with smtplib.SMTP(
                self._settings.smtp_host, self._settings.smtp_port, timeout=10
            ) as smtp:
                smtp.ehlo()
                if self._settings.smtp_use_tls:
                    smtp.starttls()
                    smtp.ehlo()
                if self._settings.smtp_username and self._settings.smtp_password:
                    smtp.login(self._settings.smtp_username, self._settings.smtp_password)
                smtp.send_message(msg)
            latency = int((time.perf_counter() - start) * 1000)
            return ProviderResult(
                accepted=True,
                provider_name="SMTP",
                provider_message_id=msg_id.strip("<>"),
                http_status=250,
                latency_ms=latency,
            )
        except (smtplib.SMTPConnectError, smtplib.SMTPServerDisconnected, TimeoutError) as exc:
            latency = int((time.perf_counter() - start) * 1000)
            return ProviderResult(
                accepted=False,
                provider_name="SMTP",
                latency_ms=latency,
                retryable=True,
                error_code="SMTP_TRANSIENT_ERROR",
                error_detail=scrub_text(type(exc).__name__)[:200],
            )
        except smtplib.SMTPResponseException as exc:
            latency = int((time.perf_counter() - start) * 1000)
            retryable = 400 <= exc.smtp_code < 500
            return ProviderResult(
                accepted=False,
                provider_name="SMTP",
                http_status=exc.smtp_code,
                latency_ms=latency,
                retryable=retryable,
                error_code=f"SMTP_{exc.smtp_code}",
                error_detail=scrub_text(f"SMTP response {exc.smtp_code}")[:200],
            )
        except (smtplib.SMTPException, OSError) as exc:
            latency = int((time.perf_counter() - start) * 1000)
            return ProviderResult(
                accepted=False,
                provider_name="SMTP",
                latency_ms=latency,
                retryable=False,
                error_code="SMTP_FAILURE",
                error_detail=scrub_text(type(exc).__name__)[:200],
            )


class SMSProvider(NotificationChannelProvider):
    """India TRAI/DLT-aware transactional SMS adapter (MSG91 or generic HTTPS endpoint)."""

    channel = "SMS"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.name = settings.sms_provider.upper() if settings.sms_provider != "disabled" else "NONE"

    @property
    def is_configured(self) -> bool:
        return (
            self._settings.sms_provider in {"msg91", "http_generic"}
            and bool(self._settings.sms_api_key.strip())
            and bool(self._settings.sms_sender_id.strip())
        )

    def send(
        self,
        *,
        destination: str,
        subject: str,
        text_body: str,
        html_body: str | None = None,
        language: str = "en",
        provider_template_id: str | None = None,
        template_vars: list[str] | None = None,
    ) -> ProviderResult:
        _ = (subject, html_body, template_vars)
        if not self.is_configured:
            return ProviderResult(
                accepted=False,
                provider_name=self.name,
                retryable=False,
                error_code="PROVIDER_NOT_CONFIGURED",
                error_detail="SMS provider credentials or sender ID are not configured.",
            )
        # TRAI/DLT compliance: transactional route requires an approved template ID.
        if not (provider_template_id or "").strip():
            return ProviderResult(
                accepted=False,
                provider_name=self.name,
                retryable=False,
                error_code="DLT_TEMPLATE_ID_REQUIRED",
                error_detail="Approved DLT template ID is required for transactional SMS.",
            )

        if self._settings.sms_provider == "msg91":
            url = (
                self._settings.sms_api_base_url.strip() or "https://control.msg91.com/api/v5/flow/"
            )
            payload = {
                "template_id": provider_template_id.strip(),
                "sender": self._settings.sms_sender_id.strip(),
                "short_url": "0",
                "mobiles": destination.lstrip("+"),
                "unicode": "1" if language == "ta" else "0",
                "message": text_body,
            }
            headers = {
                "Content-Type": "application/json",
                "authkey": self._settings.sms_api_key.strip(),
            }
        else:
            url = self._settings.sms_api_base_url.strip()
            if not url.startswith("https://"):
                return ProviderResult(
                    accepted=False,
                    provider_name=self.name,
                    retryable=False,
                    error_code="INVALID_SMS_ENDPOINT",
                    error_detail="SMS_API_BASE_URL must use https://.",
                )
            payload = {
                "route": "transactional",
                "sender_id": self._settings.sms_sender_id.strip(),
                "dlt_entity_id": self._settings.sms_dlt_entity_id.strip(),
                "dlt_template_id": provider_template_id.strip(),
                "to": destination,
                "language": language,
                "message": text_body,
            }
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._settings.sms_api_key.strip()}",
            }

        return _post_json(
            provider_name=self.name,
            url=url,
            payload=payload,
            headers=headers,
            id_keys=("request_id", "message_id", "id"),
        )


class WhatsAppProvider(NotificationChannelProvider):
    """Official Meta WhatsApp Business Platform (Cloud API) template-only adapter."""

    channel = "WHATSAPP"

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self.name = "META_CLOUD" if settings.whatsapp_provider == "meta_cloud" else "NONE"

    @property
    def is_configured(self) -> bool:
        return (
            self._settings.whatsapp_provider == "meta_cloud"
            and bool(self._settings.whatsapp_phone_number_id.strip())
            and bool(self._settings.whatsapp_access_token.strip())
        )

    def send(
        self,
        *,
        destination: str,
        subject: str,
        text_body: str,
        html_body: str | None = None,
        language: str = "en",
        provider_template_id: str | None = None,
        template_vars: list[str] | None = None,
    ) -> ProviderResult:
        _ = (subject, text_body, html_body)
        if not self.is_configured:
            return ProviderResult(
                accepted=False,
                provider_name=self.name,
                retryable=False,
                error_code="PROVIDER_NOT_CONFIGURED",
                error_detail="Official WhatsApp Cloud API credentials are not configured.",
            )
        if not (provider_template_id or "").strip():
            return ProviderResult(
                accepted=False,
                provider_name=self.name,
                retryable=False,
                error_code="WHATSAPP_TEMPLATE_REQUIRED",
                error_detail="Approved WhatsApp Business template name is required.",
            )

        version = self._settings.whatsapp_api_version.strip() or "v21.0"
        phone_id = self._settings.whatsapp_phone_number_id.strip()
        url = f"https://graph.facebook.com/{version}/{phone_id}/messages"
        lang_code = "ta" if language == "ta" else "en"
        components = []
        if template_vars:
            components.append(
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": str(v)[:100]} for v in template_vars],
                }
            )
        payload = {
            "messaging_product": "whatsapp",
            "to": destination.lstrip("+"),
            "type": "template",
            "template": {
                "name": provider_template_id.strip(),
                "language": {"code": lang_code},
                "components": components,
            },
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self._settings.whatsapp_access_token.strip()}",
        }
        return _post_json(
            provider_name="META_CLOUD",
            url=url,
            payload=payload,
            headers=headers,
            id_keys=("id",),
            nested_whatsapp=True,
        )


def _post_json(
    *,
    provider_name: str,
    url: str,
    payload: dict,
    headers: dict[str, str],
    id_keys: tuple[str, ...],
    nested_whatsapp: bool = False,
) -> ProviderResult:
    if not url.startswith("https://"):
        return ProviderResult(
            accepted=False,
            provider_name=provider_name,
            retryable=False,
            error_code="INSECURE_PROVIDER_URL",
            error_detail="Provider endpoint must use HTTPS.",
        )
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")  # noqa: S310
    start = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            code = resp.status
            raw = resp.read().decode("utf-8", errors="replace")
        latency = int((time.perf_counter() - start) * 1000)
        parsed = json.loads(raw) if raw.strip() else {}
        msg_id: str | None = None
        if nested_whatsapp and isinstance(parsed.get("messages"), list) and parsed["messages"]:
            msg_id = str(parsed["messages"][0].get("id") or "") or None
        if not msg_id:
            for k in id_keys:
                if parsed.get(k):
                    msg_id = str(parsed[k])
                    break
        return ProviderResult(
            accepted=200 <= code < 300,
            provider_name=provider_name,
            provider_message_id=msg_id or f"req-{uuid.uuid4().hex[:16]}",
            http_status=code,
            latency_ms=latency,
            retryable=False if 200 <= code < 300 else code >= 500 or code == 429,
        )
    except urllib.error.HTTPError as exc:
        latency = int((time.perf_counter() - start) * 1000)
        retryable = exc.code in {408, 429} or exc.code >= 500
        return ProviderResult(
            accepted=False,
            provider_name=provider_name,
            http_status=exc.code,
            latency_ms=latency,
            retryable=retryable,
            error_code=f"HTTP_{exc.code}",
            error_detail=scrub_text(f"Provider rejected request with HTTP {exc.code}"),
        )
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        latency = int((time.perf_counter() - start) * 1000)
        return ProviderResult(
            accepted=False,
            provider_name=provider_name,
            latency_ms=latency,
            retryable=True,
            error_code="PROVIDER_NETWORK_ERROR",
            error_detail=scrub_text(type(exc).__name__)[:200],
        )


def verify_provider_webhook_signature(
    *, provider: str, raw_body: bytes, signature: str, settings: Settings
) -> bool:
    """Verify HMAC-SHA256 webhook signature in constant time (never trusts unsigned payloads)."""
    clean = (provider or "").strip().lower()
    if clean == "whatsapp":
        secret = settings.whatsapp_app_secret.strip()
        sig = (signature or "").strip()
        if sig.startswith("sha256="):
            sig = sig[7:]
    elif clean == "sms":
        secret = settings.sms_webhook_secret.strip()
        sig = (signature or "").strip()
    elif clean == "email":
        secret = settings.email_webhook_secret.strip()
        sig = (signature or "").strip()
    else:
        return False

    if not secret or not sig:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def get_channel_provider(channel: str, settings: Settings) -> NotificationChannelProvider:
    ch = channel.upper()
    if ch == "EMAIL":
        return EmailProvider(settings)
    if ch == "SMS":
        return SMSProvider(settings)
    if ch == "WHATSAPP":
        return WhatsAppProvider(settings)
    raise ValueError(f"Unsupported external notification channel: {channel}")
