"""Apify Actor entry point for Product Price, Stock & Offer Extractor."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from apify import Actor, Event

from .fetcher import SafeAsyncFetcher
from .parsers import parse_html_product, parse_shopify_product_dict
from .security import (
    SSRFBlockedError,
    canonical_domain,
    extract_shopify_product_handle,
    normalize_input_url,
    sanitize_store_name,
)
from .tracker import build_baseline_snapshot, compute_change, make_baseline_key

PPE_EVENT_NAME = "product-extracted"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _base_record(url: str, domain: str, fetched_at: str, elapsed_ms: int) -> dict[str, Any]:
    return {
        "url": url,
        "finalUrl": url,
        "domain": domain,
        "status": "failed",
        "billable": False,
        "httpStatus": None,
        "error": None,
        "fetchedAt": fetched_at,
        "elapsedMs": elapsed_ms,
        "sourceParser": None,
        "confidence": "none",
        "title": None,
        "brand": None,
        "description": None,
        "sku": None,
        "gtin": None,
        "mpn": None,
        "category": None,
        "canonicalUrl": None,
        "imageUrl": None,
        "images": [],
        "price": None,
        "compareAtPrice": None,
        "lowPrice": None,
        "highPrice": None,
        "discountPct": None,
        "currency": None,
        "availability": None,
        "inStock": None,
        "ratingValue": None,
        "reviewCount": None,
        "variantCount": 0,
        "variants": [],
        "previousPrice": None,
        "priceChange": None,
        "priceChangePct": None,
        "previousInStock": None,
        "stockChanged": False,
        "changeStatus": "not_tracked",
        "lastCheckedAt": None,
        "rawJsonLd": None,
    }


async def discover_shopify_products(
    fetcher: SafeAsyncFetcher,
    raw_domain: str,
    max_products: int,
    include_variants: bool,
    respect_robots: bool,
) -> list[dict[str, Any]]:
    """Fetch public Shopify /products.json pages and return normalized records."""
    normalized = normalize_input_url(raw_domain)
    parsed = urlparse(normalized)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    domain = canonical_domain(origin)
    items: list[dict[str, Any]] = []
    page = 1

    while len(items) < max_products and page <= 10:
        t0 = time.monotonic()
        limit = min(250, max_products - len(items))
        feed_url = f"{origin}/products.json?limit={limit}&page={page}"
        if respect_robots and not await fetcher.is_allowed_by_robots(feed_url):
            Actor.log.info("Skipping Shopify feed blocked by robots.txt: %s", feed_url)
            break

        res = await fetcher.fetch(feed_url)
        if res.status_code != 200 or not res.text:
            Actor.log.warning("Shopify feed unavailable (%s) for %s: %s", res.status_code, origin, res.error)
            break

        try:
            payload = json.loads(res.text)
        except json.JSONDecodeError:
            Actor.log.warning("Non-JSON response from %s", feed_url)
            break

        products = payload.get("products") if isinstance(payload, dict) else None
        if not products:
            break

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        fetched_at = utc_now_iso()
        for prod in products:
            if len(items) >= max_products:
                break
            handle = prod.get("handle")
            prod_url = f"{origin}/products/{handle}" if handle else origin
            parsed_prod = parse_shopify_product_dict(
                prod,
                product_url=prod_url,
                default_currency=None,
                include_variants=include_variants,
            )
            record = _base_record(prod_url, domain, fetched_at, elapsed_ms)
            record.update(parsed_prod)
            record["finalUrl"] = prod_url
            record["httpStatus"] = res.status_code
            record["status"] = "ok" if record["confidence"] in ("high", "medium") else "low_confidence"
            record["billable"] = record["status"] == "ok"
            items.append(record)

        if len(products) < limit:
            break
        page += 1

    return items


async def process_product_url(
    fetcher: SafeAsyncFetcher,
    raw_url: str,
    include_variants: bool,
    include_raw_json_ld: bool,
    respect_robots: bool,
) -> dict[str, Any]:
    """Fetch and parse a single product page URL with Shopify JSON + HTML cascade."""
    t0 = time.monotonic()
    fetched_at = utc_now_iso()
    try:
        url = normalize_input_url(raw_url)
    except (SSRFBlockedError, ValueError) as exc:
        rec = _base_record(str(raw_url), "", fetched_at, int((time.monotonic() - t0) * 1000))
        rec["error"] = str(exc)
        return rec

    domain = canonical_domain(url)
    if respect_robots and not await fetcher.is_allowed_by_robots(url):
        rec = _base_record(url, domain, fetched_at, int((time.monotonic() - t0) * 1000))
        rec["status"] = "blocked_by_robots"
        rec["error"] = "Disallowed by robots.txt"
        return rec

    # Try HTML page first (gives JSON-LD currency + ratings + canonical + OpenGraph)
    res = await fetcher.fetch(url)
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    rec = _base_record(url, domain, fetched_at, elapsed_ms)
    rec["finalUrl"] = res.final_url
    rec["httpStatus"] = res.status_code

    parsed_record = None
    raw_ld = None
    if res.status_code == 200 and res.text:
        parsed_record, raw_ld = parse_html_product(
            res.text,
            page_url=res.final_url,
            include_variants=include_variants,
            include_raw_json_ld=include_raw_json_ld,
        )

    # Shopify /products/<handle>.json fallback or variant enrichment
    handle = extract_shopify_product_handle(res.final_url or url)
    if handle and (parsed_record is None or parsed_record.get("variantCount", 0) == 0):
        parsed_u = urlparse(res.final_url or url)
        shop_url = f"{parsed_u.scheme}://{parsed_u.netloc}/products/{handle}.json"
        if not respect_robots or await fetcher.is_allowed_by_robots(shop_url):
            s_res = await fetcher.fetch(shop_url)
            if s_res.status_code == 200 and s_res.text:
                try:
                    data = json.loads(s_res.text)
                    prod = data.get("product") if isinstance(data, dict) else None
                    if isinstance(prod, dict):
                        currency_hint = parsed_record.get("currency") if parsed_record else None
                        s_parsed = parse_shopify_product_dict(
                            prod,
                            product_url=res.final_url or url,
                            default_currency=currency_hint,
                            include_variants=include_variants,
                        )
                        if parsed_record is None:
                            parsed_record = s_parsed
                        else:
                            # Keep richer rating/currency from JSON-LD while adding Shopify variants & compareAtPrice
                            for k in ("compareAtPrice", "discountPct", "variants", "variantCount", "sku", "inStock", "availability"):
                                if s_parsed.get(k) not in (None, [], 0):
                                    parsed_record[k] = s_parsed[k]
                except json.JSONDecodeError:
                    pass

    rec["elapsedMs"] = int((time.monotonic() - t0) * 1000)

    if parsed_record is None:
        if res.error:
            rec["status"] = "failed"
            rec["error"] = res.error
        else:
            rec["status"] = "no_product_found"
            rec["error"] = "No Product JSON-LD, Shopify JSON, Microdata, or OpenGraph product metadata found"
        return rec

    rec.update(parsed_record)
    rec["rawJsonLd"] = raw_ld
    if rec["confidence"] in ("high", "medium"):
        rec["status"] = "ok"
        rec["billable"] = True
    else:
        rec["status"] = "low_confidence"
        rec["billable"] = False
        rec["error"] = "Extracted metadata too sparse for billing"
    return rec


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}

        product_urls: list[str] = [u for u in (actor_input.get("productUrls") or []) if isinstance(u, str) and u.strip()]
        store_domains: list[str] = [d for d in (actor_input.get("storeDomains") or []) if isinstance(d, str) and d.strip()]
        max_products_per_store = int(actor_input.get("maxProductsPerStore") or 50)
        enable_tracking = bool(actor_input.get("enableChangeTracking", True))
        baseline_store_name = sanitize_store_name(actor_input.get("baselineStoreName"))
        include_variants = bool(actor_input.get("includeVariants", True))
        include_raw_json_ld = bool(actor_input.get("includeRawJsonLd", False))
        include_unbilled = bool(actor_input.get("includeUnbilledRecords", False))
        max_concurrency = max(1, min(20, int(actor_input.get("maxConcurrency") or 5)))
        timeout_seconds = max(5, min(60, int(actor_input.get("timeoutSeconds") or 15)))
        max_retries = max(0, min(4, int(actor_input.get("maxRetries") if actor_input.get("maxRetries") is not None else 2)))
        respect_robots = bool(actor_input.get("respectRobotsTxt", True))

        if not product_urls and not store_domains:
            await Actor.fail(status_message="Provide at least one URL in productUrls or one domain in storeDomains.")
            return

        # Optional Apify Proxy configuration
        proxy_url: str | None = None
        proxy_input = actor_input.get("proxyConfiguration")
        if isinstance(proxy_input, dict) and proxy_input.get("useApifyProxy"):
            proxy_cfg = await Actor.create_proxy_configuration(actor_proxy_input=proxy_input)
            if proxy_cfg:
                proxy_url = await proxy_cfg.new_url()

        baseline_store = await Actor.open_key_value_store(name=baseline_store_name) if enable_tracking else None

        abort_state = {"aborting": False, "limit_reached": False}

        async def on_aborting(event_data: Any = None) -> None:
            abort_state["aborting"] = True
            Actor.log.warning("Abort signal received; finishing gracefully without billing unpushed records.")

        Actor.on(Event.ABORTING, on_aborting)

        summary: dict[str, Any] = {
            "startedAt": utc_now_iso(),
            "finishedAt": None,
            "inputProductUrls": len(product_urls),
            "inputStoreDomains": len(store_domains),
            "processed": 0,
            "extractedOk": 0,
            "billedEvents": 0,
            "skippedUnbilled": 0,
            "priceDrops": 0,
            "priceIncreases": 0,
            "stockChanges": 0,
            "newProducts": 0,
            "limitReached": False,
        }

        async def finalize_and_emit(record: dict[str, Any]) -> None:
            if abort_state["aborting"] or abort_state["limit_reached"]:
                return

            summary["processed"] += 1
            if record["status"] == "ok":
                if enable_tracking and baseline_store is not None:
                    b_key = make_baseline_key(record["finalUrl"] or record["url"])
                    previous = await baseline_store.get_value(b_key)
                    diff = compute_change(
                        current_price=record["price"],
                        current_in_stock=record["inStock"],
                        current_currency=record["currency"],
                        fetched_at=record["fetchedAt"],
                        previous=previous if isinstance(previous, dict) else None,
                        enabled=True,
                    )
                    record.update(diff)
                    await baseline_store.set_value(
                        b_key,
                        build_baseline_snapshot(
                            url=record["finalUrl"] or record["url"],
                            price=record["price"],
                            in_stock=record["inStock"],
                            currency=record["currency"],
                            checked_at=record["fetchedAt"],
                        ),
                    )
                    st = diff["changeStatus"]
                    if st == "new":
                        summary["newProducts"] += 1
                    elif st == "price_dropped":
                        summary["priceDrops"] += 1
                    elif st == "price_increased":
                        summary["priceIncreases"] += 1
                    elif st in ("back_in_stock", "out_of_stock", "price_and_stock_changed"):
                        summary["stockChanges"] += 1

                await Actor.push_data(record)
                summary["extractedOk"] += 1

                # Charge ONLY after data is persisted in default dataset
                idem_key = make_baseline_key(record["finalUrl"] or record["url"])
                charge_res = await Actor.charge(event_name=PPE_EVENT_NAME, count=1, idempotency_key=idem_key)
                if charge_res is not None:
                    summary["billedEvents"] += getattr(charge_res, "charged_count", 0) or 0
                    if getattr(charge_res, "event_charge_limit_reached", False):
                        abort_state["limit_reached"] = True
                        summary["limitReached"] = True
                        Actor.log.info("User spending limit reached; stopping run cleanly.")
            else:
                summary["skippedUnbilled"] += 1
                if include_unbilled:
                    await Actor.push_data(record)

        sem = asyncio.Semaphore(max_concurrency)

        async with SafeAsyncFetcher(
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            proxy_url=proxy_url,
            resolve_dns=True,
        ) as fetcher:
            # 1. Process direct product URLs concurrently
            async def run_one_url(u: str) -> None:
                async with sem:
                    if abort_state["aborting"] or abort_state["limit_reached"]:
                        return
                    rec = await process_product_url(
                        fetcher=fetcher,
                        raw_url=u,
                        include_variants=include_variants,
                        include_raw_json_ld=include_raw_json_ld,
                        respect_robots=respect_robots,
                    )
                    await finalize_and_emit(rec)

            await asyncio.gather(*(run_one_url(u) for u in product_urls))

            # 2. Process Shopify storefront auto-discovery domains
            for dom in store_domains:
                if abort_state["aborting"] or abort_state["limit_reached"]:
                    break
                discovered = await discover_shopify_products(
                    fetcher=fetcher,
                    raw_domain=dom,
                    max_products=max_products_per_store,
                    include_variants=include_variants,
                    respect_robots=respect_robots,
                )
                for rec in discovered:
                    if abort_state["aborting"] or abort_state["limit_reached"]:
                        break
                    await finalize_and_emit(rec)

        summary["finishedAt"] = utc_now_iso()
        await Actor.set_value("RUN_SUMMARY", summary)
        Actor.log.info("Completed run summary: %s", json.dumps(summary))
