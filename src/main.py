"""Main entry point for Sitemap & Docs to RAG Markdown Chunks Actor."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
from apify import Actor

from .chunker import chunk_markdown
from .discovery import (
    USER_AGENT,
    DiscoveredUrl,
    discover_from_llms_txt,
    discover_from_sitemaps,
    fetch_robots_txt,
    filter_discovered_urls,
)
from .extractor import extract_markdown_from_html, extract_markdown_from_plain


def _extract_start_urls(raw_items: Any) -> list[str]:
    urls: list[str] = []
    if not isinstance(raw_items, list):
        return urls
    for item in raw_items:
        if isinstance(item, str) and item.strip():
            urls.append(item.strip())
        elif isinstance(item, dict) and isinstance(item.get("url"), str) and item["url"].strip():
            urls.append(item["url"].strip())
    return urls


async def _fetch_with_retry(
    client: httpx.AsyncClient,
    url: str,
    max_retries: int = 3,
) -> httpx.Response | None:
    delay = 0.6
    for attempt in range(max_retries):
        try:
            resp = await client.get(url)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                await asyncio.sleep(delay * (2**attempt))
                continue
            return resp
        except httpx.HTTPError:
            if attempt < max_retries - 1:
                await asyncio.sleep(delay * (2**attempt))
                continue
            return None
    return None


async def main() -> None:
    async with Actor:
        actor_input = await Actor.get_input() or {}

        start_urls = _extract_start_urls(actor_input.get("startUrls"))
        if not start_urls:
            await Actor.fail(status_message="Input 'startUrls' is required and must contain at least one valid URL.")
            return

        discovery_mode = str(actor_input.get("discoveryMode", "auto"))
        include_patterns = list(actor_input.get("includePatterns") or [])
        exclude_patterns = list(actor_input.get("excludePatterns") or [])
        modified_after = str(actor_input.get("modifiedAfter") or "").strip() or None
        max_pages = max(1, min(10000, int(actor_input.get("maxPages", 50))))
        output_mode = str(actor_input.get("outputMode", "pages"))
        chunk_size_tokens = max(50, min(8000, int(actor_input.get("chunkSizeTokens", 500))))
        chunk_overlap_tokens = max(0, min(1000, int(actor_input.get("chunkOverlapTokens", 50))))
        include_raw_markdown = bool(actor_input.get("includeRawMarkdown", True))
        respect_robots_txt = bool(actor_input.get("respectRobotsTxt", True))
        max_concurrency = max(1, min(25, int(actor_input.get("maxConcurrency", 8))))
        timeout_secs = max(5, min(120, int(actor_input.get("requestTimeoutSecs", 20))))

        Actor.log.info(
            f"Starting extraction: startUrls={len(start_urls)}, discoveryMode={discovery_mode}, "
            f"maxPages={max_pages}, outputMode={output_mode}, chunkSizeTokens={chunk_size_tokens}"
        )

        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/markdown,text/plain,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }

        timeout = httpx.Timeout(timeout_secs, connect=10.0)
        limits = httpx.Limits(max_connections=max_concurrency * 2, max_keepalive_connections=max_concurrency)

        async with httpx.AsyncClient(
            headers=headers,
            timeout=timeout,
            limits=limits,
            follow_redirects=True,
        ) as client:
            # Step 1: Discover candidate URLs & load robots.txt per origin
            robot_parsers: dict[str, Any] = {}
            all_discovered: list[DiscoveredUrl] = []

            for start_url in start_urls:
                parsed = urlparse(start_url)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    Actor.log.warning(f"Skipping invalid start URL: {start_url}")
                    continue

                origin = f"{parsed.scheme}://{parsed.netloc}"
                if origin not in robot_parsers:
                    rp, robots_sitemaps = await fetch_robots_txt(client, origin)
                    robot_parsers[origin] = rp
                else:
                    robots_sitemaps = []

                if discovery_mode == "urls_only":
                    all_discovered.append(DiscoveredUrl(url=start_url, discovery_source="direct"))
                    continue

                site_found: list[DiscoveredUrl] = []

                # Explicit sitemap URL
                if start_url.lower().endswith((".xml", ".xml.gz")):
                    site_found = await discover_from_sitemaps(client, [start_url])
                    Actor.log.info(f"Discovered {len(site_found)} URLs from sitemap {start_url}")
                else:
                    # Try llms.txt first when mode is auto or llms_txt
                    if discovery_mode in ("auto", "llms_txt"):
                        site_found = await discover_from_llms_txt(client, start_url)
                        if site_found:
                            Actor.log.info(f"Discovered {len(site_found)} URLs from llms.txt at {origin}")

                    # Try sitemap.xml when mode is sitemap, or auto fallback when llms.txt had no results
                    if not site_found and discovery_mode in ("auto", "sitemap"):
                        sm_candidates = robots_sitemaps or [
                            f"{origin}/sitemap.xml",
                            f"{origin}/sitemap_index.xml",
                        ]
                        site_found = await discover_from_sitemaps(client, sm_candidates)
                        if site_found:
                            Actor.log.info(f"Discovered {len(site_found)} URLs from sitemaps at {origin}")

                    # Final fallback: crawl the start URL directly
                    if not site_found:
                        Actor.log.info(f"No llms.txt or sitemap URLs found for {start_url}; falling back to direct URL")
                        site_found = [DiscoveredUrl(url=start_url, discovery_source="direct")]

                all_discovered.extend(site_found)

            targets = filter_discovered_urls(
                items=all_discovered,
                include_patterns=include_patterns,
                exclude_patterns=exclude_patterns,
                modified_after=modified_after,
                robot_parsers=robot_parsers,
                respect_robots_txt=respect_robots_txt,
                max_pages=max_pages,
            )

            Actor.log.info(
                f"Discovery complete: {len(all_discovered)} raw URLs -> {len(targets)} filtered target pages."
            )

            if not targets:
                Actor.log.warning("No URLs matched the filters. Exiting with 0 records.")
                return

            # Step 2: Fetch, extract Markdown, and chunk concurrently
            sem = asyncio.Semaphore(max_concurrency)
            stats = {"succeeded": 0, "failed": 0, "total_chunks": 0, "total_tokens": 0}

            async def process_target(target: DiscoveredUrl) -> None:
                async with sem:
                    resp = await _fetch_with_retry(client, target.url)
                    if resp is None or resp.status_code >= 400:
                        status = resp.status_code if resp is not None else "NETWORK_ERROR"
                        Actor.log.warning(f"Failed to fetch {target.url} (status={status})")
                        stats["failed"] += 1
                        return

                    ctype = resp.headers.get("content-type", "").lower()
                    final_url = str(resp.url)
                    if "text/markdown" in ctype or "text/plain" in ctype or final_url.lower().endswith((".md", ".txt")):
                        extracted = extract_markdown_from_plain(final_url, resp.text)
                    elif "html" in ctype or "<html" in resp.text[:500].lower():
                        extracted = extract_markdown_from_html(final_url, resp.text)
                    else:
                        Actor.log.warning(f"Skipping non-text content-type '{ctype}' at {target.url}")
                        stats["failed"] += 1
                        return

                    if not extracted.markdown:
                        Actor.log.warning(f"Empty extracted content at {target.url}")
                        stats["failed"] += 1
                        return

                    chunks = chunk_markdown(
                        url=extracted.canonical_url,
                        markdown=extracted.markdown,
                        chunk_size_tokens=chunk_size_tokens,
                        chunk_overlap_tokens=chunk_overlap_tokens,
                    )
                    fetched_at = datetime.now(timezone.utc).isoformat()

                    chunk_dicts = [
                        {
                            "chunkId": c.chunk_id,
                            "chunkIndex": c.chunk_index,
                            "totalChunks": c.total_chunks,
                            "headingHierarchy": c.heading_hierarchy,
                            "text": c.text,
                            "wordCount": c.word_count,
                            "estimatedTokens": c.estimated_tokens,
                        }
                        for c in chunks
                    ]

                    if output_mode == "chunks":
                        rows = [
                            {
                                **cd,
                                "url": extracted.canonical_url,
                                "sourceUrl": target.url,
                                "title": extracted.title,
                                "discoverySource": target.discovery_source,
                                "lastmod": target.lastmod,
                                "contentHash": extracted.content_hash,
                                "fetchedAt": fetched_at,
                            }
                            for cd in chunk_dicts
                        ]
                        if rows:
                            await Actor.push_data(rows)
                    else:
                        record: dict[str, Any] = {
                            "url": extracted.canonical_url,
                            "sourceUrl": target.url,
                            "title": extracted.title,
                            "description": extracted.description,
                            "language": extracted.language,
                            "discoverySource": target.discovery_source,
                            "lastmod": target.lastmod,
                            "wordCount": extracted.word_count,
                            "charCount": extracted.char_count,
                            "estimatedTokens": extracted.estimated_tokens,
                            "contentHash": extracted.content_hash,
                            "headings": extracted.headings,
                            "chunkCount": len(chunk_dicts),
                            "chunks": chunk_dicts,
                            "fetchedAt": fetched_at,
                        }
                        if include_raw_markdown:
                            record["markdown"] = extracted.markdown
                        await Actor.push_data(record)

                    stats["succeeded"] += 1
                    stats["total_chunks"] += len(chunk_dicts)
                    stats["total_tokens"] += extracted.estimated_tokens

            await asyncio.gather(*(process_target(t) for t in targets))

            Actor.log.info(
                f"Done! Succeeded={stats['succeeded']}, Failed={stats['failed']}, "
                f"TotalChunks={stats['total_chunks']}, TotalEstTokens={stats['total_tokens']}"
            )
