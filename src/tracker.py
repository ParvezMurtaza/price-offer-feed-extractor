"""Price and stock change-detection utilities for scheduled monitoring runs."""

from __future__ import annotations

import hashlib
from typing import Any

from .security import canonical_product_key_url


def make_baseline_key(url: str) -> str:
    """Create a deterministic Apify Key-Value Store key (max 63 chars, safe charset)."""
    normalized = canonical_product_key_url(url)
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]
    return f"prod-{digest}"


def compute_change(
    current_price: float | None,
    current_in_stock: bool | None,
    current_currency: str | None,
    fetched_at: str,
    previous: dict[str, Any] | None,
    enabled: bool = True,
) -> dict[str, Any]:
    """Compare current price/stock against previous baseline snapshot."""
    if not enabled:
        return {
            "previousPrice": None,
            "priceChange": None,
            "priceChangePct": None,
            "previousInStock": None,
            "stockChanged": False,
            "changeStatus": "not_tracked",
            "lastCheckedAt": None,
        }

    if not previous:
        return {
            "previousPrice": None,
            "priceChange": None,
            "priceChangePct": None,
            "previousInStock": None,
            "stockChanged": False,
            "changeStatus": "new",
            "lastCheckedAt": None,
        }

    prev_price = previous.get("price")
    prev_stock = previous.get("inStock")
    prev_currency = previous.get("currency")
    last_checked = previous.get("checkedAt")

    price_change: float | None = None
    price_change_pct: float | None = None
    price_changed = False
    same_currency = (not current_currency or not prev_currency or current_currency == prev_currency)

    if same_currency and current_price is not None and prev_price is not None:
        diff = round(float(current_price) - float(prev_price), 2)
        if abs(diff) >= 0.01:
            price_change = diff
            price_changed = True
            if prev_price > 0:
                price_change_pct = round((diff / float(prev_price)) * 100.0, 2)
        else:
            price_change = 0.0
            price_change_pct = 0.0

    stock_changed = (
        current_in_stock is not None
        and prev_stock is not None
        and bool(current_in_stock) != bool(prev_stock)
    )

    if price_changed and stock_changed:
        status = "price_and_stock_changed"
    elif stock_changed:
        status = "back_in_stock" if current_in_stock else "out_of_stock"
    elif price_changed and price_change is not None:
        status = "price_dropped" if price_change < 0 else "price_increased"
    else:
        status = "unchanged"

    return {
        "previousPrice": prev_price,
        "priceChange": price_change,
        "priceChangePct": price_change_pct,
        "previousInStock": prev_stock,
        "stockChanged": stock_changed,
        "changeStatus": status,
        "lastCheckedAt": last_checked,
    }


def build_baseline_snapshot(
    url: str,
    price: float | None,
    in_stock: bool | None,
    currency: str | None,
    checked_at: str,
) -> dict[str, Any]:
    return {
        "url": canonical_product_key_url(url),
        "price": price,
        "inStock": in_stock,
        "currency": currency,
        "checkedAt": checked_at,
    }
