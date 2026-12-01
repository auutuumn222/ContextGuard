"""Normalize sources and derive stable content and chunk identities."""

import hashlib
import json
import re
import unicodedata

_HEADING = re.compile(r"^[ ]{0,3}#{1,6}\s+\S")
_FENCE = re.compile(r"^[ ]{0,3}(\x60{3,}|~{3,})(.*)$")


def stable_id(prefix: str, *parts: str) -> str:
    encoded = json.dumps(parts, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(encoded).hexdigest()}"


def normalize_text(content: str) -> str:
    content = unicodedata.normalize("NFC", content.replace("\r\n", "\n").replace("\r", "\n"))
    return "\n".join(line.rstrip() for line in content.split("\n")).strip("\n")


def split_text(content: str) -> tuple[str, ...]:
    """Split paragraphs and headings, preserving fenced Markdown blocks."""
    chunks: list[str] = []
    lines: list[str] = []
    fence = ""
    for line in content.split("\n"):
        marker = _FENCE.match(line)
        if fence:
            lines.append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                if not marker[2].strip():
                    fence = ""
            continue
        if not line.strip() or _HEADING.match(line):
            if lines:
                chunks.append("\n".join(lines))
                lines.clear()
            if not line.strip():
                continue
        lines.append(line)
        if marker:
            fence = marker[1]
    if lines:
        chunks.append("\n".join(lines))
    return tuple(chunks)
