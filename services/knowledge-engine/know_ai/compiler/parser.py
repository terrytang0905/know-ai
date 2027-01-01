"""Structure-preserving Markdown, TXT, CSV, and JSON document parser/chunker."""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
import re
from typing import Any, Iterable

from know_ai.models import CompiledChunk, DocumentEnvelope

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_TABLE_SEP_RE = re.compile(r"^\s*\|?(?:\s*:?-{3,}:?\s*\|)+\s*:?-{3,}:?\s*\|?\s*$")
_TXT_UNDERLINE_RE = re.compile(r"^([=-])\1{2,}\s*$")
_TXT_SECTION_COLON_RE = re.compile(r"^([A-Z][A-Z0-9 /_-]{2,50}):\s*$")

SUPPORTED_UPLOAD_FORMATS = {"md", "markdown", "txt", "csv", "json"}


def _canonical_format(filename: str, format_hint: str | None = None) -> str:
    raw = (format_hint or "").strip().lower().lstrip(".")
    if not raw and filename:
        raw = Path(filename).suffix.lower().lstrip(".")
    if not raw:
        raise ValueError("Unable to determine document format; provide filename extension or format (.md, .txt, .csv, .json)")
    if raw not in SUPPORTED_UPLOAD_FORMATS:
        raise ValueError(
            f"Unsupported document format {raw!r}; supported formats are: md, markdown, txt, csv, json"
        )
    return "md" if raw == "markdown" else raw


def _escape_md_cell(value: str) -> str:
    cleaned = re.sub(r"\s+", " ", (value or "").strip())
    return cleaned.replace("|", "\\|")


def _title_from_filename(filename: str) -> str:
    stem = Path(filename).stem.strip() if filename else ""
    if not stem:
        return "Uploaded Document"
    return re.sub(r"[_-]+", " ", stem).strip() or "Uploaded Document"


def _txt_to_markdown(raw_text: str, title: str) -> str:
    """Convert structured plain text into heading-aware Markdown prose."""
    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").splitlines()
    out: list[str] = []
    has_h1 = any(_HEADING_RE.match(ln) for ln in lines)
    if not has_h1 and title:
        out.append(f"# {title}")
        out.append("")

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i].rstrip()
        # Setext-style heading (Title\n===== or Title\n-----)
        if i + 1 < n and line.strip() and _TXT_UNDERLINE_RE.match(lines[i + 1].strip()):
            lvl = "#" if lines[i + 1].strip().startswith("=") else "##"
            out.append(f"{lvl} {line.strip()}")
            out.append("")
            i += 2
            continue
        m_sec = _TXT_SECTION_COLON_RE.match(line.strip())
        if m_sec:
            out.append(f"## {m_sec.group(1).strip().title()}")
            out.append("")
            i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out).strip()


def _csv_to_markdown(raw_text: str, title: str) -> str:
    """Convert CSV content into a header-intact Markdown table for structure-preserving chunking."""
    reader = csv.reader(io.StringIO(raw_text.lstrip("\ufeff")))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        raise ValueError("CSV document contains no non-empty rows")
    headers = [_escape_md_cell(col) or f"column_{idx + 1}" for idx, col in enumerate(rows[0])]
    width = len(headers)
    header_line = "| " + " | ".join(headers) + " |"
    sep_line = "| " + " | ".join(["---"] * width) + " |"

    body_lines: list[str] = []
    for row in rows[1:]:
        padded = list(row[:width]) + [""] * max(0, width - len(row))
        body_lines.append("| " + " | ".join(_escape_md_cell(c) for c in padded) + " |")

    lines = [f"# {title}", "", header_line, sep_line, *body_lines]
    return "\n".join(lines).strip()


def _flatten_json_value(value: Any, prefix: str = "") -> list[str]:
    lines: list[str] = []
    if isinstance(value, dict):
        if not value:
            if prefix:
                lines.append(f"- **{prefix}**: {{}}")
            return lines
        for k, v in value.items():
            key_str = str(k).strip()
            full_key = f"{prefix}.{key_str}" if prefix else key_str
            if isinstance(v, (dict, list)):
                lines.extend(_flatten_json_value(v, full_key))
            else:
                val_str = "null" if v is None else str(v)
                lines.append(f"- **{full_key}**: {val_str}")
    elif isinstance(value, list):
        if not value:
            if prefix:
                lines.append(f"- **{prefix}**: []")
            return lines
        if all(not isinstance(item, (dict, list)) for item in value):
            joined = ", ".join("null" if item is None else str(item) for item in value)
            if prefix:
                lines.append(f"- **{prefix}**: {joined}")
            else:
                lines.append(f"- {joined}")
        else:
            for idx, item in enumerate(value, start=1):
                item_prefix = f"{prefix}[{idx}]" if prefix else f"item_{idx}"
                lines.extend(_flatten_json_value(item, item_prefix))
    else:
        val_str = "null" if value is None else str(value)
        if prefix:
            lines.append(f"- **{prefix}**: {val_str}")
        else:
            lines.append(val_str)
    return lines


def _json_to_markdown(raw_text: str, title: str) -> str:
    """Flatten JSON object or array into structured Markdown sections and key-value blocks."""
    try:
        parsed = json.loads(raw_text.lstrip("\ufeff"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON document: {exc.msg}") from exc

    lines: list[str] = [f"# {title}", ""]
    if isinstance(parsed, dict):
        if not parsed:
            raise ValueError("JSON object document must not be empty")
        scalars: list[str] = []
        sections: list[tuple[str, Any]] = []
        for k, v in parsed.items():
            if isinstance(v, (dict, list)):
                sections.append((str(k), v))
            else:
                scalars.append(f"- **{k}**: {'null' if v is None else v}")
        if scalars:
            lines.extend(scalars)
            lines.append("")
        for sec_key, sec_val in sections:
            lines.append(f"## {sec_key}")
            lines.extend(_flatten_json_value(sec_val))
            lines.append("")
    elif isinstance(parsed, list):
        if not parsed:
            raise ValueError("JSON array document must not be empty")
        for idx, item in enumerate(parsed, start=1):
            label = None
            if isinstance(item, dict):
                for candidate in ("title", "name", "id", "doc_id", "service", "policy"):
                    if item.get(candidate):
                        label = str(item[candidate]).strip()
                        break
            heading = f"Item {idx}: {label}" if label else f"Item {idx}"
            lines.append(f"## {heading}")
            lines.extend(_flatten_json_value(item))
            lines.append("")
    else:
        lines.append(str(parsed))
    return "\n".join(lines).strip()


def parse_uploaded_document(
    filename: str,
    raw_text: str,
    format_hint: str | None = None,
) -> tuple[str, str]:
    """Parse an uploaded .md/.txt/.csv/.json file into canonical (format, markdown_content)."""
    fmt = _canonical_format(filename, format_hint)
    if raw_text is None or not str(raw_text).strip():
        raise ValueError("Uploaded document content must not be empty")
    text = str(raw_text)
    title = _title_from_filename(filename)

    if fmt == "md":
        return "md", text
    if fmt == "txt":
        return "txt", _txt_to_markdown(text, title)
    if fmt == "csv":
        return "csv", _csv_to_markdown(text, title)
    if fmt == "json":
        return "json", _json_to_markdown(text, title)
    raise ValueError(f"Unsupported document format: {fmt}")


def make_chunk_id(tenant_id: str, doc_id: str, idx: int) -> str:
    """Build a globally unique, tenant-qualified chunk identifier."""
    tid = (tenant_id or "").strip()
    did = (doc_id or "").strip()
    if tid:
        return f"{tid}::{did}::{idx:03d}"
    return f"{did}::{idx:03d}"


def _is_table_row(line: str) -> bool:
    stripped = line.strip()
    return stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2


class MarkdownStructureParser:
    """Parses Markdown into heading-scoped prose chunks and header-intact table chunks."""

    def __init__(self, max_prose_chars: int = 900, max_table_rows: int = 12) -> None:
        self.max_prose_chars = max(200, max_prose_chars)
        self.max_table_rows = max(2, max_table_rows)

    def compile_document(self, envelope: DocumentEnvelope) -> list[CompiledChunk]:
        content = envelope.raw_content
        fmt = (envelope.source_format or str((envelope.metadata or {}).get("source_format") or "")).strip().lower()
        if fmt:
            filename = str((envelope.metadata or {}).get("filename") or f"{envelope.doc_id}.{fmt}")
            _, content = parse_uploaded_document(filename, content, format_hint=fmt)

        lines = content.splitlines()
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
        if not raw_units and content.strip():
            raw_units.append((current_path(), "text", content.strip()))

        chunks: list[CompiledChunk] = []
        for idx, (section_path, chunk_type, text) in enumerate(raw_units):
            chunks.append(
                CompiledChunk(
                    chunk_id=make_chunk_id(envelope.tenant_id, envelope.doc_id, idx),
                    doc_id=envelope.doc_id,
                    doc_family=envelope.doc_family,
                    tenant_id=envelope.tenant_id,
                    kb_id=envelope.kb_id,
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
