"""Zero-dependency SKILL.md YAML frontmatter + Markdown instructions parser."""

from __future__ import annotations

import json
import re
from typing import Any

from know_ai.skills.models import normalize_skill_id

_FRONTMATTER_RE = re.compile(r"^\s*---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|$)(.*)$", re.DOTALL)


def _strip_quotes(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and ((s[0] == '"' and s[-1] == '"') or (s[0] == "'" and s[-1] == "'")):
        return s[1:-1]
    return s


def _parse_inline_list(raw: str) -> list[str]:
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return []
    # Split on commas outside quotes
    items: list[str] = []
    buf: list[str] = []
    in_quote: str | None = None
    for ch in inner:
        if in_quote:
            if ch == in_quote:
                in_quote = None
            buf.append(ch)
        elif ch in {'"', "'"}:
            in_quote = ch
            buf.append(ch)
        elif ch == ",":
            token = _strip_quotes("".join(buf).strip())
            if token:
                items.append(token)
            buf = []
        else:
            buf.append(ch)
    if buf:
        token = _strip_quotes("".join(buf).strip())
        if token:
            items.append(token)
    return items


def _parse_lightweight_yaml(yaml_text: str) -> dict[str, Any]:
    """Parse standard SKILL.md YAML frontmatter using pure stdlib (no PyYAML required)."""
    out: dict[str, Any] = {}
    lines = yaml_text.splitlines()
    i = 0
    n = len(lines)
    while i < n:
        raw_line = lines[i]
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if ":" not in raw_line:
            i += 1
            continue
        key_part, val_part = raw_line.split(":", 1)
        key = key_part.strip().lower()
        val = val_part.strip()
        if not key:
            i += 1
            continue

        # Multiline list or folded scalar block
        if val == "" or val in {"|", ">"}:
            block_mode = val in {"|", ">"}
            i += 1
            list_items: list[str] = []
            block_lines: list[str] = []
            while i < n:
                nxt = lines[i]
                nxt_strip = nxt.strip()
                if not nxt_strip:
                    if block_mode:
                        block_lines.append("")
                    i += 1
                    continue
                if not nxt.startswith((" ", "\t")) and not nxt_strip.startswith("- "):
                    break
                if not block_mode and nxt_strip.startswith("- "):
                    item_val = _strip_quotes(nxt_strip[2:].strip())
                    if item_val:
                        list_items.append(item_val)
                else:
                    block_lines.append(nxt_strip)
                i += 1
            if list_items:
                out[key] = list_items
            elif block_lines:
                joiner = "\n" if val == "|" else " "
                out[key] = joiner.join(block_lines).strip()
            else:
                out[key] = [] if key in {"triggers", "tags", "acl_scopes"} else ""
            continue

        # Inline JSON object (e.g. input_schema)
        if val.startswith("{") and val.endswith("}"):
            try:
                out[key] = json.loads(val)
            except json.JSONDecodeError:
                out[key] = _strip_quotes(val)
            i += 1
            continue

        # Inline YAML list [a, b, c]
        if val.startswith("[") and val.endswith("]"):
            out[key] = _parse_inline_list(val)
            i += 1
            continue

        out[key] = _strip_quotes(val)
        i += 1
    return out


def parse_skill_markdown(
    raw_md: str,
    *,
    default_skill_id: str | None = None,
) -> dict[str, Any]:
    """Parse a SKILL.md document (YAML frontmatter + Markdown instructions body).

    Strictly data-only: never executes shell commands or untrusted code.
    """
    if not raw_md or not str(raw_md).strip():
        raise ValueError("SKILL.md content must not be empty")

    text = str(raw_md).lstrip("\ufeff")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        raise ValueError("SKILL.md must begin with YAML frontmatter delimited by '---'")

    fm_raw, body_raw = match.group(1), match.group(2)
    fm = _parse_lightweight_yaml(fm_raw)
    name = str(fm.get("name") or "").strip()
    description = str(fm.get("description") or "").strip()
    instructions = body_raw.strip()

    if not name:
        raise ValueError("SKILL.md frontmatter is missing required field 'name'")
    if not description:
        raise ValueError("SKILL.md frontmatter is missing required field 'description'")
    if not instructions:
        raise ValueError("SKILL.md instructions body must not be empty")

    raw_skill_id = str(fm.get("skill_id") or default_skill_id or "").strip()
    skill_id = normalize_skill_id(raw_skill_id, fallback_name=name)

    def _as_list(val: Any) -> list[str]:
        if isinstance(val, list):
            return [str(x).strip() for x in val if str(x).strip()]
        if isinstance(val, str) and val.strip():
            return [x.strip() for x in val.split(",") if x.strip()]
        return []

    triggers = _as_list(fm.get("triggers"))
    tags = _as_list(fm.get("tags"))
    acl_scopes = _as_list(fm.get("acl_scopes")) or ["public"]
    input_schema = fm.get("input_schema") if isinstance(fm.get("input_schema"), dict) else {}

    return {
        "skill_id": skill_id,
        "name": name,
        "description": description,
        "version": str(fm.get("version") or "1.0.0").strip() or "1.0.0",
        "triggers": triggers,
        "tags": tags,
        "acl_scopes": acl_scopes,
        "status": str(fm.get("status") or "active").strip().lower() or "active",
        "input_schema": input_schema,
        "instructions": instructions,
        "metadata": {"source_format": "skill_md"},
    }
