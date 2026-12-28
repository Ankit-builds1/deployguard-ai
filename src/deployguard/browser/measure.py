"""Collect bounded browser lab observations without submitting forms."""

import asyncio
import re

from deployguard.browser.runner import run_smoke_test
from deployguard.config.settings import get_settings
from deployguard.monitoring.http_checker import app_url
from deployguard.monitoring.links import check_page_links
from deployguard.registry import normalize

OBSERVER = """() => {
    const stats = window.__wakequill = {lcp_ms:null,cls:null};
    if (PerformanceObserver.supportedEntryTypes.includes("largest-contentful-paint"))
        new PerformanceObserver(l=>{for(const e of l.getEntries()) stats.lcp_ms=e.startTime})
            .observe({type:"largest-contentful-paint",buffered:true});
    if (PerformanceObserver.supportedEntryTypes.includes("layout-shift")) {
        stats.cls=0;
        let start=-Infinity, last=-Infinity, sum=0;
        new PerformanceObserver(l=>{for(const e of l.getEntries()) {
            if(e.hadRecentInput) continue;
            if(e.startTime-last>=1000 || e.startTime-start>=5000){
                start=e.startTime;
                sum=0;
            }
            last=e.startTime;
            sum+=e.value;
            stats.cls=Math.max(stats.cls,sum);
        }}).observe({type:"layout-shift",buffered:true});
    }
}"""
METRICS = r"""() => {
    const n=performance.getEntriesByType("navigation")[0];
    const resources=performance.getEntriesByType("resource");
    const anchors=Array.from(document.links).slice(0,300).map(a=>a.href);
    return {...window.__wakequill,ttfb_ms:n?.responseStart,
        fcp_ms:performance.getEntriesByName("first-contentful-paint")[0]?.startTime??null,
        resource_count:resources.length,
        observed_bytes:resources.reduce((s,r)=>s+r.transferSize,n?.transferSize||0),
        broken_images:Array.from(document.images).filter(i=>i.complete&&!i.naturalWidth).length,
        horizontal_overflow:document.documentElement.scrollWidth>innerWidth+2,
        cgpa_mentions:[...document.body.innerText.matchAll(/CGPA\s*[:=-]?\s*(\d+(?:\.\d+)?)/gi)]
            .slice(0,5).map(m=>m[1]),
        profile_links:anchors.filter(h=>/^https:\/\/(www\.)?(github|linkedin)\.com\//i.test(h))
            .map(h=>h.split(/[?#]/)[0]).slice(0,15),
        has_email:anchors.some(h=>h.startsWith("mailto:")),
        resume_link:anchors.some(h=>/resume|curriculum|\.pdf/i.test(h)),
        has_github:anchors.some(h=>/^https:\/\/(www\.)?github\.com\//i.test(h)),
        has_linkedin:anchors.some(h=>/^https:\/\/(www\.)?linkedin\.com\//i.test(h)),
        duplicate_links:anchors.length-new Set(anchors).size};
}"""


def error_kind(message: str):
    for key, kind in [
        ("SSL", "tls"),
        ("CERT", "tls"),
        ("DNS", "dns"),
        ("NAME_NOT_RESOLVED", "dns"),
        ("TIMEOUT", "timeout"),
        ("CONNECTION", "connection"),
    ]:
        if key in message.upper():
            return kind
    return "browser_or_network" if message else None


async def measure(url: str, portfolio: bool = False, check_links: bool = True) -> dict:
    if get_settings().kill_switch:
        return {"status": "blocked"}
    target = await app_url(normalize(url)[0])
    results: dict = {}
    for mode in ["desktop", "mobile"] if portfolio else ["desktop"]:
        observations = []
        for attempt in range(2):
            try:
                r = await run_smoke_test(target, "lab_" + mode)
            except TimeoutError:
                r = {"error": "timeout"}
            transient = bool(r.get("asset_failures") or r.get("error"))
            network = bool(r.get("network_errors") or r.get("pending_requests"))
            observations.append(
                dict(
                    metrics=r.get("metrics"),
                    network_errors=r.get("network_errors", 0),
                    open_status_polls=r.get("open_status_polls", 0),
                    pending_requests=r.get("pending_requests", 0),
                    dependencies=r.get("dependencies", []),
                    error_kind=error_kind(str(r.get("error", ""))),
                    attempts=r.get("attempts", 1),
                    failed_assets=len(r.get("asset_failures", [])),
                    rendered=r.get("rendered_ok", False),
                    page_errors=r.get("page_errors", 0),
                    api_errors=r.get("api_errors", 0),
                    diagnosis="network_or_browser_unverified"
                    if transient
                    else "runtime_errors"
                    if r.get("api_errors") or r.get("page_errors") or r.get("runtime_error")
                    else "network_or_browser_unverified"
                    if network
                    else "rendered"
                    if r.get("rendered_ok")
                    else "unverified",
                )
            )
            if not transient or attempt or r.get("asset_failures"):
                break
            await asyncio.sleep(1)
        results[mode] = observations
    if portfolio and check_links:
        links = await check_page_links(target, limit=50, rendered=True)
        results["links"] = {
            k: links[k]
            for k in ("links_checked", "broken", "unverified", "rendered", "error")
            if k in links
        }
    return results


def compare_pages(pages: dict) -> dict:
    observed: dict[str, set[str]] = {"github": set(), "linkedin": set(), "cgpa": set()}
    incomplete = []
    for url, page in pages.items():
        for mode in ("desktop", "mobile"):
            sample = page[mode][-1]
            metrics = sample.get("metrics")
            if (
                not metrics
                or not sample["rendered"]
                or sample["diagnosis"] == "network_or_browser_unverified"
            ):
                incomplete.append({"url": url, "mode": mode})
                continue
            for value in metrics["cgpa_mentions"]:
                observed["cgpa"].add(value.rstrip("0").rstrip(".") if "." in value else value)
            for href in metrics["profile_links"]:
                m = re.fullmatch(
                    r"https://(?:www\.)?(github\.com/|linkedin\.com/in/)([\w-]+)/?",
                    href.lower(),
                    re.ASCII,
                )
                if m:
                    provider = m[1].split(".")[0]
                    if provider == "github" and m[2] in (
                        "login",
                        "signup",
                        "explore",
                        "topics",
                        "features",
                        "settings",
                        "marketplace",
                        "pricing",
                        "orgs",
                        "about",
                        "search",
                        "issues",
                        "pulls",
                        "sponsors",
                    ):
                        continue
                    observed[provider].add(m[2])
    return {
        "observed": {k: sorted(v) for k, v in observed.items()},
        "review": [k for k, v in observed.items() if len(v) > 1],
        "incomplete": incomplete,
    }


async def portfolio_report(url: str, comparison_urls: list[str] | None, check_links: bool) -> dict:
    if get_settings().kill_switch:
        return {"status": "blocked"}
    if len(comparison_urls or []) > 2:
        raise ValueError("At most two comparison URLs are supported")
    targets = dict.fromkeys(normalize(u)[0] for u in [url, *(comparison_urls or [])])
    pages = {}
    for target in targets:
        page = await measure(target, True, check_links)
        if page.get("status") == "blocked":
            return page
        pages[target] = page
    primary, *others = pages
    return {
        **pages[primary],
        "comparisons": {u: pages[u] for u in others},
        "consistency": compare_pages(pages),
    }
