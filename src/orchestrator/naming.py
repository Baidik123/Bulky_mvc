"""Slug and branch naming, both driven entirely by config (prefix, max length)."""

from __future__ import annotations

import re

_INVALID_CHARS_RE = re.compile(r"[^a-z0-9]+")


def slugify(text: str, max_length: int) -> str:
    lowered = text.lower()
    slug = _INVALID_CHARS_RE.sub("-", lowered).strip("-")
    if max_length > 0:
        slug = slug[:max_length].strip("-")
    return slug or "ticket"


def branch_name(branch_prefix: str, ticket_key: str, summary: str, slug_max_length: int) -> str:
    slug = slugify(summary, slug_max_length)
    return f"{branch_prefix}/{ticket_key}-{slug}"
