"""Stripe hosted Checkout, Customer Portal and webhooks, over plain HTTPS (no SDK).
Card details only ever go to Stripe's own pages; this server never sees them."""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any, Callable

import httpx

from .config import Settings

API = "https://api.stripe.com/v1"
TOLERANCE = 300  # seconds a webhook signature stays valid

# Tests swap this for an httpx.Client with a mock transport.
client_factory: Callable[[], httpx.Client] = lambda: httpx.Client(timeout=20)


class BillingError(Exception):
    pass


def _call(s: Settings, method: str, path: str, data: dict[str, Any] | None = None, idem: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {s.stripe_secret_key}"}
    if idem:
        headers["Idempotency-Key"] = idem
    with client_factory() as c:
        r = c.request(method, API + path, data=data, headers=headers)
    if r.status_code >= 400:
        try:
            msg = r.json().get("error", {}).get("message", "")
        except ValueError:
            msg = ""
        raise BillingError(f"Stripe {method} {path} answered {r.status_code}: {msg}")
    return r.json()


def checkout_url(s: Settings, user: dict) -> str:
    data: dict[str, Any] = {
        "mode": "subscription",
        "line_items[0][price]": s.stripe_price_id,
        "line_items[0][quantity]": "1",
        "success_url": f"{s.public_url}/?upgraded=1",
        "cancel_url": f"{s.public_url}/",
        "client_reference_id": str(user["id"]),
        "metadata[user_id]": str(user["id"]),
        "subscription_data[metadata][user_id]": str(user["id"]),
        "allow_promotion_codes": "true",
    }
    if user["stripe_customer"]:
        data["customer"] = user["stripe_customer"]
    else:
        data["customer_email"] = user["email"]
    return _call(s, "POST", "/checkout/sessions", data)["url"]


def portal_url(s: Settings, customer: str) -> str:
    return _call(s, "POST", "/billing_portal/sessions", {"customer": customer, "return_url": f"{s.public_url}/"})["url"]


def cancel_subscription(s: Settings, sub_id: str) -> None:
    try:
        _call(s, "DELETE", f"/subscriptions/{sub_id}")
    except BillingError as e:
        if "404" not in str(e):  # already gone is fine
            raise


def verify_signature(payload: bytes, header: str, secret: str, now: float | None = None) -> bool:
    """Stripe-Signature: t=<unix>,v1=<hex hmac of "t.payload">[,v1=...]"""
    try:
        parts = [p.split("=", 1) for p in header.split(",")]
        ts = int(next(v for k, v in parts if k == "t"))
        sigs = [v for k, v in parts if k == "v1"]
    except (StopIteration, ValueError):
        return False
    if abs((now or time.time()) - ts) > TOLERANCE:
        return False
    want = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(want, v) for v in sigs)


ACTIVE = {"active", "trialing", "past_due"}  # past_due: Stripe is still retrying the card


def plan_change(event: dict) -> tuple[str, dict] | None:
    """Turn a Stripe event into ("advanced"|"free", ids). Returns None for events we ignore."""
    kind, obj = event.get("type"), (event.get("data") or {}).get("object") or {}
    if kind == "checkout.session.completed" and obj.get("mode") == "subscription":
        uid = obj.get("client_reference_id") or (obj.get("metadata") or {}).get("user_id")
        return "advanced", {"user_id": uid, "customer": obj.get("customer"), "subscription": obj.get("subscription")}
    if kind in {"customer.subscription.updated", "customer.subscription.deleted"}:
        status = obj.get("status")
        plan = "advanced" if kind == "customer.subscription.updated" and status in ACTIVE else "free"
        return plan, {"user_id": (obj.get("metadata") or {}).get("user_id"), "customer": obj.get("customer"), "subscription": obj.get("id")}
    return None
