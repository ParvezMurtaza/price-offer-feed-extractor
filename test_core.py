"""Offline unit tests for parsers, SSRF guards, price-diff tracker, and dataset schema."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from jsonschema import validate

from src.parsers import (
    compute_discount_pct,
    parse_html_product,
    parse_price,
    parse_shopify_product_dict,
)
from src.security import (
    SSRFBlockedError,
    assert_public_url,
    canonical_product_key_url,
    extract_shopify_product_handle,
    is_public_ip,
    sanitize_store_name,
)
from src.tracker import build_baseline_snapshot, compute_change, make_baseline_key

DATASET_SCHEMA_PATH = Path(__file__).resolve().parent.parent / ".actor" / "dataset_schema.json"


def _wrap_for_schema(parsed: dict, url: str = "https://example.com/products/test") -> dict:
    base = {
        "url": url,
        "finalUrl": url,
        "domain": "example.com",
        "status": "ok" if parsed["confidence"] in ("high", "medium") else "low_confidence",
        "billable": parsed["confidence"] in ("high", "medium"),
        "httpStatus": 200,
        "error": None,
        "fetchedAt": "2026-12-25T06:00:00+00:00",
        "elapsedMs": 142,
        "previousPrice": None,
        "priceChange": None,
        "priceChangePct": None,
        "previousInStock": None,
        "stockChanged": False,
        "changeStatus": "new",
        "lastCheckedAt": None,
        "rawJsonLd": None,
    }
    base.update(parsed)
    return base


class TestSecurity(unittest.TestCase):
    def test_ssrf_blocks_private_and_metadata_ips(self):
        for bad in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.5", "169.254.169.254", "::1"):
            self.assertFalse(is_public_ip(bad), f"Expected blocked IP: {bad}")
        self.assertTrue(is_public_ip("93.184.216.34"))

    def test_ssrf_blocks_localhost_and_bad_schemes(self):
        for bad_url in (
            "http://localhost/admin",
            "http://169.254.169.254/latest/meta-data/",
            "file:///etc/passwd",
            "http://user:pass@example.com/item",
            "http://127.0.0.1:8080/x",
        ):
            with self.assertRaises(SSRFBlockedError):
                assert_public_url(bad_url, resolve_dns=False)

    def test_canonical_url_strips_tracking(self):
        u1 = "https://Shop.Example.com/products/shoe/?utm_source=ig&fbclid=abc#reviews"
        u2 = "https://shop.example.com/products/shoe"
        self.assertEqual(canonical_product_key_url(u1), canonical_product_key_url(u2))

    def test_shopify_handle_extraction(self):
        self.assertEqual(
            extract_shopify_product_handle("https://allbirds.com/products/wool-runner.json?v=1"),
            "wool-runner",
        )
        self.assertIsNone(extract_shopify_product_handle("https://example.com/collections/all"))

    def test_store_name_sanitization(self):
        self.assertEqual(sanitize_store_name("my-store-1"), "my-store-1")
        self.assertEqual(sanitize_store_name("bad store!"), "price-offer-baselines")


class TestParsers(unittest.TestCase):
    def setUp(self):
        schema_doc = json.loads(DATASET_SCHEMA_PATH.read_text(encoding="utf-8"))
        self.item_schema = schema_doc["fields"]

    def test_price_locale_parsing(self):
        self.assertEqual(parse_price("$1,299.50"), 1299.50)
        self.assertEqual(parse_price("€ 49,90"), 49.90)
        self.assertEqual(parse_price("₹2,499"), 2499.00)
        self.assertEqual(parse_price("1.299,00"), 1299.00)
        self.assertIsNone(parse_price("Free"))

    def test_discount_pct(self):
        self.assertEqual(compute_discount_pct(75.0, 100.0), 25.0)
        self.assertIsNone(compute_discount_pct(100.0, 100.0))

    def test_json_ld_product_graph_and_schema_validation(self):
        html = """
        <html>
          <head>
            <link rel="canonical" href="https://shop.example.com/products/canvas-tote" />
            <script type="application/ld+json">
            {
              "@context": "https://schema.org",
              "@graph": [
                {
                  "@type": "Product",
                  "name": "Canvas Utility Tote",
                  "description": "<p>Heavyweight organic cotton tote bag.</p>",
                  "sku": "TOTE-001",
                  "gtin13": "0123456789012",
                  "brand": {"@type": "Brand", "name": "NordBag"},
                  "image": ["https://cdn.example.com/tote-1.jpg"],
                  "aggregateRating": {"@type": "AggregateRating", "ratingValue": "4.8", "reviewCount": "142"},
                  "offers": {
                    "@type": "Offer",
                    "price": "59.99",
                    "priceCurrency": "usd",
                    "availability": "https://schema.org/InStock",
                    "priceSpecification": {
                      "@type": "UnitPriceSpecification",
                      "priceType": "https://schema.org/StrikethroughPrice",
                      "price": "79.99"
                    }
                  }
                }
              ]
            }
            </script>
          </head>
          <body><h1>Canvas Utility Tote</h1></body>
        </html>
        """
        rec, raw_ld = parse_html_product(html, "https://shop.example.com/products/canvas-tote", include_raw_json_ld=True)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["sourceParser"], "json_ld")
        self.assertEqual(rec["confidence"], "high")
        self.assertEqual(rec["price"], 59.99)
        self.assertEqual(rec["compareAtPrice"], 79.99)
        self.assertEqual(rec["discountPct"], 25.0)
        self.assertEqual(rec["currency"], "USD")
        self.assertTrue(rec["inStock"])
        self.assertEqual(rec["ratingValue"], 4.8)
        self.assertEqual(rec["reviewCount"], 142)
        self.assertTrue(raw_ld)
        validate(instance=_wrap_for_schema(rec), schema=self.item_schema)

    def test_opengraph_fallback_and_schema_validation(self):
        html = """
        <html>
          <head>
            <meta property="og:type" content="product" />
            <meta property="og:title" content="Insulated Steel Flask" />
            <meta property="product:price:amount" content="1299.00" />
            <meta property="product:price:currency" content="inr" />
            <meta property="product:availability" content="out of stock" />
            <meta property="og:image" content="https://cdn.example.com/flask.png" />
          </head>
          <body></body>
        </html>
        """
        rec, _ = parse_html_product(html, "https://store.example.in/flask")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["sourceParser"], "opengraph")
        self.assertEqual(rec["confidence"], "medium")
        self.assertEqual(rec["currency"], "INR")
        self.assertFalse(rec["inStock"])
        validate(instance=_wrap_for_schema(rec), schema=self.item_schema)

    def test_microdata_fallback(self):
        html = """
        <div itemscope itemtype="https://schema.org/Product">
          <span itemprop="name">Desk Lamp</span>
          <meta itemprop="sku" content="LAMP-9" />
          <div itemprop="offers" itemscope itemtype="https://schema.org/Offer">
            <meta itemprop="priceCurrency" content="GBP" />
            <span itemprop="price">34.50</span>
            <link itemprop="availability" href="https://schema.org/InStock" />
          </div>
        </div>
        """
        rec, _ = parse_html_product(html, "https://store.example.co.uk/lamp")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["sourceParser"], "microdata")
        self.assertEqual(rec["price"], 34.50)
        self.assertTrue(rec["inStock"])
        validate(instance=_wrap_for_schema(rec), schema=self.item_schema)

    def test_shopify_json_normalization(self):
        product = {
            "title": "Merino Runner",
            "vendor": "Allbirds",
            "product_type": "Shoes",
            "body_html": "<p>Soft wool sneaker</p>",
            "images": [{"src": "https://cdn.shopify.com/runner.jpg"}],
            "variants": [
                {"id": 101, "title": "Size 9", "sku": "MR-9", "price": "89.00", "compare_at_price": "110.00", "available": True},
                {"id": 102, "title": "Size 10", "sku": "MR-10", "price": "95.00", "compare_at_price": "110.00", "available": False},
            ],
        }
        rec = parse_shopify_product_dict(product, "https://allbirds.com/products/merino-runner", default_currency="USD")
        self.assertEqual(rec["sourceParser"], "shopify_json")
        self.assertEqual(rec["price"], 89.00)
        self.assertEqual(rec["compareAtPrice"], 110.00)
        self.assertEqual(rec["lowPrice"], 89.00)
        self.assertEqual(rec["highPrice"], 95.00)
        self.assertEqual(rec["variantCount"], 2)
        self.assertTrue(rec["inStock"])
        validate(instance=_wrap_for_schema(rec), schema=self.item_schema)

    def test_non_product_page_returns_none(self):
        html = "<html><head><title>About Us</title></head><body><p>Welcome to our company.</p></body></html>"
        rec, _ = parse_html_product(html, "https://example.com/about")
        self.assertIsNone(rec)


class TestTracker(unittest.TestCase):
    def test_change_statuses(self):
        url = "https://example.com/products/item-1"
        self.assertTrue(make_baseline_key(url).startswith("prod-"))
        snap = build_baseline_snapshot(url, 100.0, True, "USD", "2026-12-24T00:00:00+00:00")

        new_res = compute_change(100.0, True, "USD", "2026-12-25T00:00:00+00:00", None)
        self.assertEqual(new_res["changeStatus"], "new")

        drop_res = compute_change(80.0, True, "USD", "2026-12-25T00:00:00+00:00", snap)
        self.assertEqual(drop_res["changeStatus"], "price_dropped")
        self.assertEqual(drop_res["priceChange"], -20.0)
        self.assertEqual(drop_res["priceChangePct"], -20.0)

        oos_res = compute_change(100.0, False, "USD", "2026-12-25T00:00:00+00:00", snap)
        self.assertEqual(oos_res["changeStatus"], "out_of_stock")
        self.assertTrue(oos_res["stockChanged"])

        both_res = compute_change(120.0, False, "USD", "2026-12-25T00:00:00+00:00", snap)
        self.assertEqual(both_res["changeStatus"], "price_and_stock_changed")

        same_res = compute_change(100.0, True, "USD", "2026-12-25T00:00:00+00:00", snap)
        self.assertEqual(same_res["changeStatus"], "unchanged")


if __name__ == "__main__":
    unittest.main()
