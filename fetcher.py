"""Hardened async HTTP fetcher with manual SSRF-safe redirects and retries."""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from urllib import robotparser
from urllib.parse import urlparse

import httpx

from .security import SSRFBlockedError, assert_public_url, canonical_domain, safe_resolve_redirect

USER_AGENT = "PriceOfferFeedBot/1.0 (+https://apify.com/store; public product metadata reader)"
MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # 5 MB safety cap
RETRY_STATUSES = {408, 425, 429, 500, 502, 503, 504}


@dataclass
class FetchResult:
    url: str
    final_url: str
    status_code: int | None
    text: str
    content_type: str
    error: str | None = None


class SafeAsyncFetcher:
    """Async HTTP client enforcing SSRF checks, size caps, retries, and robots.txt."""

    def __init__(
        self,
        timeout_seconds: int = 15,
        max_retries: int = 2,
        proxy_url: str | None = None,
        resolve_dns: bool = True,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.resolve_dns = resolve_dns
        self._robots_cache: dict[str, robotparser.RobotFileParser | None] = {}
        self._robots_lock = asyncio.Lock()
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
            proxy=proxy_url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )

    async def __aenter__(self) -> "SafeAsyncFetcher":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.client.aclose()

    async def fetch(self, url: str) -> FetchResult:
        current_url = url
        try:
            current_url = assert_public_url(current_url, resolve_dns=self.resolve_dns)
        except (SSRFBlockedError, ValueError) as exc:
            return FetchResult(url=url, final_url=current_url, status_code=None, text="", content_type="", error=str(exc))

        for attempt in range(self.max_retries + 1):
            hop_url = current_url
            try:
                for _ in range(MAX_REDIRECTS + 1):
                    async with self.client.stream("GET", hop_url) as resp:
                        if resp.status_code in (301, 302, 303, 307, 308):
                            location = resp.headers.get("Location")
                            if not location:
                                return FetchResult(url=url, final_url=hop_url, status_code=resp.status_code, text="", content_type="", error="Redirect missing Location header")
                            hop_url = safe_resolve_redirect(hop_url, location, resolve_dns=self.resolve_dns)
                            continue

                        if resp.status_code in RETRY_STATUSES and attempt < self.max_retries:
                            retry_after = resp.headers.get("Retry-After")
                            wait = min(float(retry_after), 10.0) if (retry_after and retry_after.isdigit()) else (0.8 * (2 ** attempt) + random.uniform(0, 0.4))
                            await asyncio.sleep(wait)
                            break  # retry outer loop

                        chunks: list[bytes] = []
                        total = 0
                        async for chunk in resp.aiter_bytes():
                            total += len(chunk)
                            if total > MAX_RESPONSE_BYTES:
                                break
                            chunks.append(chunk)
                        raw = b"".join(chunks)
                        encoding = resp.encoding or "utf-8"
                        text = raw.decode(encoding, errors="replace")
                        return FetchResult(
                            url=url,
                            final_url=str(resp.url),
                            status_code=resp.status_code,
                            text=text,
                            content_type=resp.headers.get("Content-Type", ""),
                            error=None if resp.status_code < 400 else f"HTTP {resp.status_code}",
                        )
                else:
                    return FetchResult(url=url, final_url=hop_url, status_code=None, text="", content_type="", error="Too many redirects")
            except (SSRFBlockedError, ValueError) as exc:
                return FetchResult(url=url, final_url=hop_url, status_code=None, text="", content_type="", error=str(exc))
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < self.max_retries:
                    await asyncio.sleep(0.8 * (2 ** attempt) + random.uniform(0, 0.4))
                    continue
                return FetchResult(url=url, final_url=hop_url, status_code=None, text="", content_type="", error=f"Network error: {exc}")

        return FetchResult(url=url, final_url=current_url, status_code=None, text="", content_type="", error="Request retries exhausted")

    async def is_allowed_by_robots(self, url: str) -> bool:
        domain = canonical_domain(url)
        async with self._robots_lock:
            if domain not in self._robots_cache:
                parsed = urlparse(url)
                robots_url = f"{parsed.scheme}://{parsed.netloc}/robots.txt"
                res = await self.fetch(robots_url)
                if res.status_code == 200 and res.text and "html" not in res.content_type.lower():
                    rp = robotparser.RobotFileParser()
                    rp.parse(res.text.splitlines())
                    self._robots_cache[domain] = rp
                else:
                    self._robots_cache[domain] = None
            rp = self._robots_cache[domain]
        if rp is None:
            return True
        return rp.can_fetch(USER_AGENT, url)
