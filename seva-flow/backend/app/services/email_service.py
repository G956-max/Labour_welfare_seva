"""Real transactional SMTP email delivery (never simulates successful delivery)."""

from __future__ import annotations

import logging
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from html import escape

from app.core.config import Settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EmailDeliveryResult:
    sent: bool
    reason: str


class EmailService:
    """Delivers verification and password-reset emails via configured SMTP TLS."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def is_configured(self) -> bool:
        return (
            self._settings.email_provider == "smtp"
            and bool(self._settings.smtp_host.strip())
            and bool(self._settings.smtp_from_email.strip())
        )

    def _send(
        self,
        *,
        to_email: str,
        subject: str,
        text_body: str,
        html_body: str,
    ) -> EmailDeliveryResult:
        if not self.is_configured:
            logger.warning(
                "Email delivery skipped: SMTP provider is not configured",
                extra={"email_provider": self._settings.email_provider},
            )
            return EmailDeliveryResult(sent=False, reason="provider_not_configured")

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = f"{self._settings.smtp_from_name} <{self._settings.smtp_from_email}>"
        msg["To"] = to_email
        msg.set_content(text_body)
        msg.add_alternative(html_body, subtype="html")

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
            logger.info("Transactional email dispatched", extra={"subject_tag": subject[:40]})
            return EmailDeliveryResult(sent=True, reason="sent")
        except (smtplib.SMTPException, OSError) as exc:
            logger.error(
                "Transactional email delivery failed",
                extra={"error_type": type(exc).__name__},
            )
            return EmailDeliveryResult(sent=False, reason="smtp_delivery_failed")

    def send_verification_email(
        self, *, to_email: str, full_name: str, token: str
    ) -> EmailDeliveryResult:
        link = f"{self._settings.app_public_url.rstrip('/')}/verify-email?token={token}"
        hours = self._settings.email_verification_expire_hours
        text = (
            f"Hello {full_name},\n\n"
            f"Please verify your SevaFlow email address using the link below "
            f"(valid for {hours} hours):\n{link}\n\n"
            f"If you did not create this account, please ignore this email.\n"
        )
        html = (
            f"<p>Hello {escape(full_name)},</p>"
            f"<p>Please verify your SevaFlow email address "
            f"(valid for {hours} hours):</p>"
            f'<p><a href="{escape(link)}">Verify Email Address</a></p>'
            f"<p>If you did not create this account, please ignore this email.</p>"
        )
        return self._send(
            to_email=to_email,
            subject="Verify your SevaFlow email address",
            text_body=text,
            html_body=html,
        )

    def send_password_reset_email(
        self, *, to_email: str, full_name: str, token: str
    ) -> EmailDeliveryResult:
        link = f"{self._settings.app_public_url.rstrip('/')}/reset-password?token={token}"
        minutes = self._settings.password_reset_expire_minutes
        text = (
            f"Hello {full_name},\n\n"
            f"A password reset was requested for your SevaFlow account. "
            f"Use the link below within {minutes} minutes:\n{link}\n\n"
            f"If you did not request this reset, you can safely ignore this message.\n"
        )
        html = (
            f"<p>Hello {escape(full_name)},</p>"
            f"<p>A password reset was requested for your SevaFlow account. "
            f"Use this link within {minutes} minutes:</p>"
            f'<p><a href="{escape(link)}">Reset Password</a></p>'
            f"<p>If you did not request this reset, you can safely ignore this message.</p>"
        )
        return self._send(
            to_email=to_email,
            subject="Reset your SevaFlow password",
            text_body=text,
            html_body=html,
        )

    def send_centre_invitation_email(
        self,
        *,
        to_email: str,
        centre_name: str,
        role_code: str,
        token: str,
    ) -> EmailDeliveryResult:
        link = f"{self._settings.app_public_url.rstrip('/')}/invitations/accept?token={token}"
        hours = self._settings.centre_invitation_expire_hours
        text = (
            f"You have been invited to join {centre_name} on SevaFlow as {role_code}.\n\n"
            f"Accept your invitation within {hours} hours:\n{link}\n\n"
            f"If you were not expecting this invitation, you can ignore this message.\n"
        )
        html = (
            f"<p>You have been invited to join <strong>{escape(centre_name)}</strong> "
            f"on SevaFlow as <strong>{escape(role_code)}</strong>.</p>"
            f'<p><a href="{escape(link)}">Accept Invitation</a> '
            f"(expires in {hours} hours).</p>"
            f"<p>If you were not expecting this invitation, you can ignore this message.</p>"
        )
        return self._send(
            to_email=to_email,
            subject=f"Invitation to join {centre_name} on SevaFlow",
            text_body=text,
            html_body=html,
        )
