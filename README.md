# Product Price, Stock & Offer Extractor (JSON-LD, Shopify & Diff)

Extract normalized **product prices, compare-at discounts, currencies, stock status, SKUs, GTINs, ratings, images, and variants** from any public e-commerce product URL or Shopify storefront — **plus built-in price & stock change tracking across scheduled runs**.

Runs on pure async HTTP in **256 MB RAM** with zero browser overhead and zero mandatory proxies. Ideal for price monitoring pipelines, competitor benchmarking, catalog feeds, n8n/Make workflows, and AI agents (MCP).

---

## Why This Actor

- **Cascading multi-platform parsers:** Automatically parses **Schema.org JSON-LD (`Product` / `ProductGroup` / `@graph`)**, **Shopify `/products/<handle>.json` & `/products.json`**, **HTML Microdata**, and **OpenGraph (`product:*` / `og:*`)** meta tags.
- **Built-in Price & Stock Diff Tracking:** Persists lightweight product baselines in an Apify Key-Value Store so scheduled runs automatically flag `price_dropped`, `price_increased`, `back_in_stock`, `out_of_stock`, `price_and_stock_changed`, `new`, or `unchanged`.
- **Fair Pay-Per-Event Pricing:** You are billed **only** when a valid product record (`high` or `medium` confidence) is extracted and saved to the dataset. Failed, non-product, and `robots.txt`-blocked URLs cost `$0.00`.
- **Safe & Hardened:** SSRF protection across redirects, `robots.txt` check enabled by default, bounded concurrency, exponential backoff on `429`/`5xx`, and zero personal data (PII) collection.

---

## Pricing (Pay-Per-Event)

| Event | Price | When Charged |
| :--- | :--- | :--- |
| `apify-actor-start` | $0.00005 / GB | Automatic synthetic start event (covers first 5s compute) |
| `product-extracted` | **$0.003 / product** ($3.00 / 1,000) | Only when `status == "ok"` after saving to dataset |

Respects user spending caps (`event_charge_limit_reached`) and stops gracefully.

---

## Input Parameters

| Field | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `productUrls` | `string[]` | Example URL | Direct public product page URLs to extract |
| `storeDomains` | `string[]` | `[]` | Shopify storefront domains to auto-discover via `/products.json` |
| `maxProductsPerStore` | `integer` | `50` | Max products pulled per store domain (1–1,000) |
| `enableChangeTracking` | `boolean` | `true` | Compare each run against saved baseline Key-Value Store |
| `baselineStoreName` | `string` | `price-offer-baselines` | Named Key-Value Store holding baseline snapshots |
| `includeVariants` | `boolean` | `true` | Include variant-level prices, SKUs, and stock (up to 50) |
| `includeRawJsonLd` | `boolean` | `false` | Attach raw JSON-LD blocks (~100 KB cap) |
| `includeUnbilledRecords` | `boolean` | `false` | Output failed / non-product debug records (`billable: false`) |
| `maxConcurrency` | `integer` | `5` | Concurrent HTTP requests (1–20) |
| `timeoutSeconds` | `integer` | `15` | Per-request timeout in seconds (5–60) |
| `maxRetries` | `integer` | `2` | Retries on `429` / `5xx` / transient errors (0–4) |
| `respectRobotsTxt` | `boolean` | `true` | Honor domain `robots.txt` rules |
| `proxyConfiguration` | `object` | Off | Optional Apify Proxy if a storefront blocks datacenter IPs |

---

## Example Output Record

```json
{
  "url": "https://shop.example.com/products/canvas-tote",
  "finalUrl": "https://shop.example.com/products/canvas-tote",
  "domain": "shop.example.com",
  "status": "ok",
  "billable": true,
  "httpStatus": 200,
  "sourceParser": "json_ld",
  "confidence": "high",
  "title": "Canvas Utility Tote",
  "brand": "NordBag",
  "sku": "TOTE-001",
  "gtin": "0123456789012",
  "price": 59.99,
  "compareAtPrice": 79.99,
  "discountPct": 25.0,
  "currency": "USD",
  "availability": "InStock",
  "inStock": true,
  "ratingValue": 4.8,
  "reviewCount": 142,
  "previousPrice": 69.99,
  "priceChange": -10.0,
  "priceChangePct": -14.29,
  "stockChanged": false,
  "changeStatus": "price_dropped"
}
```

---

## Automation & API Usage

Call synchronously from n8n, Make, or any backend:

```bash
curl -X POST "[https://api.apify.com/v2/acts/deadpool_5647~price-offer-feed-extractor/run-sync-get-dataset-items?token=](https://api.apify.com/v2/acts/deadpool_5647~price-offer-feed-extractor/run-sync-get-dataset-items?token=)<YOUR_APIFY_TOKEN>" \
  -H "Content-Type: application/json" \
  -d @INPUT_SAMPLE.json

```

Schedule daily or weekly runs inside Apify Console with `enableChangeTracking: true` to monitor competitor prices and stock drops automatically.

---

## Limitations

- Pure HTTP parser (no headless browser): heavily JavaScript-only SPAs or bot-challenge pages without server-rendered JSON-LD/OpenGraph/Shopify JSON will return `no_product_found` or `failed` (never billed).
- Shopify `/products.json` discovery works only on Shopify storefronts that leave the public endpoint enabled.
- Only extracts publicly accessible product metadata — comply with each target site's terms of service and applicable laws.
