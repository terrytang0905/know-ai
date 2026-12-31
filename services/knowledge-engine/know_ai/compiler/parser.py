"""Structure-preserving Markdown and table parser/chunker."""

from __future__ import annotations

import re
from typing import Iterable

from know_ai.models import CompiledChunk, DocumentEnvelope

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")


def _is_table_row(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2


class MarkdownStructureParser:
    """Parses Markdown into heading-scoped prose chunks and header-intact table chunks."""

    def __init__(self, max_prose_chars: int = 900, max_table_rows: int = 12) -> None:
        self.max_prose_chars = max(200, max_prose_chars)
        self.max_table_rows = max(2, max_table_rows)

    def compile_document(self, envelope: DocumentEnvelope) -> list[CompiledChunk]:
        lines = envelope.raw_content.splitlines()
        heading_stack: list[tuple[int, str]] = []
        raw_units: list[tuple[str, str, str]] = []  # (section_path, chunk_type, text)

        prose_buf: list[str] = []

        def current_path() -> str:
            if not heading_stack:
                return envelope.metadata.get("title") or envelope.doc_id
            return " > ".join(title for _, title in heading_stack)

        def flush_prose() -> None:
            nonlocal prose_buf
            joined = "\n".join(prose_buf).strip()
            prose_buf = []
            if not joined:
                return
            section = current_path()
            for part in self._split_prose(joined):
                raw_units.append((section, "text", part))

        i = 0
        n = len(lines)
        while i < n:
            line = lines[i]
            m_head = _HEADING_RE.match(line)
            if m_head:
                flush_prose()
                level = len(m_head.group(1))
                title = m_head.group(2).strip()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, title))
                i += 1
                continue

            # Detect Markdown table: header row + separator row (+ 0 or more body rows)
            if i + 1 < n and _is_table_row(line) and _TABLE_SEP_RE.match(lines[i + 1]):
                flush_prose()
                header_line = line.strip()
                sep_line = lines[i + 1].strip()
                i += 2
                body_rows: list[str] = []
                while i < n and _is_table_row(lines[i]):
                    body_rows.append(lines[i].strip())
                    i += 1
                section = current_path()
                for tbl_text in self._split_table(header_line, sep_line, body_rows):
                    raw_units.append((section, "table", tbl_text))
                continue

            prose_buf.append(line)
            i += 1

        flush_prose()

        # If document had only headings or was nearly empty, keep fallback unit
        if not raw_units and envelope.raw_content.strip():
            raw_units.append((current_path(), "text", envelope.raw_content.strip()))

        chunks: list[CompiledChunk] = []
        for idx, (section_path, chunk_type, text) in enumerate(raw_units):
            chunks.append(
                CompiledChunk(
                    chunk_id=f"{envelope.doc_id}::{idx:03d}",
                    doc_id=envelope.doc_id,
                    doc_family=envelope.doc_family,
                    tenant_id=envelope.tenant_id,
                    acl_scopes=list(envelope.acl_scopes),
                    version=envelope.version,
                    effective_at=envelope.effective_at,
                    expires_at=envelope.expires_at,
                    content_hash=envelope.content_hash,
                    section_path=section_path,
                    chunk_type=chunk_type,
                    text=text,
                    source=envelope.source,
                    metadata=dict(envelope.metadata),
                )
            )
        return chunks

    def _split_prose(self, text: str) -> Iterable[str]:
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        if not paragraphs:
            return []
        out: list[str] = []
        buf: list[str] = []
        buf_len = 0
        for p in paragraphs:
            if len(p) > self.max_prose_chars:
                if buf:
                    out.append("\n\n".join(buf))
                    buf = []
                    buf_len = 0
                # Split oversized paragraph at sentence boundaries
                sentences = re.split(r"(?<=[。！？.!?])\s+", p)
                s_buf: list[str] = []
                s_len = 0
                for s in sentences:
                    if s_len + len(s) + 1 > self.max_prose_chars and s_buf:
                        out.append(" ".join(s_buf))
                        s_buf = [s]
                        s_len = len(s)
                    else:
                        s_buf.append(s)
                        s_len += len(s) + 1
                if s_buf:
                    out.append(" ".join(s_buf))
                continue

            if buf_len + len(p) + 2 > self.max_prose_chars and buf:
                out.append("\n\n".join(buf))
                buf = [p]
                buf_len = len(p)
            else:
                buf.append(p)
                buf_len += len(p) + 2
        if buf:
            out.append("\n\n".join(buf))
        return out

    def _split_table(self, header: str, sep: str, rows: list[str]) -> list[str]:
        """Keep table headers attached to every chunk; never emit orphan table rows."""
        if not rows:
            return [f"{header}\n{sep}"]
        tables: list[str] = []
        for start in range(0, len(rows), self.max_table_rows):
            slice_rows = rows[start : start + self.max_table_rows]
            tables.append("\n".join([header, sep, *slice_rows]))
        return tables
