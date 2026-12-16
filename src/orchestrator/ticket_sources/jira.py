"""Stub for the future real Jira adapter. Not implemented in this POC.

Each method documents the REST call it will eventually make, so the shape of
the integration is clear before any credentials or HTTP client exist. Nothing
here is called by the orchestrator today.
"""

from __future__ import annotations

from ..models import Ticket
from .base import TicketSource


class JiraTicketSource(TicketSource):
    def __init__(self, base_url: str, project_key: str):
        self._base_url = base_url
        self._project_key = project_key

    def list_ready(self) -> list[Ticket]:
        """GET /rest/api/3/search with a JQL filter:
        project = {project_key} AND status = "<ready>" AND labels = "<trigger_label>"
        """
        raise NotImplementedError

    def list_all(self) -> list[Ticket]:
        """GET /rest/api/3/search with JQL: project = {project_key}"""
        raise NotImplementedError

    def get(self, key: str) -> Ticket:
        """GET /rest/api/3/issue/{key}"""
        raise NotImplementedError

    def add_comment(self, key: str, text: str) -> None:
        """POST /rest/api/3/issue/{key}/comment"""
        raise NotImplementedError

    def transition(self, key: str, status: str) -> None:
        """GET /rest/api/3/issue/{key}/transitions to resolve the transition id for `status`,
        then POST /rest/api/3/issue/{key}/transitions with that id."""
        raise NotImplementedError

    def create(
        self,
        summary: str,
        description: str,
        acceptance_criteria: list[str],
        labels: list[str] | None = None,
        components: list[str] | None = None,
    ) -> Ticket:
        """POST /rest/api/3/issue"""
        raise NotImplementedError
