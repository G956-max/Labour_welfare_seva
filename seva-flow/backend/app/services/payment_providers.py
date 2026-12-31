"""Extensible payment gateway provider abstraction (Razorpay / Cashfree / Manual).

No fake credentials or simulated payment charges are implemented. Live gateway calls
use official REST APIs via httpx and remain disabled until real provider keys and webhook
secrets are configured.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any

import httpx

from app.core.config import Settings


class GatewayNotConfiguredError(RuntimeError):
    """Raised when a payment gateway operation is called without real credentials."""


class PaymentProvider(ABC):
    name: str

    @abstractmethod
    def verify_webhook_signature(
        self, *, raw_body: bytes, signature: str, timestamp: str = ""
    ) -> bool:
        """Verify HMAC webhook signature from the provider in constant time."""

    @abstractmethod
    def create_order(
        self, *, amount_inr: Decimal, receipt: str, notes: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Create a payment order via the official gateway API."""

    @abstractmethod
    def fetch_payment_status(self, *, provider_payment_id: str) -> dict[str, Any]:
        """Fetch authoritative payment status directly from the gateway API."""


class RazorpayProvider(PaymentProvider):
    name = "RAZORPAY"
    _BASE_URL = "https://api.razorpay.com/v1"

    def __init__(self, settings: Settings) -> None:
        self._key_id = settings.razorpay_key_id.strip()
        self._key_secret = settings.razorpay_key_secret.strip()
        self._webhook_secret = settings.razorpay_webhook_secret.strip()

    @property
    def is_configured(self) -> bool:
        return bool(self._key_id and self._key_secret and self._webhook_secret)

    def verify_webhook_signature(
        self, *, raw_body: bytes, signature: str, timestamp: str = ""
    ) -> bool:
        _ = timestamp
        if not self._webhook_secret:
            raise GatewayNotConfiguredError("Razorpay webhook secret is not configured.")
        expected = hmac.new(
            self._webhook_secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, (signature or "").strip())

    def create_order(
        self, *, amount_inr: Decimal, receipt: str, notes: dict[str, str] | None = None
    ) -> dict[str, Any]:
        if not (self._key_id and self._key_secret):
            raise GatewayNotConfiguredError("Razorpay API credentials are not configured.")
        amount_paise = int((amount_inr * Decimal("100")).to_integral_value())
        if amount_paise <= 0:
            raise ValueError("Order amount must be positive.")
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                f"{self._BASE_URL}/orders",
                auth=(self._key_id, self._key_secret),
                json={
                    "amount": amount_paise,
                    "currency": "INR",
                    "receipt": receipt[:40],
                    "notes": notes or {},
                },
            )
            resp.raise_for_status()
            return dict(resp.json())

    def fetch_payment_status(self, *, provider_payment_id: str) -> dict[str, Any]:
        if not (self._key_id and self._key_secret):
            raise GatewayNotConfiguredError("Razorpay API credentials are not configured.")
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                f"{self._BASE_URL}/payments/{provider_payment_id}",
                auth=(self._key_id, self._key_secret),
            )
            resp.raise_for_status()
            return dict(resp.json())


class CashfreeProvider(PaymentProvider):
    name = "CASHFREE"
    _BASE_URL = "https://api.cashfree.com/pg"

    def __init__(self, settings: Settings) -> None:
        self._app_id = settings.cashfree_app_id.strip()
        self._secret_key = settings.cashfree_secret_key.strip()
        self._webhook_secret = settings.cashfree_webhook_secret.strip()

    @property
    def is_configured(self) -> bool:
        return bool(self._app_id and self._secret_key and self._webhook_secret)

    def _headers(self) -> dict[str, str]:
        return {
            "x-client-id": self._app_id,
            "x-client-secret": self._secret_key,
            "x-api-version": "2023-08-01",
            "Content-Type": "application/json",
        }

    def verify_webhook_signature(
        self, *, raw_body: bytes, signature: str, timestamp: str = ""
    ) -> bool:
        if not self._webhook_secret:
            raise GatewayNotConfiguredError("Cashfree webhook secret is not configured.")
        if timestamp:
            # Official Cashfree PG webhook signature: base64(HMAC-SHA256(timestamp + raw_body)).
            signed = timestamp.encode("utf-8") + raw_body
            expected_b64 = base64.b64encode(
                hmac.new(self._webhook_secret.encode("utf-8"), signed, hashlib.sha256).digest()
            ).decode("ascii")
            if hmac.compare_digest(expected_b64, (signature or "").strip()):
                return True
        expected_hex = hmac.new(
            self._webhook_secret.encode("utf-8"), raw_body, hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected_hex, (signature or "").strip())

    def create_order(
        self, *, amount_inr: Decimal, receipt: str, notes: dict[str, str] | None = None
    ) -> dict[str, Any]:
        if not (self._app_id and self._secret_key):
            raise GatewayNotConfiguredError("Cashfree API credentials are not configured.")
        if amount_inr <= Decimal("0.00"):
            raise ValueError("Order amount must be positive.")
        customer_id = (notes or {}).get("customer_id", receipt)[:45]
        customer_phone = (notes or {}).get("customer_phone", "")
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                f"{self._BASE_URL}/orders",
                headers=self._headers(),
                json={
                    "order_id": receipt[:45],
                    "order_amount": float(amount_inr),
                    "order_currency": "INR",
                    "customer_details": {
                        "customer_id": customer_id,
                        "customer_phone": customer_phone,
                    },
                },
            )
            resp.raise_for_status()
            return dict(resp.json())

    def fetch_payment_status(self, *, provider_payment_id: str) -> dict[str, Any]:
        if not (self._app_id and self._secret_key):
            raise GatewayNotConfiguredError("Cashfree API credentials are not configured.")
        with httpx.Client(timeout=15.0) as client:
            resp = client.get(
                f"{self._BASE_URL}/orders/{provider_payment_id}/payments",
                headers=self._headers(),
            )
            resp.raise_for_status()
            return {"payments": resp.json()}


def get_payment_provider(name: str, settings: Settings) -> PaymentProvider:
    clean = (name or "").strip().lower()
    if clean == "razorpay":
        return RazorpayProvider(settings)
    if clean == "cashfree":
        return CashfreeProvider(settings)
    raise GatewayNotConfiguredError(f"Unsupported or unconfigured payment provider: {name}")
