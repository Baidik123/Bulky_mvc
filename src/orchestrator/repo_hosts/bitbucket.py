"""Stub for the future real Bitbucket adapter. Docstrings describe the REST
calls each method will eventually make. Nothing here is called today."""

from __future__ import annotations

from pathlib import Path

from .base import RepoHost


class BitbucketRepoHost(RepoHost):
    def __init__(self, workspace: str, repo_slug: str):
        self._workspace = workspace
        self._repo_slug = repo_slug

    def prepare_workspace(self, repo_path: Path, base_branch: str, branch_name: str) -> Path:
        """Fetches the repo and creates a local worktree exactly like LocalRepoHost,
        just against a clone whose origin is this Bitbucket repository."""
        raise NotImplementedError

    def commit(self, message: str) -> str:
        """A local `git commit`, identical to LocalRepoHost — no REST call needed."""
        raise NotImplementedError

    def publish(self, branch: str) -> None:
        """`git push origin <branch>`, using credentials from the environment only."""
        raise NotImplementedError

    def open_review(self, title: str, body: str) -> str:
        """POST /2.0/repositories/{workspace}/{repo_slug}/pullrequests to open a real PR."""
        raise NotImplementedError
