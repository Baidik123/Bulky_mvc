"""Secret handling, in two different shapes depending on what's being scrubbed:

- scrub_env: glob patterns over env VAR NAMES, for build/test subprocess
  environments (never applied to the `claude` subprocess — it uses its own
  existing login/env).
- redact_mapping: the same style of pattern, but over the KEYS of a
  structured dict (e.g. AuditLog's "inputs"), masking the whole value when a
  key looks secret-like.
- redact_text: regex patterns matched against free-form text (e.g. an agent
  transcript line, or build output) to mask the VALUE half of a
  `keyword: value` / `keyword=value` assignment, wherever one appears.
"""

from __future__ import annotations

import fnmatch
import re

_REDACTED = "***REDACTED***"


def scrub_env(env: dict[str, str], patterns: list[str]) -> dict[str, str]:
    """Returns a copy of `env` with any key matching a glob pattern (case-insensitive) removed."""
    lowered_patterns = [p.lower() for p in patterns]
    return {
        key: value
        for key, value in env.items()
        if not any(fnmatch.fnmatch(key.lower(), pattern) for pattern in lowered_patterns)
    }


def redact_mapping(data, patterns: list[str]):
    """Recursively redacts values in a dict/list whose key matches a secret-like
    regex pattern. Non-dict/list leaves are returned unchanged."""
    compiled = [re.compile(p) for p in patterns]
    return _redact_value(data, compiled, key_hint=None)


def _redact_value(value, compiled: list[re.Pattern], key_hint: str | None):
    if isinstance(value, dict):
        return {k: _redact_value(v, compiled, key_hint=k) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_value(v, compiled, key_hint=key_hint) for v in value]
    if key_hint is not None and any(p.search(key_hint) for p in compiled):
        return _REDACTED
    return value


def redact_text(text: str, patterns: list[str]) -> str:
    """Masks the value half of any `<keyword><:/=><value>` assignment found in
    free-form text, where <keyword> matches one of the configured patterns."""
    result = text
    for pattern in patterns:
        # Patterns may embed their own "(?i)" prefix (e.g. for redact_mapping,
        # where each is compiled standalone). Here the keyword is wrapped inside
        # a larger regex, and Python 3.11+ rejects an inline flag that isn't at
        # the very start of the whole pattern -- so strip it and apply
        # IGNORECASE as a compile flag instead.
        #
        # The unquoted-value branch deliberately excludes quote/brace/bracket/comma
        # characters so a match embedded in JSON (e.g. a stream-json transcript
        # line) stops before the enclosing string's closing quote, instead of
        # greedily swallowing the rest of the line.
        keyword = pattern.replace("(?i)", "")
        regex = re.compile(
            rf"(?:{keyword})\s*[:=]\s*(\"[^\"]*\"|'[^']*'|[^\s\"',}}\]]+)", re.IGNORECASE
        )
        result = regex.sub(lambda m: m.group(0).replace(m.group(1), _REDACTED), result)
    return result
