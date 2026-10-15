"""Provider webhooks → revenue events (issue #24, PRD §5.4).

Each mapped event carries a DETERMINISTIC uuid5 derived from the provider
event id: redeliveries produce the same event_id and the at-least-once
ClickHouse dedup absorbs them — webhook idempotence for free, by design.
Paid invoices record received revenue. Subscription lifecycle events record
monthly-normalized state, separately from cash. Timestamps are provider
business timestamps so duplicate invoice notifications share the entire
ClickHouse replacement key.
"""

import hashlib
import hmac
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

_NAMESPACE = uuid.UUID("6ba7b812-9dad-11d1-80b4-00c04fd430c8")  # uuid5 OID ns


@dataclass(frozen=True)
class RevenueEvent:
    event_id: uuid.UUID
    name: str
    amount: float  # currency units, signed (churn < 0)
    props: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime | None = None


def verify_stripe_signature(
    payload: bytes, header: str, secret: str, *, tolerance_s: int = 300
) -> bool:
    if not secret.strip():
        return False
    parts = dict(item.split("=", 1) for item in header.split(",") if "=" in item)
    timestamp, signature = parts.get("t"), parts.get("v1")
    if not timestamp or not signature:
        return False
    try:
        if abs(time.time() - int(timestamp)) > tolerance_s:
            return False
    except ValueError:
        return False
    expected = hmac.new(
        secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def verify_lemonsqueezy_signature(payload: bytes, signature: str, secret: str) -> bool:
    if not secret.strip():
        return False
    expected = hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


# Currency amounts are normalized using the provider currency exponent.
_ZERO_DECIMAL = {
    "bif",
    "clp",
    "djf",
    "gnf",
    "jpy",
    "kmf",
    "krw",
    "mga",
    "pyg",
    "rwf",
    "ugx",
    "vnd",
    "vuv",
    "xaf",
    "xof",
    "xpf",
}
_THREE_DECIMAL = {"bhd", "jod", "kwd", "omr", "tnd"}


def _units(amount: Any, currency: str) -> Decimal:
    exponent = 0 if currency in _ZERO_DECIMAL else 3 if currency in _THREE_DECIMAL else 2
    try:
        value = Decimal(str(amount or 0)) / Decimal(10**exponent)
    except InvalidOperation as exc:
        raise ValueError("invalid amount") from exc
    if not value.is_finite():
        raise ValueError("non-finite amount")
    return value


def _event(
    provider: str,
    identity: str,
    name: str,
    amount: Decimal,
    currency: str,
    timestamp: datetime,
    subscription: str = "",
    terminal: bool = False,
) -> RevenueEvent:
    if not identity or not currency:
        raise ValueError("provider event identity and currency are required")
    return RevenueEvent(
        event_id=uuid.uuid5(_NAMESPACE, f"{provider}:{identity}"),
        name=name,
        amount=float(amount),
        timestamp=timestamp,
        props={
            "provider": provider,
            "currency": currency,
            "subscription": subscription,
            "accounting_version": 2,
            "terminal": terminal,
        },
    )


def map_stripe_event(payload: dict[str, Any]) -> RevenueEvent | None:
    kind = payload.get("type", "")
    if kind not in {
        "invoice.paid",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    }:
        return None  # trial warnings are not income or MRR changes
    obj = (payload.get("data") or {}).get("object") or {}
    timestamp = datetime.fromtimestamp(int(payload["created"]), tz=UTC)
    if kind == "invoice.paid":
        paid_at = (obj.get("status_transitions") or {}).get("paid_at") or obj["created"]
        timestamp = datetime.fromtimestamp(int(paid_at), tz=UTC)
        currency = str(obj["currency"]).lower()
        # Invoice identity also deduplicates multiple paid notifications.
        return _event(
            "stripe",
            "invoice:" + str(obj["id"]),
            "revenue_payment",
            _units(obj["amount_paid"], currency),
            currency,
            timestamp,
        )
    items = (obj.get("items") or {}).get("data") or [
        {"price": obj.get("plan") or {}, "quantity": obj.get("quantity", 1)}
    ]
    currencies = {
        str((item.get("price") or item.get("plan") or {}).get("currency", "")).lower()
        for item in items
    }
    if len(currencies) != 1 or "" in currencies:
        raise ValueError("subscription needs one known currency")
    currency = currencies.pop()
    amount = Decimal(0)
    active = kind != "customer.subscription.deleted" and obj.get("status") in {"active", "past_due"}
    if active:
        for item in items:
            price = item.get("price") or item.get("plan") or {}
            recurring = price.get("recurring") or price
            interval = recurring.get("interval")
            count = Decimal(str(recurring.get("interval_count", 1)))
            factors = {
                "month": Decimal(1),
                "year": Decimal(1) / 12,
                "week": Decimal(52) / 12,
                "day": Decimal(365) / 12,
            }
            if interval not in factors or count <= 0 or price.get("billing_scheme") == "tiered":
                raise ValueError("unsupported recurring price; refusing an estimated MRR")
            unit = price.get("unit_amount_decimal", price.get("unit_amount", price.get("amount")))
            if unit is None:
                raise ValueError("recurring price amount is missing")
            amount += (
                _units(unit, currency)
                * Decimal(str(item.get("quantity", 1)))
                * factors[interval]
                / count
            )
    return _event(
        "stripe",
        str(payload["id"]),
        "mrr_snapshot",
        amount,
        currency,
        timestamp,
        str(obj["id"]),
        terminal=kind == "customer.subscription.deleted",
    )


def map_lemonsqueezy_event(payload: dict[str, Any]) -> RevenueEvent | None:
    meta = payload.get("meta") or {}
    kind = meta.get("event_name")
    data = payload.get("data") or {}
    obj = data.get("attributes") or {}
    # Subscription lifecycle notices are not payments. Recurring payments
    # use the invoice resource, one-off purchases the order resource.
    if kind not in {"subscription_payment_success", "order_created"}:
        return None
    if kind == "subscription_payment_success":
        reason = obj.get("billing_reason")
        if reason == "initial":
            return None  # initial subscription payment is already the order
        if reason not in {"renewal", "updated"}:
            raise ValueError("subscription invoice billing_reason is required")
    timestamp = datetime.fromisoformat(str(obj["created_at"]).replace("Z", "+00:00"))
    currency = str(obj["currency"]).lower()
    return _event(
        "lemonsqueezy",
        f"{data['type']}:{data['id']}",
        "revenue_payment",
        _units(obj["total"], currency),
        currency,
        timestamp,
    )
