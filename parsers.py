"""Cascading extractors powered by lxml.html: Shopify JSON, JSON-LD, Microdata, OpenGraph."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urljoin

from lxml import html as lxml_html

MAX_DESCRIPTION_LEN = 400
MAX_VARIANTS = 50
MAX_IMAGES = 10
MAX_RAW_JSON_LD_BYTES = 100_000

PRICE_CLEAN_RE = re.compile(r"[^0-9.,-]")
MICRODATA_PRODUCT_RE = re.compile(r"schema\.org/Product\b", re.I)
LD_JSON_RE = re.compile(r"ld\+json", re.I)

AVAILABILITY_MAP = {
    "instock": True,
    "in_stock": True,
    "in stock": True,
    "available": True,
    "limitedavailability": True,
    "onlineonly": True,
    "instoreonly": True,
    "preorder": True,
    "outofstock": False,
    "out_of_stock": False,
    "out of stock": False,
    "soldout": False,
    "sold out": False,
    "discontinued": False,
    "unavailable": False,
    "backorder": False,
}


def parse_price(value: Any) -> float | None:
    """Parse numeric or locale-formatted price strings into a rounded float."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return round(float(value), 2) if value >= 0 else None
    text = str(value).strip()
    if not text:
        return None
    cleaned = PRICE_CLEAN_RE.sub("", text).strip()
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif cleaned.count(".") > 1:
        parts = cleaned.split(".")
        if len(parts[-1]) in (1, 2):
            cleaned = "".join(parts[:-1]) + "." + parts[-1]
        else:
            cleaned = "".join(parts)
    try:
        num = float(cleaned)
        return round(num, 2) if num >= 0 else None
    except ValueError:
        return None


def parse_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(float(str(value).replace(",", "").strip()))
    except ValueError:
        return None


def normalize_availability(raw: Any) -> tuple[str | None, bool | None]:
    """Convert Schema.org URLs or human strings into (label, in_stock_bool)."""
    if raw is None:
        return None, None
    if isinstance(raw, bool):
        return ("InStock" if raw else "OutOfStock"), raw
    text = str(raw).strip()
    if not text:
        return None, None
    label = text.rsplit("/", 1)[-1]
    key = re.sub(r"[^a-z_ ]", "", label.lower()).strip()
    if key in AVAILABILITY_MAP:
        return label, AVAILABILITY_MAP[key]
    for token, status in AVAILABILITY_MAP.items():
        if token in key:
            return label, status
    return label, None


def compute_discount_pct(price: float | None, compare_at: float | None) -> float | None:
    if price is None or compare_at is None or compare_at <= 0 or price >= compare_at:
        return None
    return round(((compare_at - price) / compare_at) * 100.0, 2)


def clean_text(value: Any, max_len: int | None = None) -> str | None:
    if value is None:
        return None
    text = str(value)
    if "<" in text and ">" in text:
        try:
            text = lxml_html.fromstring(text).text_content()
        except Exception:
            text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    if max_len and len(text) > max_len:
        return text[: max_len - 1].rstrip() + "\u2026"
    return text


def _normalize_image_list(raw: Any, base_url: str) -> list[str]:
    items: list[str] = []
    if isinstance(raw, str):
        items.append(raw)
    elif isinstance(raw, dict):
        for key in ("url", "contentUrl", "src"):
            if isinstance(raw.get(key), str):
                items.append(raw[key])
                break
    elif isinstance(raw, list):
        for elem in raw:
            items.extend(_normalize_image_list(elem, base_url))
    dedup: list[str] = []
    seen = set()
    for url in items:
        full = urljoin(base_url, url.strip())
        if full.startswith(("http://", "https://")) and full not in seen:
            seen.add(full)
            dedup.append(full)
        if len(dedup) >= MAX_IMAGES:
            break
    return dedup


def _types_of(node: dict[str, Any]) -> set[str]:
    t = node.get("@type")
    out: set[str] = set()
    if isinstance(t, str):
        out.add(t.rsplit("/", 1)[-1].lower())
    elif isinstance(t, list):
        for item in t:
            if isinstance(item, str):
                out.add(item.rsplit("/", 1)[-1].lower())
    return out


def _flatten_json_ld_nodes(obj: Any) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    if isinstance(obj, dict):
        nodes.append(obj)
        graph = obj.get("@graph")
        if isinstance(graph, list):
            for entry in graph:
                nodes.extend(_flatten_json_ld_nodes(entry))
        main_entity = obj.get("mainEntity")
        if isinstance(main_entity, (dict, list)):
            nodes.extend(_flatten_json_ld_nodes(main_entity))
    elif isinstance(obj, list):
        for entry in obj:
            nodes.extend(_flatten_json_ld_nodes(entry))
    return nodes


def extract_json_ld_blocks(doc: Any) -> list[Any]:
    blocks: list[Any] = []
    for tag in doc.xpath("//script[@type]"):
        if not LD_JSON_RE.search(tag.get("type") or ""):
            continue
        raw = (tag.text_content() or "").strip()
        if not raw:
            continue
        try:
            blocks.append(json.loads(raw))
        except json.JSONDecodeError:
            cleaned = re.sub(r"[\x00-\x1f]+", " ", raw)
            try:
                blocks.append(json.loads(cleaned))
            except json.JSONDecodeError:
                continue
    return blocks


def cap_raw_json_ld(blocks: list[Any]) -> list[Any]:
    capped: list[Any] = []
    total = 0
    for block in blocks:
        encoded_len = len(json.dumps(block, ensure_ascii=False).encode("utf-8"))
        if total + encoded_len > MAX_RAW_JSON_LD_BYTES:
            break
        capped.append(block)
        total += encoded_len
    return capped


def parse_shopify_product_dict(
    product: dict[str, Any],
    product_url: str,
    default_currency: str | None = None,
    include_variants: bool = True,
) -> dict[str, Any]:
    """Normalize a Shopify /products/<handle>.json or /products.json product object."""
    raw_variants = product.get("variants") or []
    variants: list[dict[str, Any]] = []
    prices: list[float] = []
    compare_prices: list[float] = []
    any_in_stock = False
    has_stock_signal = False
    primary_sku = None

    for v in raw_variants[:MAX_VARIANTS]:
        v_price = parse_price(v.get("price"))
        v_compare = parse_price(v.get("compare_at_price"))
        v_avail_label, v_in_stock = normalize_availability(v.get("available"))
        if v_in_stock is not None:
            has_stock_signal = True
            if v_in_stock:
                any_in_stock = True
        if v_price is not None:
            prices.append(v_price)
        if v_compare is not None and v_compare > 0:
            compare_prices.append(v_compare)
        sku = clean_text(v.get("sku"))
        if not primary_sku and sku:
            primary_sku = sku
        variants.append({
            "id": str(v.get("id")) if v.get("id") is not None else None,
            "title": clean_text(v.get("title")),
            "sku": sku,
            "price": v_price,
            "compareAtPrice": v_compare,
            "currency": default_currency,
            "inStock": v_in_stock,
            "availability": v_avail_label,
        })

    price = prices[0] if prices else None
    low_price = min(prices) if prices else None
    high_price = max(prices) if prices else None
    compare_at = compare_prices[0] if compare_prices else None
    in_stock = any_in_stock if has_stock_signal else None
    availability = ("InStock" if in_stock else "OutOfStock") if in_stock is not None else None

    images = _normalize_image_list(product.get("images") or [], product_url)
    title = clean_text(product.get("title"))
    confidence = "high" if (title and price is not None) else ("medium" if title else "low")

    return {
        "sourceParser": "shopify_json",
        "confidence": confidence,
        "title": title,
        "brand": clean_text(product.get("vendor")),
        "description": clean_text(product.get("body_html"), MAX_DESCRIPTION_LEN),
        "sku": primary_sku,
        "gtin": None,
        "mpn": None,
        "category": clean_text(product.get("product_type")),
        "canonicalUrl": product_url,
        "imageUrl": images[0] if images else None,
        "images": images,
        "price": price,
        "compareAtPrice": compare_at,
        "lowPrice": low_price,
        "highPrice": high_price,
        "discountPct": compute_discount_pct(price, compare_at),
        "currency": default_currency,
        "availability": availability,
        "inStock": in_stock,
        "ratingValue": None,
        "reviewCount": None,
        "variantCount": len(raw_variants),
        "variants": variants if include_variants else [],
    }


def parse_json_ld_product(
    blocks: list[Any],
    page_url: str,
    include_variants: bool = True,
) -> dict[str, Any] | None:
    """Extract normalized product record from Schema.org Product or ProductGroup JSON-LD."""
    product_nodes: list[dict[str, Any]] = []
    for block in blocks:
        for node in _flatten_json_ld_nodes(block):
            types = _types_of(node)
            if "product" in types or "productgroup" in types:
                product_nodes.append(node)

    if not product_nodes:
        return None

    def _rank(node: dict[str, Any]) -> int:
        score = 0
        if "productgroup" in _types_of(node):
            score += 3
        if node.get("offers"):
            score += 5
        if node.get("hasVariant"):
            score += 4
        if node.get("name"):
            score += 2
        if node.get("aggregateRating"):
            score += 1
        return score

    node = max(product_nodes, key=_rank)
    title = clean_text(node.get("name"))
    description = clean_text(node.get("description"), MAX_DESCRIPTION_LEN)
    brand_raw = node.get("brand")
    if isinstance(brand_raw, dict):
        brand = clean_text(brand_raw.get("name"))
    elif isinstance(brand_raw, list) and brand_raw:
        brand = clean_text(brand_raw[0].get("name") if isinstance(brand_raw[0], dict) else brand_raw[0])
    else:
        brand = clean_text(brand_raw)

    sku = clean_text(node.get("sku"))
    mpn = clean_text(node.get("mpn"))
    gtin = clean_text(
        node.get("gtin13") or node.get("gtin12") or node.get("gtin14")
        or node.get("gtin8") or node.get("gtin")
    )
    category = clean_text(node.get("category"))
    images = _normalize_image_list(node.get("image"), page_url)

    offer_items: list[dict[str, Any]] = []
    variants: list[dict[str, Any]] = []

    raw_has_variant = node.get("hasVariant") or []
    if isinstance(raw_has_variant, dict):
        raw_has_variant = [raw_has_variant]

    def _collect_offers(offers_field: Any) -> list[dict[str, Any]]:
        if isinstance(offers_field, dict):
            nested = offers_field.get("offers")
            if isinstance(nested, list):
                return [o for o in nested if isinstance(o, dict)]
            return [offers_field]
        if isinstance(offers_field, list):
            return [o for o in offers_field if isinstance(o, dict)]
        return []

    for v in raw_has_variant[:MAX_VARIANTS]:
        if not isinstance(v, dict):
            continue
        v_offers = _collect_offers(v.get("offers"))
        v_offer = v_offers[0] if v_offers else {}
        v_price = parse_price(v_offer.get("price") or v_offer.get("lowPrice"))
        v_currency = clean_text(v_offer.get("priceCurrency"))
        v_avail_label, v_in_stock = normalize_availability(v_offer.get("availability"))
        variants.append({
            "id": clean_text(v.get("@id") or v.get("productID")),
            "title": clean_text(v.get("name")),
            "sku": clean_text(v.get("sku")),
            "price": v_price,
            "compareAtPrice": None,
            "currency": v_currency.upper() if v_currency else None,
            "inStock": v_in_stock,
            "availability": v_avail_label,
        })
        if v_offers:
            offer_items.extend(v_offers)

    direct_offers = _collect_offers(node.get("offers"))
    if direct_offers:
        offer_items = direct_offers + offer_items
        if not variants and len(direct_offers) > 1:
            for o in direct_offers[:MAX_VARIANTS]:
                o_price = parse_price(o.get("price") or o.get("lowPrice"))
                o_cur = clean_text(o.get("priceCurrency"))
                o_avail_lbl, o_stock = normalize_availability(o.get("availability"))
                variants.append({
                    "id": clean_text(o.get("@id")),
                    "title": clean_text(o.get("name")),
                    "sku": clean_text(o.get("sku")),
                    "price": o_price,
                    "compareAtPrice": None,
                    "currency": o_cur.upper() if o_cur else None,
                    "inStock": o_stock,
                    "availability": o_avail_lbl,
                })

    prices: list[float] = []
    currencies: list[str] = []
    avail_labels: list[str] = []
    stock_bools: list[bool] = []
    compare_at: float | None = None
    low_price: float | None = None
    high_price: float | None = None

    for offer in offer_items:
        p = parse_price(offer.get("price"))
        lp = parse_price(offer.get("lowPrice"))
        hp = parse_price(offer.get("highPrice"))
        if p is not None:
            prices.append(p)
        if lp is not None:
            low_price = lp if low_price is None else min(low_price, lp)
            prices.append(lp)
        if hp is not None:
            high_price = hp if high_price is None else max(high_price, hp)
            prices.append(hp)
        cur = clean_text(offer.get("priceCurrency"))
        if cur:
            currencies.append(cur.upper())
        avail_lbl, in_stk = normalize_availability(offer.get("availability"))
        if avail_lbl:
            avail_labels.append(avail_lbl)
        if in_stk is not None:
            stock_bools.append(in_stk)
        price_spec = offer.get("priceSpecification")
        specs = price_spec if isinstance(price_spec, list) else ([price_spec] if isinstance(price_spec, dict) else [])
        for sp in specs:
            if not isinstance(sp, dict):
                continue
            sp_type = str(sp.get("priceType") or "").lower()
            sp_price = parse_price(sp.get("price"))
            if "strikethrough" in sp_type or "listprice" in sp_type:
                if sp_price is not None:
                    compare_at = sp_price
            elif p is None and sp_price is not None:
                prices.append(sp_price)
            sp_cur = clean_text(sp.get("priceCurrency"))
            if sp_cur and not currencies:
                currencies.append(sp_cur.upper())

    price = prices[0] if prices else None
    if low_price is None and prices:
        low_price = min(prices)
    if high_price is None and prices:
        high_price = max(prices)
    currency = currencies[0] if currencies else None
    in_stock = any(stock_bools) if stock_bools else None
    availability = avail_labels[0] if avail_labels else None

    rating_obj = node.get("aggregateRating") if isinstance(node.get("aggregateRating"), dict) else {}
    rating_value = parse_price(rating_obj.get("ratingValue"))
    review_count = parse_int(rating_obj.get("reviewCount") or rating_obj.get("ratingCount"))

    canonical = None
    if isinstance(node.get("url"), str):
        canonical = urljoin(page_url, node["url"])

    if title and price is not None:
        confidence = "high"
    elif title and (sku or images or availability or description):
        confidence = "medium"
    else:
        confidence = "low"

    return {
        "sourceParser": "json_ld",
        "confidence": confidence,
        "title": title,
        "brand": brand,
        "description": description,
        "sku": sku or (variants[0]["sku"] if variants and variants[0]["sku"] else None),
        "gtin": gtin,
        "mpn": mpn,
        "category": category,
        "canonicalUrl": canonical,
        "imageUrl": images[0] if images else None,
        "images": images,
        "price": price,
        "compareAtPrice": compare_at,
        "lowPrice": low_price,
        "highPrice": high_price,
        "discountPct": compute_discount_pct(price, compare_at),
        "currency": currency,
        "availability": availability,
        "inStock": in_stock,
        "ratingValue": rating_value,
        "reviewCount": review_count,
        "variantCount": len(variants),
        "variants": variants if include_variants else [],
    }


def parse_microdata_product(doc: Any, page_url: str) -> dict[str, Any] | None:
    """Fallback extractor for Schema.org HTML microdata (itemtype=schema.org/Product)."""
    container = None
    for el in doc.xpath("//*[@itemtype]"):
        if MICRODATA_PRODUCT_RE.search(el.get("itemtype") or ""):
            container = el
            break
    if container is None:
        return None

    def _prop(name: str) -> str | None:
        nodes = container.xpath(f".//*[@itemprop='{name}']")
        if not nodes:
            return None
        tag = nodes[0]
        for attr in ("content", "value", "href", "src"):
            val = tag.get(attr)
            if val and val.strip():
                return val.strip()
        txt = tag.text_content().strip()
        return txt or None

    title = clean_text(_prop("name"))
    price = parse_price(_prop("price") or _prop("lowPrice"))
    currency = clean_text(_prop("priceCurrency"))
    avail_label, in_stock = normalize_availability(_prop("availability"))
    img_raw = _prop("image")
    images = _normalize_image_list([img_raw] if img_raw else [], page_url)
    sku = clean_text(_prop("sku"))
    brand = clean_text(_prop("brand"))
    description = clean_text(_prop("description"), MAX_DESCRIPTION_LEN)

    if not title and price is None:
        return None

    confidence = "high" if (title and price is not None) else ("medium" if title and (sku or images) else "low")
    return {
        "sourceParser": "microdata",
        "confidence": confidence,
        "title": title,
        "brand": brand,
        "description": description,
        "sku": sku,
        "gtin": clean_text(_prop("gtin13") or _prop("gtin")),
        "mpn": clean_text(_prop("mpn")),
        "category": clean_text(_prop("category")),
        "canonicalUrl": None,
        "imageUrl": images[0] if images else None,
        "images": images,
        "price": price,
        "compareAtPrice": None,
        "lowPrice": price,
        "highPrice": price,
        "discountPct": None,
        "currency": currency.upper() if currency else None,
        "availability": avail_label,
        "inStock": in_stock,
        "ratingValue": parse_price(_prop("ratingValue")),
        "reviewCount": parse_int(_prop("reviewCount") or _prop("ratingCount")),
        "variantCount": 0,
        "variants": [],
    }


def extract_canonical_url(doc: Any, page_url: str) -> str | None:
    for link in doc.xpath("//link[@rel and @href]"):
        rels = (link.get("rel") or "").lower().split()
        if "canonical" in rels:
            href = (link.get("href") or "").strip()
            if href:
                return urljoin(page_url, href)
    return None


def parse_opengraph_product(doc: Any, page_url: str) -> dict[str, Any] | None:
    """Fallback extractor for OpenGraph product:* / og:* meta tags."""
    meta_map: dict[str, str] = {}
    for meta in doc.xpath("//meta"):
        key = (meta.get("property") or meta.get("name") or "").strip().lower()
        val = (meta.get("content") or "").strip()
        if key and val and key not in meta_map:
            meta_map[key] = val

    og_type = meta_map.get("og:type", "").lower()
    price_raw = (
        meta_map.get("product:price:amount")
        or meta_map.get("og:price:amount")
        or meta_map.get("twitter:data1")
    )
    price = parse_price(price_raw)
    has_product_signal = "product" in og_type or price is not None or "product:availability" in meta_map

    if not has_product_signal:
        return None

    title_nodes = doc.xpath("//title/text()")
    html_title = title_nodes[0] if title_nodes else None
    title = clean_text(meta_map.get("og:title") or html_title)
    if not title:
        return None

    currency = clean_text(meta_map.get("product:price:currency") or meta_map.get("og:price:currency"))
    avail_label, in_stock = normalize_availability(
        meta_map.get("product:availability") or meta_map.get("og:availability")
    )
    img_raw = meta_map.get("og:image") or meta_map.get("twitter:image")
    images = _normalize_image_list([img_raw] if img_raw else [], page_url)
    brand = clean_text(meta_map.get("product:brand") or meta_map.get("og:site_name"))
    description = clean_text(meta_map.get("og:description") or meta_map.get("description"), MAX_DESCRIPTION_LEN)
    canonical = extract_canonical_url(doc, page_url)

    confidence = "medium" if (title and price is not None) else "low"
    return {
        "sourceParser": "opengraph",
        "confidence": confidence,
        "title": title,
        "brand": brand,
        "description": description,
        "sku": clean_text(meta_map.get("product:retailer_item_id") or meta_map.get("product:sku")),
        "gtin": clean_text(meta_map.get("product:ean") or meta_map.get("product:upc")),
        "mpn": None,
        "category": clean_text(meta_map.get("product:category")),
        "canonicalUrl": canonical,
        "imageUrl": images[0] if images else None,
        "images": images,
        "price": price,
        "compareAtPrice": None,
        "lowPrice": price,
        "highPrice": price,
        "discountPct": None,
        "currency": currency.upper() if currency else None,
        "availability": avail_label,
        "inStock": in_stock,
        "ratingValue": None,
        "reviewCount": None,
        "variantCount": 0,
        "variants": [],
    }


def parse_html_product(
    html: str,
    page_url: str,
    include_variants: bool = True,
    include_raw_json_ld: bool = False,
) -> tuple[dict[str, Any] | None, list[Any] | None]:
    """Run cascading parsers (JSON-LD -> Microdata -> OpenGraph) on HTML."""
    cleaned_html = re.sub(r"^\s*<\?xml[^>]*\?>", "", html, count=1, flags=re.I).strip()
    if not cleaned_html:
        return None, None
    try:
        doc = lxml_html.fromstring(cleaned_html)
    except Exception:
        return None, None
    blocks = extract_json_ld_blocks(doc)
    canonical = extract_canonical_url(doc, page_url)

    record = parse_json_ld_product(blocks, page_url, include_variants=include_variants)
    og_record = parse_opengraph_product(doc, page_url)

    if record is None:
        record = parse_microdata_product(doc, page_url)
    if record is None:
        record = og_record
    elif og_record:
        for field in ("price", "currency", "availability", "inStock", "brand", "description", "imageUrl", "canonicalUrl"):
            if record.get(field) is None and og_record.get(field) is not None:
                record[field] = og_record[field]
        if not record.get("images") and og_record.get("images"):
            record["images"] = og_record["images"]
        if record.get("title") and record.get("price") is not None and record.get("confidence") != "high":
            record["confidence"] = "high"

    if record is not None and not record.get("canonicalUrl") and canonical:
        record["canonicalUrl"] = canonical

    raw_ld = cap_raw_json_ld(blocks) if include_raw_json_ld else None
    return record, raw_ld
