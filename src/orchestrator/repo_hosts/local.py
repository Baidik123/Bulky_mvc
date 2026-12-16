"""Local git-worktree-backed RepoHost. Never touches the target repo's own
checkout — all work happens in a worktree on a brand-new branch."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .. import git_utils
from .base import RepoHost


class LocalRepoHostError(Exception):
    pass


class LocalRepoHost(RepoHost):
    def __init__(
        self,
        workspace_dir: Path,
        run_dir: Path,
        git_identity_name: Optional[str],
        git_identity_email: Optional[str],
    ):
        self._workspace_dir = workspace_dir
        self._run_dir = run_dir
        self._configured_name = git_identity_name
        self._configured_email = git_identity_email
        self._repo_path: Optional[Path] = None
        self._workspace_path: Optional[Path] = None
        self._branch_name: Optional[str] = None

    def prepare_workspace(self, repo_path: Path, base_branch: str, branch_name: str) -> Path:
        dir_name = branch_name.rsplit("/", 1)[-1]
        workspace_path = self._workspace_dir / dir_name
        git_utils.worktree_add(repo_path, workspace_path, branch_name, base_branch)
        self._repo_path = repo_path
        self._workspace_path = workspace_path
        self._branch_name = branch_name
        return workspace_path

    def commit(self, message: str) -> str:
        if self._workspace_path is None or self._branch_name is None or self._repo_path is None:
            raise LocalRepoHostError("commit() called before prepare_workspace()")
        name, email = git_utils.resolve_git_identity(
            self._repo_path, self._configured_name, self._configured_email
        )
        return git_utils.commit_all(self._workspace_path, self._branch_name, message, name, email)

    def publish(self, branch: str) -> None:
        print(f"[local mode] branch '{branch}' was not pushed (LocalRepoHost.publish is a no-op).")

    def open_review(self, title: str, body: str) -> str:
        review_path = self._run_dir / "review.md"
        review_path.parent.mkdir(parents=True, exist_ok=True)
        review_path.write_text(f"# {title}\n\n{body}\n", encoding="utf-8")
        return str(review_path)
