"""Bounded broken-link check for one public page, with every hop validated."""

import asyncio
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urldefrag, urljoin

import httpx

from deployguard.security.url_validator import UnsafeURLError, validate_public_url

MAX_LINKS = 50
MAX_REDIRECTS = 5
MAX_PAGE_BYTES = 2_097_152


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "link" and "preconnect" in (values.get("rel") or ""):
            return
        target = values.get("href" if tag in {"a", "link"} else "src")
        if target and tag in {"a", "link", "img", "script", "iframe", "source"}:
            self.links.append(target)


def extract_links(html: str, base_url: str) -> list[str]:
    parser = _LinkParser()
    parser.feed(html)
    found = (urldefrag(urljoin(base_url, link.strip()))[0] for link in parser.links)
    page = urldefrag(base_url)[0]
    return [u for u in dict.fromkeys(found) if u.startswith(("http://", "https://")) and u != page]


async def safe_get(client: httpx.AsyncClient, url: str) -> tuple[int, str, str]:
    """GET with each redirect target checked before it is requested."""
    for _ in range(MAX_REDIRECTS + 1):
        await asyncio.to_thread(validate_public_url, url, True)
        async with client.stream("GET", url) as response:
            if response.is_redirect and "location" in response.headers:
                url = urljoin(url, response.headers["location"])
                continue
            body = b""
            if "html" in response.headers.get("content-type", ""):
                async for chunk in response.aiter_bytes():
                    body += chunk
                    if len(body) >= MAX_PAGE_BYTES:
                        break
            return response.status_code, url, body.decode("utf-8", errors="replace")
    raise httpx.TooManyRedirects("Too many redirects")


async def check_page_links(url: str, limit: int = 25) -> dict[str, Any]:
    limit = max(1, min(limit, MAX_LINKS))
    gate = asyncio.Semaphore(5)
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
        try:
            status, final_url, html = await safe_get(client, url)
        except UnsafeURLError as exc:
            return {"url": url, "ok": False, "error": str(exc)}
        except httpx.HTTPError as exc:
            return {"url": url, "ok": False, "error": type(exc).__name__}
        links = extract_links(html, final_url)

        async def inspect(link: str) -> dict[str, Any] | None:
            async with gate:
                try:
                    code, _, _ = await safe_get(client, link)
                except UnsafeURLError:
                    return {"link": link, "problem": "blocked_or_unresolvable"}
                except httpx.TimeoutException:
                    return {"link": link, "problem": "unverified_timeout"}
                except httpx.HTTPError as exc:
                    return {"link": link, "problem": type(exc).__name__}
            # Sites often refuse automated visitors, which does not prove a dead link.
            if code in {401, 403, 405, 429, 999}:
                return {"link": link, "problem": f"unverified_http_{code}"}
            return {"link": link, "problem": f"http_{code}"} if code >= 400 else None

        results = [r for r in await asyncio.gather(*(inspect(u) for u in links[:limit])) if r]
    broken = [r for r in results if not r["problem"].startswith("unverified")]
    return {
        "url": url,
        "http_status": status,
        "ok": status < 400 and not broken,
        "links_found": len(links),
        "links_checked": min(len(links), limit),
        "broken": broken,
        "unverified": [r for r in results if r not in broken],
    }
