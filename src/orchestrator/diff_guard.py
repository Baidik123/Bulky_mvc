"""Rejects a run if its diff looks unsafe: touches a protected path, touches
too many files, contains secret-looking content, or somehow reaches outside
the worktree. Never guesses which of these matters -- all four checks are
config-driven and run every time."""

from __future__ import annotations

import fnmatch
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, Field

from . import git_utils
from .redact import redact_text


class ChangedFile(BaseModel):
    path: str
    status: str


class DiffGuardResult(BaseModel):
    passed: bool
    changed_files: list[ChangedFile] = Field(default_factory=list)
    diff_stat: str = ""
    violations: list[str] = Field(default_factory=list)


def _is_outside_worktree(path: str) -> bool:
    pure = PurePosixPath(path)
    return pure.is_absolute() or ".." in pure.parts


class DiffGuard:
    def __init__(
        self,
        worktree_path: Path,
        base_branch: str,
        protected_patterns: list[str],
        max_changed_files: int,
        secret_patterns: list[str],
    ):
        self._worktree_path = worktree_path
        self._base_branch = base_branch
        self._protected_patterns = protected_patterns
        self._max_changed_files = max_changed_files
        self._secret_patterns = secret_patterns

    def check(self) -> DiffGuardResult:
        violations: list[str] = []
        git_utils.stage_all(self._worktree_path)  # so new (untracked) files show up in the diff below
        entries = git_utils.diff_name_status(self._worktree_path, self._base_branch)
        changed_files = [ChangedFile(path=path, status=status) for status, path in entries]

        for changed in changed_files:
            normalized = changed.path.replace("\\", "/")
            if _is_outside_worktree(normalized):
                violations.append(f"Path escapes the worktree: {changed.path}")
            elif any(fnmatch.fnmatch(normalized, pattern) for pattern in self._protected_patterns):
                violations.append(f"Touches a protected path: {changed.path}")

        if len(changed_files) > self._max_changed_files:
            violations.append(
                f"{len(changed_files)} files changed, exceeding the configured limit of {self._max_changed_files}"
            )

        diff_text = git_utils.diff_text(self._worktree_path, self._base_branch)
        if redact_text(diff_text, self._secret_patterns) != diff_text:
            violations.append("The diff contains what looks like a secret (matched a redaction pattern)")

        return DiffGuardResult(
            passed=not violations,
            changed_files=changed_files,
            diff_stat=git_utils.diff_stat(self._worktree_path, self._base_branch),
            violations=violations,
        )
