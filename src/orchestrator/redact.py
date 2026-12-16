"""Secret handling. Today: env scrubbing for build/test subprocesses, driven by
config glob patterns over variable NAMES (never applied to the `claude` subprocess)."""

from __future__ import annotations

import fnmatch


def scrub_env(env: dict[str, str], patterns: list[str]) -> dict[str, str]:
    """Returns a copy of `env` with any key matching a glob pattern (case-insensitive) removed."""
    lowered_patterns = [p.lower() for p in patterns]
    return {
        key: value
        for key, value in env.items()
        if not any(fnmatch.fnmatch(key.lower(), pattern) for pattern in lowered_patterns)
    }
