"""URL validation, normalization, and SSRF protection helpers."""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

ALLOWED_SCHEMES = {"http", "https"}
TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "fbclid", "gclid", "mc_cid", "mc_eid", "ref", "srsltid", "_pos", "_sid", "_ss",
}
BLOCKED_HOSTNAMES = {
    "localhost",
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
}
STORE_KEY_SAFE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,62}$")


class SSRFBlockedError(ValueError):
    """Raised when a URL resolves to a disallowed host or non-public IP address."""


def normalize_input_url(raw: str) -> str:
    """Normalize a user-provided URL or bare domain into an https:// URL."""
    value = (raw or "").strip()
    if not value:
        raise ValueError("Empty URL")
    if "://" not in value:
        value = "https://" + value.lstrip("/")
    parsed = urlparse(value)
    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        raise SSRFBlockedError(f"Disallowed URL scheme: {parsed.scheme}")
    if not parsed.hostname:
        raise ValueError(f"Invalid URL (missing hostname): {raw}")
    if parsed.username or parsed.password:
        raise SSRFBlockedError("URLs containing embedded credentials are disallowed")
    return urlunparse(parsed._replace(fragment=""))


def canonical_domain(url: str) -> str:
    """Return lowercase hostname with leading 'www.' stripped."""
    host = (urlparse(url).hostname or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def canonical_product_key_url(url: str) -> str:
    """Strip fragments and common tracking query parameters for baseline matching."""
    parsed = urlparse(normalize_input_url(url))
    filtered_q = [
        (k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in TRACKING_PARAMS
    ]
    filtered_q.sort()
    path = parsed.path.rstrip("/") or "/"
    netloc = parsed.netloc.lower()
    return urlunparse((parsed.scheme.lower(), netloc, path, "", urlencode(filtered_q), ""))


def sanitize_store_name(name: str | None, fallback: str = "price-offer-baselines") -> str:
    """Ensure Apify Key-Value Store name complies with platform rules."""
    candidate = (name or "").strip()
    if STORE_KEY_SAFE_RE.match(candidate):
        return candidate
    return fallback


def is_public_ip(ip_str: str) -> bool:
    """Return True only if the IP address is globally routable (not private/loopback/reserved)."""
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if addr.is_private or addr.is_loopback or addr.is_link_local:
        return False
    if addr.is_multicast or addr.is_reserved or addr.is_unspecified:
        return False
    # Explicitly guard AWS/GCP/Azure link-local metadata IPv4 & IPv4-mapped IPv6
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return is_public_ip(str(addr.ipv4_mapped))
    return addr.is_global


def assert_public_url(url: str, resolve_dns: bool = True) -> str:
    """Validate URL scheme, hostname, and (optionally) resolved IP addresses."""
    normalized = normalize_input_url(url)
    parsed = urlparse(normalized)
    host = (parsed.hostname or "").lower().rstrip(".")

    if not host or host in BLOCKED_HOSTNAMES or host.endswith(".localhost") or host.endswith(".local"):
        raise SSRFBlockedError(f"Blocked hostname: {host}")

    # Direct IP literal check
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not is_public_ip(host):
            raise SSRFBlockedError(f"Blocked non-public IP literal: {host}")
        return normalized

    if resolve_dns:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except socket.gaierror as exc:
            raise ValueError(f"DNS lookup failed for {host}: {exc}") from exc
        if not infos:
            raise ValueError(f"No DNS records found for {host}")
        for info in infos:
            ip_str = info[4][0]
            if not is_public_ip(ip_str):
                raise SSRFBlockedError(f"Hostname {host} resolved to non-public IP {ip_str}")

    return normalized


def safe_resolve_redirect(base_url: str, location: str, resolve_dns: bool = True) -> str:
    """Resolve a redirect Location header safely and verify SSRF constraints."""
    next_url = urljoin(base_url, location)
    return assert_public_url(next_url, resolve_dns=resolve_dns)


def extract_shopify_product_handle(url: str) -> str | None:
    """Return the Shopify product handle if URL matches /products/<handle>."""
    parsed = urlparse(url)
    match = re.search(r"/products/([^/?#]+)", parsed.path)
    if not match:
        return None
    handle = match.group(1)
    if handle.endswith(".json"):
        handle = handle[:-5]
    return handle or None
