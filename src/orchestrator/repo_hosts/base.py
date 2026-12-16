"""The RepoHost seam: today LocalRepoHost, tomorrow BitbucketRepoHost, with no
changes required anywhere else in the orchestrator. One instance is scoped to
a single run: prepare_workspace() first, then commit()/publish()/open_review()
act on that same workspace."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path


class RepoHost(ABC):
    @abstractmethod
    def prepare_workspace(self, repo_path: Path, base_branch: str, branch_name: str) -> Path:
        """Creates an isolated workspace on a new branch and returns its path."""

    @abstractmethod
    def commit(self, message: str) -> str:
        """Commits all changes in the current workspace; returns the commit sha."""

    @abstractmethod
    def publish(self, branch: str) -> None:
        """Makes the branch available to a human reviewer (push, in a real host)."""

    @abstractmethod
    def open_review(self, title: str, body: str) -> str:
        """Opens (or simulates) a human review request; returns its location."""
