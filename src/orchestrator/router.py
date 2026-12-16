"""Routes a ticket to {repo_path, base_branch} using config rules only.
Never falls back silently: an unmatched project key is a hard failure."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from .config import RouterConfig
from .models import Ticket


class RouterError(Exception):
    pass


class RouteResult(BaseModel):
    repo_path: Path
    base_branch: Optional[str]


def _project_key_of(ticket_key: str) -> str:
    return ticket_key.rsplit("-", 1)[0]


class Router:
    def __init__(self, config: RouterConfig):
        self._config = config

    def route(self, ticket: Ticket) -> RouteResult:
        project_key = _project_key_of(ticket.key)
        rule = next((r for r in self._config.rules if r.project_key == project_key), None)
        if rule is None:
            raise RouterError(
                f"No router rule for project key '{project_key}' (ticket {ticket.key}). "
                "Add a rule under router.rules in config.yaml."
            )

        repo_name = rule.repo
        base_branch = rule.base_branch

        for override in rule.component_overrides:
            if override.component in ticket.fields.components:
                repo_name = override.repo
                if override.base_branch is not None:
                    base_branch = override.base_branch
                break

        repo_entry = self._config.repos.get(repo_name)
        if repo_entry is None:
            raise RouterError(
                f"Router rule for '{project_key}' points at unknown repo '{repo_name}'. "
                "Check router.repos in config.yaml."
            )

        return RouteResult(
            repo_path=repo_entry.path,
            base_branch=base_branch if base_branch is not None else repo_entry.base_branch,
        )
