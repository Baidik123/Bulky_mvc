"""Append-only JSONL audit trail. Every event is written to both a global
log (across all runs/tickets) and a per-run copy, with its `inputs` redacted
before anything touches disk."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from .redact import redact_mapping


class AuditEvent(BaseModel):
    timestamp: datetime
    run_id: str
    ticket_key: str
    step: str
    inputs: dict
    outcome: str
    duration_seconds: Optional[float] = None


class AuditLog:
    def __init__(self, global_path: Path, run_path: Path, redaction_patterns: list[str]):
        self._global_path = global_path
        self._run_path = run_path
        self._redaction_patterns = redaction_patterns
        self._global_path.parent.mkdir(parents=True, exist_ok=True)
        self._run_path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        run_id: str,
        ticket_key: str,
        step: str,
        inputs: dict,
        outcome: str,
        duration_seconds: Optional[float] = None,
    ) -> AuditEvent:
        event = AuditEvent(
            timestamp=datetime.now(timezone.utc),
            run_id=run_id,
            ticket_key=ticket_key,
            step=step,
            inputs=redact_mapping(inputs, self._redaction_patterns),
            outcome=outcome,
            duration_seconds=duration_seconds,
        )
        line = event.model_dump_json() + "\n"
        for path in (self._global_path, self._run_path):
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
        return event
