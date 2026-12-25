# Sitemap & Docs to RAG Markdown Chunks

Auto-discover documentation pages from **`llms.txt`**, **`sitemap.xml`** (including nested sitemap indexes & `.xml.gz`), or explicit start URLs, and convert them into **clean LLM-ready Markdown** and **heading-aware RAG chunks** with SHA-256 content hashes and token estimates.

Built with pure async HTTP (no slow, memory-hungry headless browser) — **runs smoothly in 256–512 MB RAM** at a fraction of the compute cost of browser-based crawlers.

## Why use this Actor?

- **Automatic `llms.txt` + `sitemap.xml` discovery**: Point it at any docs root URL (e.g. `https://fastapi.tiangolo.com`) and it automatically checks `/llms.txt`, `/robots.txt` Sitemap directives, and `/sitemap.xml`.
- **Incremental RAG syncing**: Filter by sitemap `<lastmod>` (`modifiedAfter`) and track page changes with deterministic **SHA-256 `contentHash`** so you only re-embed changed pages.
- **Heading-aware RAG chunking**: Splits Markdown on ATX headings (`#`, `##`, `###`) and paragraph boundaries without breaking fenced code blocks, attaching a live `headingHierarchy` breadcrumb (e.g. `Tutorial > First Steps > Step 1`) and deterministic `chunkId` to every chunk.
- **Direct Vector DB output**: Choose `outputMode: "pages"` (1 row per page with `chunks[]`) or `outputMode: "chunks"` (1 flat row per chunk ready to upsert into Pinecone, Qdrant, Weaviate, pgvector, LangChain, or LlamaIndex).
- **Ultra-low cost & polite crawling**: Pure async `httpx` with configurable concurrency, exponential backoff retries, and optional `robots.txt` compliance.

## Use Cases

- Building **RAG knowledge bases** from product documentation, developer portals, and help centers.
- Feeding fresh docs into **AI agents, MCP servers, and coding assistants**.
- Running **scheduled incremental syncs** that detect changed pages via `lastmod` and `contentHash`.
- Auditing documentation token budgets before ingesting into LLM context windows.

## Input Parameters

| Field | Type | Default | Description |
| --- | --- | --- | --- |
| `startUrls` | array | Required | Website roots, docs URLs, `sitemap.xml` URLs, or `llms.txt` URLs |
| `discoveryMode` | string | `"auto"` | `auto` (`llms.txt` → `sitemap.xml` → direct), `llms_txt`, `sitemap`, or `urls_only` |
| `includePatterns` | string[] | `[]` | Optional regex patterns; only matching URLs are extracted |
| `excludePatterns` | string[] | `[]` | Optional regex patterns to skip (e.g. localized paths) |
| `modifiedAfter` | string | `""` | Optional `YYYY-MM-DD` cutoff for sitemap `<lastmod>` incremental runs |
| `maxPages` | integer | `50` | Maximum number of pages to extract (1–10,000) |
| `outputMode` | string | `"pages"` | `"pages"` (1 row/page) or `"chunks"` (1 flat row/chunk) |
| `chunkSizeTokens` | integer | `500` | Target max tokens per RAG chunk |
| `chunkOverlapTokens` | integer | `50` | Token overlap between consecutive chunks |
| `includeRawMarkdown` | boolean | `true` | Include full page Markdown in `pages` mode |
| `respectRobotsTxt` | boolean | `true` | Honor `robots.txt` disallow rules |
| `maxConcurrency` | integer | `8` | Concurrent HTTP requests (1–25) |
| `requestTimeoutSecs` | integer | `20` | Per-request timeout in seconds |

## Example Input

```json
{
  "startUrls": [{ "url": "https://fastapi.tiangolo.com" }],
  "discoveryMode": "auto",
  "includePatterns": ["/tutorial/"],
  "excludePatterns": ["/es/", "/zh/", "/de/", "/fr/", "/ja/", "/ko/", "/pt/", "/ru/"],
  "maxPages": 20,
  "outputMode": "pages",
  "chunkSizeTokens": 500,
  "chunkOverlapTokens": 50
}
```

## Example Output (`pages` mode)

```json
{
  "url": "https://fastapi.tiangolo.com/tutorial/first-steps/",
  "sourceUrl": "https://fastapi.tiangolo.com/tutorial/first-steps/",
  "title": "First Steps - FastAPI",
  "description": "FastAPI framework, high performance, easy to learn, fast to code, ready for production",
  "language": "en",
  "discoverySource": "sitemap",
  "lastmod": "2026-12-01",
  "wordCount": 842,
  "charCount": 5120,
  "estimatedTokens": 1280,
  "contentHash": "9f86d081884c7d659a2feaa0c55ad015...",
  "headings": [
    { "level": 1, "text": "First Steps" },
    { "level": 2, "text": "Run it" }
  ],
  "chunkCount": 3,
  "chunks": [
    {
      "chunkId": "a1b2c3d4e5f60718",
      "chunkIndex": 0,
      "totalChunks": 3,
      "headingHierarchy": "First Steps",
      "text": "# First Steps\n\nThe simplest FastAPI file could look like this...",
      "wordCount": 290,
      "estimatedTokens": 485
    }
  ],
  "markdown": "# First Steps\n\n...",
  "fetchedAt": "2026-12-25T10:40:00+00:00"
}
```

## Pricing

Recommended **Pay-Per-Event (PPE)** pricing: **$1.00 per 1,000 pages extracted ($0.001 / page)** with no Actor start fee — ~17% cheaper than general browser-based Markdown crawlers while delivering specialized `llms.txt`, sitemap incremental sync, and heading-aware RAG chunks.
