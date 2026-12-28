"""Bounded broken-link check for one public page, with every hop validated."""

import asyncio
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urldefrag, urljoin, urlsplit

import httpx

from deployguard.security.url_validator import UnsafeURLError, validate_public_url

MAX_LINKS = 50
MAX_REDIRECTS = 5
MAX_PAGE_BYTES = 2_097_152


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []
        self.anchors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "link" and "preconnect" in (values.get("rel") or ""):
            return
        target = values.get("href" if tag in {"a", "link"} else "src")
        if target and tag in {"a", "link", "img", "script", "iframe", "source"}:
            self.links.append(target)
            if tag == "a":
                self.anchors.append(target)


def extract_links(html: str, base_url: str) -> list[str]:
    parser = _LinkParser()
    parser.feed(html)
    found = (urldefrag(urljoin(base_url, link.strip()))[0] for link in parser.links)
    page = urldefrag(base_url)[0]
    return [u for u in dict.fromkeys(found) if u.startswith(("http://", "https://")) and u != page]


async def safe_get(client: httpx.AsyncClient, url: str) -> tuple[int, str, str]:
    for attempt in range(3):
        try:
            return await _get(client, url)
        except (OSError, httpx.TransportError):
            if attempt == 2:
                raise
            await asyncio.sleep(0.2 * (attempt + 1))
    raise RuntimeError("Retry exhaustion")


async def _get(client: httpx.AsyncClient, url: str) -> tuple[int, str, str]:
    """GET with each redirect target checked before it is requested."""
    for _ in range(MAX_REDIRECTS + 1):
        await asyncio.to_thread(validate_public_url, url, True)
        async with client.stream(
            "GET",
            url,
            headers={"Accept-Encoding": "gzip, deflate, br"}
            if urlsplit(url).path.endswith(".css")
            else {},
        ) as response:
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


async def check_page_links(url: str, limit: int = 25, rendered: bool = False) -> dict[str, Any]:
    limit = max(1, min(limit, MAX_LINKS))
    gate = asyncio.Semaphore(5)
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
        try:
            status, final_url, html = await safe_get(client, url)
        except UnsafeURLError as exc:
            return {"url": url, "ok": False, "error": str(exc)}
        except (OSError, httpx.HTTPError) as exc:
            return {"url": url, "ok": False, "error": type(exc).__name__}
        parser = _LinkParser()
        parser.feed(html)
        anchors = parser.anchors
        render_status = "off"
        if rendered:
            from deployguard.browser.runner import run_smoke_test

            result = await run_smoke_test(final_url, "links")
            render_status = "ready" if result.get("rendered_ok") else "unverified"
            anchors.extend(result.get("links", []))
        pages = list(
            dict.fromkeys(
                urldefrag(urljoin(final_url, x))[0] for x in anchors if isinstance(x, str)
            )
        )
        pages = [x for x in pages if x.startswith(("https://", "http://")) and x != final_url]
        known = set(pages)
        assets = [x for x in extract_links(html, final_url) if x not in known]
        links = pages + assets

        async def inspect(link: str) -> dict[str, Any] | None:
            async with gate:
                for attempt in range(3):
                    try:
                        code, _, _ = await _get(client, link)
                        break
                    except UnsafeURLError as exc:
                        if not str(exc).startswith(("DNS resolution failed", "No IP addresses")):
                            return {"link": link, "problem": "blocked_or_unresolvable"}
                        problem = "unverified_dns"
                    except (OSError, httpx.HTTPError) as exc:
                        problem = (
                            "unverified_timeout"
                            if isinstance(exc, httpx.TimeoutException)
                            else "unverified_" + type(exc).__name__
                        )
                    if attempt == 2:
                        return {"link": link, "problem": problem}
                    await asyncio.sleep(0.1 * (attempt + 1))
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
        "rendered": render_status,
        "page_links": pages[:limit],
        "assets": assets[: max(0, limit - len(pages))],
        "links_found": len(links),
        "links_checked": min(len(links), limit),
        "broken": broken,
        "unverified": [r for r in results if r not in broken],
    }
