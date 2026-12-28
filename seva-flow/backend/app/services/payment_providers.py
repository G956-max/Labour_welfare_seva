"""Extensible payment gateway provider abstraction (Razorpay / Cashfree / Manual).

No fake credentials or simulated payment charges are implemented. Live gateway calls
remain disabled until real provider keys and webhook secrets are configured.
"""

from __future__ import annotations

import hashlib
import hmac
from abc import ABC, abstractmethod

from app.core.config import Settings


class GatewayNotConfiguredError(RuntimeError):
    """Raised when a payment gateway operation is called without real credentials."""


class PaymentProvider(ABC):
    name: str

    @abstractmethod
    def verify_webhook_signature(self, *, raw_body: bytes, signature: str) -> bool:
        """Verify HMAC webhook signature from the provider in constant time."""


class RazorpayProvider(PaymentProvider):
    name = "RAZORPAY"

    def __init__(self, settings: Settings) -> None:
        self._key_id = settings.razorpay_key_id.strip()
        self._key_secret = settings.razorpay_key_secret.strip()
        self._webhook_secret = settings.razorpay_webhook_secret.strip()

    @property
    def is_configured(self) -> bool:
        return bool(self._key_id and self._key_secret and self._webhook_secret)

    def verify_webhook_signature(self, *, raw_body: bytes, signature: str) -> bool:
        if not self._webhook_secret:
            raise GatewayNotConfiguredError("Razorpay webhook secret is not configured.")
        expected = hmac.new(
            self._webhook_secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, (signature or "").strip())


class CashfreeProvider(PaymentProvider):
    name = "CASHFREE"

    def __init__(self, settings: Settings) -> None:
        self._app_id = settings.cashfree_app_id.strip()
        self._secret_key = settings.cashfree_secret_key.strip()
        self._webhook_secret = settings.cashfree_webhook_secret.strip()

    @property
    def is_configured(self) -> bool:
        return bool(self._app_id and self._secret_key and self._webhook_secret)

    def verify_webhook_signature(self, *, raw_body: bytes, signature: str) -> bool:
        if not self._webhook_secret:
            raise GatewayNotConfiguredError("Cashfree webhook secret is not configured.")
        expected = hmac.new(
            self._webhook_secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, (signature or "").strip())


def get_payment_provider(name: str, settings: Settings) -> PaymentProvider:
    clean = (name or "").strip().lower()
    if clean == "razorpay":
        return RazorpayProvider(settings)
    if clean == "cashfree":
        return CashfreeProvider(settings)
    raise GatewayNotConfiguredError(f"Unsupported or unconfigured payment provider: {name}")
