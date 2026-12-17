"""Thin subprocess wrappers around the `git` CLI. No git operation here ever
pushes, merges, rebases, or commits to a branch other than the one explicitly
passed in — those guarantees live at the call sites in this module."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional


class GitError(Exception):
    pass


def _run(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        raise GitError(f"git {' '.join(args)} (in {cwd}) failed: {result.stderr.strip()}")
    return result


def is_git_repo(path: Path) -> bool:
    result = _run(["rev-parse", "--is-inside-work-tree"], cwd=path, check=False)
    return result.returncode == 0 and result.stdout.strip() == "true"


def is_clean(path: Path) -> bool:
    result = _run(["status", "--porcelain"], cwd=path)
    return result.stdout.strip() == ""


def get_default_branch(path: Path, configured: Optional[str]) -> str:
    if configured:
        return configured
    result = _run(["symbolic-ref", "refs/remotes/origin/HEAD"], cwd=path, check=False)
    if result.returncode != 0 or not result.stdout.strip():
        raise GitError(
            "Could not auto-detect the default branch (no refs/remotes/origin/HEAD). "
            "Set repo.default_branch in config.yaml."
        )
    return result.stdout.strip().rsplit("/", 1)[-1]


def resolve_git_identity(
    path: Path, configured_name: Optional[str], configured_email: Optional[str]
) -> tuple[str, str]:
    name = configured_name
    email = configured_email
    if not name:
        result = _run(["config", "user.name"], cwd=path, check=False)
        name = result.stdout.strip() or None
    if not email:
        result = _run(["config", "user.email"], cwd=path, check=False)
        email = result.stdout.strip() or None
    if not name or not email:
        raise GitError(
            "No git identity available: set repo.git_identity.name/email in config.yaml, "
            "or configure `git config user.name` / `user.email` in the target repo."
        )
    return name, email


def branch_exists(repo_path: Path, name: str) -> bool:
    result = _run(["show-ref", "--verify", "--quiet", f"refs/heads/{name}"], cwd=repo_path, check=False)
    return result.returncode == 0


def remote_exists(path: Path, remote: str = "origin") -> bool:
    result = _run(["remote", "get-url", remote], cwd=path, check=False)
    return result.returncode == 0


def push_branch(path: Path, branch: str, remote: str = "origin") -> None:
    _run(["push", remote, branch], cwd=path)


def list_worktrees(repo_path: Path) -> list[tuple[Path, Optional[str]]]:
    """Every registered worktree as (path, branch_name). branch_name is None
    for a detached-HEAD worktree."""
    result = _run(["worktree", "list", "--porcelain"], cwd=repo_path)
    entries: list[tuple[Path, Optional[str]]] = []
    path: Optional[Path] = None
    branch: Optional[str] = None
    for line in result.stdout.splitlines():
        if line.startswith("worktree "):
            if path is not None:
                entries.append((path, branch))
            path = Path(line[len("worktree ") :])
            branch = None
        elif line.startswith("branch "):
            ref = line[len("branch ") :]
            branch = ref[len("refs/heads/") :] if ref.startswith("refs/heads/") else ref
    if path is not None:
        entries.append((path, branch))
    return entries


def find_worktree_for_branch(repo_path: Path, branch: str) -> Optional[Path]:
    for path, worktree_branch in list_worktrees(repo_path):
        if worktree_branch == branch:
            return path
    return None


def worktree_add(
    repo_path: Path, worktree_path: Path, branch: str, base_branch: str, create_branch: bool = True
) -> None:
    """Adds a worktree. With create_branch=True the branch is created from
    base_branch (and must not already exist); with False an existing branch is
    checked out into the new worktree instead."""
    if create_branch and branch_exists(repo_path, branch):
        raise GitError(f"Branch '{branch}' already exists; use create_branch=False to check it out.")
    worktree_path.parent.mkdir(parents=True, exist_ok=True)
    if create_branch:
        _run(["worktree", "add", "-b", branch, str(worktree_path), base_branch], cwd=repo_path)
    else:
        _run(["worktree", "add", str(worktree_path), branch], cwd=repo_path)


def worktree_remove(repo_path: Path, worktree_path: Path, force: bool = False) -> None:
    args = ["worktree", "remove", str(worktree_path)]
    if force:
        args.append("--force")
    _run(args, cwd=repo_path)


def current_branch(worktree_path: Path) -> str:
    result = _run(["rev-parse", "--abbrev-ref", "HEAD"], cwd=worktree_path)
    return result.stdout.strip()


def head_sha(worktree_path: Path) -> str:
    return _run(["rev-parse", "HEAD"], cwd=worktree_path).stdout.strip()


def commit_all(worktree_path: Path, branch: str, message: str, author_name: str, author_email: str) -> str:
    actual_branch = current_branch(worktree_path)
    if actual_branch != branch:
        raise GitError(
            f"Refusing to commit: worktree is on '{actual_branch}', expected feature branch '{branch}'."
        )
    _run(["add", "-A"], cwd=worktree_path)
    _run(
        ["-c", f"user.name={author_name}", "-c", f"user.email={author_email}", "commit", "-m", message],
        cwd=worktree_path,
    )
    result = _run(["rev-parse", "HEAD"], cwd=worktree_path)
    return result.stdout.strip()


def stage_all(worktree_path: Path) -> None:
    """Stages all changes, including new (previously untracked) files. Plain
    `git diff <ref>` never reports untracked files -- only staged/tracked
    changes -- so callers that need to see brand-new files in a diff must
    stage first."""
    _run(["add", "-A"], cwd=worktree_path)


def merge_base(worktree_path: Path, base_branch: str) -> str:
    """The commit where this worktree's branch actually diverged from
    base_branch. Diffing against this instead of base_branch directly is what
    keeps the comparison correct after base_branch has since moved on --
    otherwise every commit base_branch gained in the meantime shows up as a
    (spurious, reversed) change on this branch too."""
    return _run(["merge-base", base_branch, "HEAD"], cwd=worktree_path).stdout.strip()


def diff_name_status(worktree_path: Path, base_branch: str) -> list[tuple[str, str]]:
    base = merge_base(worktree_path, base_branch)
    result = _run(["diff", "--name-status", base], cwd=worktree_path)
    entries = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        status, *paths = line.split("\t")
        entries.append((status, paths[-1]))
    return entries


def diff_text(worktree_path: Path, base_branch: str) -> str:
    base = merge_base(worktree_path, base_branch)
    return _run(["diff", base], cwd=worktree_path).stdout


def diff_stat(worktree_path: Path, base_branch: str) -> str:
    base = merge_base(worktree_path, base_branch)
    return _run(["diff", "--stat", base], cwd=worktree_path).stdout
