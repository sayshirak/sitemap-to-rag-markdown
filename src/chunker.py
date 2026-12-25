"""Heading-aware, token-budgeted RAG Markdown chunker."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .extractor import estimate_tokens

HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*$")


@dataclass(slots=True)
class RagChunk:
    chunk_id: str
    chunk_index: int
    total_chunks: int
    heading_hierarchy: str
    text: str
    word_count: int
    estimated_tokens: int


def _split_into_blocks(markdown: str) -> list[tuple[str, str]]:
    """Split markdown into (heading_hierarchy, block_text) pairs, preserving fenced code blocks."""
    lines = markdown.splitlines()
    heading_stack: list[tuple[int, str]] = []
    blocks: list[tuple[str, str]] = []

    buf: list[str] = []
    in_fence = False

    def flush() -> None:
        if not buf:
            return
        text = "\n".join(buf).strip()
        if text:
            hierarchy = " > ".join(h[1] for h in heading_stack)
            blocks.append((hierarchy, text))
        buf.clear()

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            buf.append(line)
            continue

        if not in_fence:
            m = HEADING_RE.match(stripped)
            if m:
                flush()
                level = len(m.group(1))
                text = m.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, text))
                buf.append(line)
                continue

            if stripped == "":
                flush()
                continue

        buf.append(line)

    flush()
    return blocks


def chunk_markdown(
    url: str,
    markdown: str,
    chunk_size_tokens: int = 500,
    chunk_overlap_tokens: int = 50,
) -> list[RagChunk]:
    """Split Markdown into heading-aware RAG chunks within a token budget."""
    if not markdown.strip():
        return []

    blocks = _split_into_blocks(markdown)
    if not blocks:
        return []

    max_chars = max(200, chunk_size_tokens * 4)
    overlap_chars = max(0, min(chunk_overlap_tokens * 4, max_chars // 2))

    raw_chunks: list[tuple[str, str]] = []
    current_parts: list[str] = []
    current_len = 0
    current_hierarchy = blocks[0][0]

    for hierarchy, block in blocks:
        block_len = len(block)

        # If adding this block exceeds budget and we already have content, emit chunk
        if current_parts and (current_len + block_len + 2 > max_chars):
            chunk_text = "\n\n".join(current_parts).strip()
            raw_chunks.append((current_hierarchy, chunk_text))

            # Carry trailing overlap into next chunk
            if overlap_chars > 0 and len(chunk_text) > overlap_chars:
                tail = chunk_text[-overlap_chars:].lstrip()
                current_parts = [tail] if tail else []
                current_len = len(tail)
            else:
                current_parts = []
                current_len = 0
            current_hierarchy = hierarchy

        # If a single block itself is larger than max_chars, hard-split cleanly on whitespace
        if block_len > max_chars:
            start = 0
            while start < block_len:
                end = min(block_len, start + max_chars)
                if end < block_len:
                    ws = block.rfind(" ", start, end)
                    if ws > start + max_chars // 2:
                        end = ws
                piece = block[start:end].strip()
                if piece:
                    if current_parts and (current_len + len(piece) + 2 <= max_chars):
                        current_parts.append(piece)
                        current_len += len(piece) + 2
                    else:
                        if current_parts:
                            raw_chunks.append((current_hierarchy, "\n\n".join(current_parts).strip()))
                            current_parts = []
                            current_len = 0
                        raw_chunks.append((hierarchy, piece))
                start = max(end, start + 1)
            current_hierarchy = hierarchy
            continue

        if not current_parts:
            current_hierarchy = hierarchy
        current_parts.append(block)
        current_len += block_len + 2

    if current_parts:
        raw_chunks.append((current_hierarchy, "\n\n".join(current_parts).strip()))

    total = len(raw_chunks)
    result: list[RagChunk] = []
    for idx, (hierarchy, text) in enumerate(raw_chunks):
        chunk_id = hashlib.sha256(f"{url}:{idx}".encode("utf-8")).hexdigest()[:16]
        result.append(
            RagChunk(
                chunk_id=chunk_id,
                chunk_index=idx,
                total_chunks=total,
                heading_hierarchy=hierarchy,
                text=text,
                word_count=len(text.split()),
                estimated_tokens=estimate_tokens(text),
            )
        )
    return result
