"""The TicketSource seam: today LocalTicketSource, tomorrow JiraTicketSource,
with no changes required anywhere else in the orchestrator."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import Ticket


class TicketNotFoundError(Exception):
    def __init__(self, key: str):
        super().__init__(f"Ticket not found: {key}")
        self.key = key


class TicketSource(ABC):
    @abstractmethod
    def list_ready(self) -> list[Ticket]:
        """Tickets whose status is the configured 'ready' status AND carry the trigger label."""

    @abstractmethod
    def list_all(self) -> list[Ticket]:
        """All tickets, for `ticket list`. Order is source-defined (local: by key)."""

    @abstractmethod
    def get(self, key: str) -> Ticket:
        """Raises TicketNotFoundError if the key doesn't exist."""

    @abstractmethod
    def add_comment(self, key: str, text: str) -> None: ...

    @abstractmethod
    def transition(self, key: str, status: str) -> None: ...

    @abstractmethod
    def create(
        self,
        summary: str,
        description: str,
        acceptance_criteria: list[str],
        labels: list[str] | None = None,
        components: list[str] | None = None,
    ) -> Ticket:
        """Creates a ticket in the default ('backlog') status and returns it."""
