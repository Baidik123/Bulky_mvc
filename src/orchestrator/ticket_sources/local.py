"""Simulates a ticket system locally: one Jira-shaped JSON file per ticket."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from ..models import Comment, Ticket, TicketFields
from .base import TicketNotFoundError, TicketSource

_KEY_RE = re.compile(r"^(?P<project_key>[A-Za-z0-9]+)-(?P<n>\d+)$")


class LocalTicketSource(TicketSource):
    def __init__(
        self,
        tickets_dir: Path,
        project_key: str,
        default_status: str,
        ready_status: str,
        trigger_label: str,
        comment_author: str,
    ):
        self._tickets_dir = tickets_dir
        self._project_key = project_key
        self._default_status = default_status
        self._ready_status = ready_status
        self._trigger_label = trigger_label
        self._comment_author = comment_author
        self._tickets_dir.mkdir(parents=True, exist_ok=True)

    def _path_for(self, key: str) -> Path:
        return self._tickets_dir / f"{key}.json"

    def _write_atomic(self, ticket: Ticket) -> None:
        path = self._path_for(ticket.key)
        payload = ticket.model_dump(mode="json")
        fd, tmp_path = tempfile.mkstemp(
            dir=self._tickets_dir, prefix=f".{ticket.key}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, sort_keys=True)
            os.replace(tmp_path, path)
        except BaseException:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
            raise

    def _read(self, path: Path) -> Ticket:
        return Ticket.model_validate_json(path.read_text(encoding="utf-8"))

    def _next_key(self) -> str:
        highest = 0
        for path in self._tickets_dir.glob(f"{self._project_key}-*.json"):
            match = _KEY_RE.match(path.stem)
            if match and match.group("project_key") == self._project_key:
                highest = max(highest, int(match.group("n")))
        return f"{self._project_key}-{highest + 1}"

    def list_all(self) -> list[Ticket]:
        tickets = [self._read(p) for p in sorted(self._tickets_dir.glob("*.json"))]
        return tickets

    def list_ready(self) -> list[Ticket]:
        return [
            t
            for t in self.list_all()
            if t.fields.status == self._ready_status and self._trigger_label in t.fields.labels
        ]

    def get(self, key: str) -> Ticket:
        path = self._path_for(key)
        if not path.exists():
            raise TicketNotFoundError(key)
        return self._read(path)

    def add_comment(self, key: str, text: str) -> None:
        ticket = self.get(key)
        ticket.comments.append(
            Comment(author=self._comment_author, timestamp=datetime.now(timezone.utc), body=text)
        )
        self._write_atomic(ticket)

    def transition(self, key: str, status: str) -> None:
        ticket = self.get(key)
        ticket.fields.status = status
        self._write_atomic(ticket)

    def create(
        self,
        summary: str,
        description: str,
        acceptance_criteria: list[str],
        labels: list[str] | None = None,
        components: list[str] | None = None,
    ) -> Ticket:
        key = self._next_key()
        ticket = Ticket(
            key=key,
            fields=TicketFields(
                summary=summary,
                description=description,
                acceptance_criteria=list(acceptance_criteria),
                status=self._default_status,
                labels=list(labels or []),
                components=list(components or []),
            ),
        )
        self._write_atomic(ticket)
        return ticket
