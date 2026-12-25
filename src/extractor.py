"""Clean HTML-to-Markdown extraction and metadata parsing."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag
from markdownify import MarkdownConverter

REMOVE_TAGS = (
    "script", "style", "noscript", "svg", "iframe", "canvas",
    "nav", "footer", "aside", "form", "button",
)
REMOVE_ROLES = ("navigation", "banner", "contentinfo", "complementary", "search", "dialog")
BOILERPLATE_CLASS_RE = re.compile(
    r"(cookie|consent|sidebar|toc|breadcrumb|pagination|footer|navbar|nav-bar|menu|modal|popup|banner|advert|promo|edit-page)",
    re.IGNORECASE,
)
MAIN_SELECTORS = (
    "main",
    "article",
    "[role='main']",
    ".md-content",
    ".document",
    ".docs-content",
    "#main-content",
    "#content",
    ".content",
)
MULTI_BLANK_RE = re.compile(r"\n{3,}")
TRAILING_WS_RE = re.compile(r"[ \t]+\n")
PERMALINK_ANCHOR_RE = re.compile(r"\s*\[(?:¶|#|§|🔗)?\]\(#[^)]*\)")


def _clean_heading_text(text: str) -> str:
    return PERMALINK_ANCHOR_RE.sub("", text).strip()


def _clean_markdown_headings(md: str) -> str:
    cleaned_lines: list[str] = []
    in_fence = False
    for line in md.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            cleaned_lines.append(line)
            continue
        if not in_fence and re.match(r"^#{1,6}\s+", line):
            line = PERMALINK_ANCHOR_RE.sub("", line).rstrip()
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines)



@dataclass(slots=True)
class ExtractedPage:
    title: str
    description: str
    canonical_url: str
    language: str
    markdown: str
    headings: list[dict[str, object]]
    word_count: int
    char_count: int
    estimated_tokens: int
    content_hash: str


class _CleanMarkdownConverter(MarkdownConverter):
    """MarkdownConverter with fenced code block language preservation."""

    def convert_pre(self, el: Tag, text: str, parent_tags: set[str]) -> str:
        if not text:
            return ""
        code_el = el.find("code")
        lang = ""
        if isinstance(code_el, Tag):
            for cls in code_el.get("class") or []:
                if cls.startswith("language-"):
                    lang = cls[len("language-"):]
                    break
                if cls.startswith("lang-"):
                    lang = cls[len("lang-"):]
                    break
            raw_code = code_el.get_text()
        else:
            raw_code = el.get_text()
        raw_code = raw_code.strip("\n")
        return f"\n\n```{lang}\n{raw_code}\n```\n\n"


def estimate_tokens(text: str) -> int:
    """Fast, dependency-free token count estimate (~4 chars per token)."""
    if not text:
        return 0
    return max(1, round(len(text) / 4))


def _extract_headings(markdown: str) -> list[dict[str, object]]:
    headings: list[dict[str, object]] = []
    in_fence = False
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{1,6})\s+(.+?)\s*#*$", stripped)
        if m:
            headings.append({"level": len(m.group(1)), "text": _clean_heading_text(m.group(2))})
    return headings


def extract_markdown_from_plain(url: str, text: str) -> ExtractedPage:
    """Handle direct .md or .txt resources (e.g. from llms.txt)."""
    md = _clean_markdown_headings(MULTI_BLANK_RE.sub("\n\n", TRAILING_WS_RE.sub("\n", text.replace("\r\n", "\n"))).strip())
    headings = _extract_headings(md)
    title = str(headings[0]["text"]) if headings else url.rsplit("/", 1)[-1] or url
    words = len(md.split())
    return ExtractedPage(
        title=title,
        description="",
        canonical_url=url,
        language="",
        markdown=md,
        headings=headings,
        word_count=words,
        char_count=len(md),
        estimated_tokens=estimate_tokens(md),
        content_hash=hashlib.sha256(md.encode("utf-8")).hexdigest(),
    )


def extract_markdown_from_html(url: str, html: str) -> ExtractedPage:
    """Extract clean main-content Markdown and metadata from an HTML document."""
    soup = BeautifulSoup(html, "lxml")

    # Metadata before pruning
    title_tag = soup.find("title")
    title = title_tag.get_text(" ", strip=True) if title_tag else ""
    desc_tag = soup.find("meta", attrs={"name": "description"}) or soup.find(
        "meta", attrs={"property": "og:description"}
    )
    description = str(desc_tag.get("content", "")).strip() if isinstance(desc_tag, Tag) else ""

    canonical_tag = soup.find("link", attrs={"rel": "canonical"})
    canonical_url = (
        urljoin(url, str(canonical_tag.get("href", "")).strip())
        if isinstance(canonical_tag, Tag) and canonical_tag.get("href")
        else url
    )

    html_tag = soup.find("html")
    language = str(html_tag.get("lang", "")).strip() if isinstance(html_tag, Tag) else ""

    # Select main content root first
    root: Tag | None = None
    for sel in MAIN_SELECTORS:
        candidate = soup.select_one(sel)
        if candidate is not None and len(candidate.get_text(" ", strip=True)) >= 80:
            root = candidate
            break
    if root is None:
        root = soup.body if soup.body is not None else soup

    # Remove unwanted tags and boilerplate containers inside root
    for tag_name in REMOVE_TAGS:
        for el in root.find_all(tag_name):
            el.decompose()

    for el in list(root.find_all(True)):
        if not isinstance(el, Tag) or el.attrs is None:
            continue
        role = str(el.get("role", "")).lower()
        if role in REMOVE_ROLES:
            el.decompose()
            continue
        if el.name in ("div", "section", "header"):
            cls_str = " ".join(el.get("class") or [])
            el_id = str(el.get("id") or "")
            if BOILERPLATE_CLASS_RE.search(f"{cls_str} {el_id}"):
                # Avoid deleting the root itself or huge main containers
                if el is not root and len(el.get_text(" ", strip=True)) < 1500:
                    el.decompose()

    # Resolve relative links to absolute URLs
    for a in root.find_all("a", href=True):
        href = str(a["href"]).strip()
        if href and not href.startswith(("#", "mailto:", "javascript:")):
            a["href"] = urljoin(url, href)

    # Convert to clean Markdown
    converter = _CleanMarkdownConverter(heading_style="ATX", bullets="-")
    raw_md = converter.convert_soup(root)
    md = raw_md.replace("\r\n", "\n")
    md = TRAILING_WS_RE.sub("\n", md)
    md = _clean_markdown_headings(MULTI_BLANK_RE.sub("\n\n", md).strip())

    headings = _extract_headings(md)
    if not title and headings:
        title = str(headings[0]["text"])

    words = len(md.split())
    return ExtractedPage(
        title=title or url,
        description=description,
        canonical_url=canonical_url,
        language=language,
        markdown=md,
        headings=headings,
        word_count=words,
        char_count=len(md),
        estimated_tokens=estimate_tokens(md),
        content_hash=hashlib.sha256(md.encode("utf-8")).hexdigest(),
    )
