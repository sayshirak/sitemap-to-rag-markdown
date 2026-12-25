"""URL discovery from llms.txt, robots.txt, and XML sitemaps."""

from __future__ import annotations

import gzip
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

USER_AGENT = "SitemapToRagMarkdownBot/1.0 (+https://apify.com/store)"
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]+\]\((https?://[^\s)]+|/[^\s)]+)\)")
BARE_URL_RE = re.compile(r'(?<![\(\[])(https?://[^\s<>)"\'\\]+)')
SKIP_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".ico", ".bmp",
    ".pdf", ".zip", ".tar", ".gz", ".mp4", ".mp3", ".wav", ".avi",
    ".css", ".js", ".woff", ".woff2", ".ttf", ".eot", ".xml", ".json",
)


@dataclass(slots=True)
class DiscoveredUrl:
    url: str
    discovery_source: str
    lastmod: str | None = None


def _normalize_url(raw_url: str) -> str | None:
    parsed = urlparse(raw_url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    # Drop fragments; keep query only if present
    cleaned = parsed._replace(fragment="").geturl()
    return cleaned


def _is_crawlable_page(url: str) -> bool:
    path = urlparse(url).path.lower()
    return not any(path.endswith(ext) for ext in SKIP_EXTENSIONS)


def _origin(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}"


def _parse_iso_date(value: str | None) -> datetime | None:
    if not value:
        return None
    v = value.strip()
    for fmt in ("%Y-%m-%d", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ"):
        try:
            return datetime.strptime(v[:19], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


async def fetch_robots_txt(
    client: httpx.AsyncClient,
    origin: str,
) -> tuple[RobotFileParser | None, list[str]]:
    """Fetch robots.txt and return (RobotFileParser, list of Sitemap URLs)."""
    robots_url = f"{origin}/robots.txt"
    sitemaps: list[str] = []
    try:
        resp = await client.get(robots_url)
        if resp.status_code != 200 or not resp.text:
            return None, sitemaps
        rp = RobotFileParser()
        rp.set_url(robots_url)
        lines = resp.text.splitlines()
        rp.parse(lines)
        for line in lines:
            if line.lower().startswith("sitemap:"):
                sm = line.split(":", 1)[1].strip()
                if sm.startswith(("http://", "https://")):
                    sitemaps.append(sm)
        return rp, sitemaps
    except Exception:
        return None, sitemaps


async def discover_from_llms_txt(
    client: httpx.AsyncClient,
    start_url: str,
) -> list[DiscoveredUrl]:
    """Discover documentation URLs from /llms.txt (or explicit llms.txt URL)."""
    origin = _origin(start_url)
    llms_url = start_url if start_url.rstrip("/").endswith("llms.txt") else f"{origin}/llms.txt"
    try:
        resp = await client.get(llms_url)
        if resp.status_code != 200:
            return []
        ctype = resp.headers.get("content-type", "").lower()
        if "html" in ctype and "<html" in resp.text[:300].lower():
            return []
        text = resp.text
        found: list[DiscoveredUrl] = []
        seen: set[str] = set()
        candidates = list(MARKDOWN_LINK_RE.findall(text)) + list(BARE_URL_RE.findall(text))
        for raw in candidates:
            absolute = urljoin(origin, raw.rstrip(".,;:"))
            norm = _normalize_url(absolute)
            if not norm or norm in seen:
                continue
            # Allow .md/.txt pages listed in llms.txt as well as HTML pages
            if norm.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".zip")):
                continue
            seen.add(norm)
            found.append(DiscoveredUrl(url=norm, discovery_source="llms_txt"))
        return found
    except Exception:
        return []


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


async def discover_from_sitemaps(
    client: httpx.AsyncClient,
    sitemap_urls: Iterable[str],
    max_sitemaps: int = 30,
    max_urls: int = 20000,
) -> list[DiscoveredUrl]:
    """Recursively parse XML sitemaps and sitemap indexes (including .xml.gz)."""
    queue = list(dict.fromkeys(sitemap_urls))
    visited_sitemaps: set[str] = set()
    discovered: list[DiscoveredUrl] = []
    seen_urls: set[str] = set()

    while queue and len(visited_sitemaps) < max_sitemaps and len(discovered) < max_urls:
        sm_url = queue.pop(0)
        if sm_url in visited_sitemaps:
            continue
        visited_sitemaps.add(sm_url)

        try:
            resp = await client.get(sm_url)
            if resp.status_code != 200:
                continue
            raw_bytes = resp.content
            if sm_url.endswith(".gz") or resp.headers.get("content-encoding") == "gzip":
                try:
                    raw_bytes = gzip.decompress(raw_bytes)
                except OSError:
                    pass
            root = ET.fromstring(raw_bytes)
        except Exception:
            continue

        root_tag = _strip_ns(root.tag).lower()
        if root_tag == "sitemapindex":
            for child in root:
                if _strip_ns(child.tag).lower() != "sitemap":
                    continue
                loc_el = next((c for c in child if _strip_ns(c.tag).lower() == "loc"), None)
                if loc_el is not None and loc_el.text:
                    child_sm = loc_el.text.strip()
                    if child_sm not in visited_sitemaps:
                        queue.append(child_sm)
        elif root_tag == "urlset":
            for child in root:
                if _strip_ns(child.tag).lower() != "url":
                    continue
                loc_el = next((c for c in child if _strip_ns(c.tag).lower() == "loc"), None)
                lastmod_el = next((c for c in child if _strip_ns(c.tag).lower() == "lastmod"), None)
                if loc_el is None or not loc_el.text:
                    continue
                norm = _normalize_url(loc_el.text)
                if not norm or norm in seen_urls or not _is_crawlable_page(norm):
                    continue
                seen_urls.add(norm)
                lastmod = lastmod_el.text.strip() if (lastmod_el is not None and lastmod_el.text) else None
                discovered.append(
                    DiscoveredUrl(url=norm, discovery_source="sitemap", lastmod=lastmod)
                )
                if len(discovered) >= max_urls:
                    break

    return discovered


def filter_discovered_urls(
    items: list[DiscoveredUrl],
    include_patterns: list[str],
    exclude_patterns: list[str],
    modified_after: str | None,
    robot_parsers: dict[str, RobotFileParser | None],
    respect_robots_txt: bool,
    max_pages: int,
) -> list[DiscoveredUrl]:
    """Filter discovered URLs by regex patterns, lastmod date, robots.txt, and max_pages."""
    inc_res = [re.compile(p) for p in include_patterns if p.strip()]
    exc_res = [re.compile(p) for p in exclude_patterns if p.strip()]
    cutoff = _parse_iso_date(modified_after)

    filtered: list[DiscoveredUrl] = []
    seen: set[str] = set()

    for item in items:
        if item.url in seen:
            continue
        if inc_res and not any(r.search(item.url) for r in inc_res):
            continue
        if exc_res and any(r.search(item.url) for r in exc_res):
            continue
        if cutoff and item.lastmod:
            lm_dt = _parse_iso_date(item.lastmod)
            if lm_dt and lm_dt < cutoff:
                continue
        if respect_robots_txt:
            rp = robot_parsers.get(_origin(item.url))
            if rp is not None and not rp.can_fetch(USER_AGENT, item.url):
                continue
        seen.add(item.url)
        filtered.append(item)
        if len(filtered) >= max_pages:
            break

    return filtered
