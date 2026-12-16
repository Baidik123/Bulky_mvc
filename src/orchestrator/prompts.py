"""Loads agent prompt templates from templates/ and fills in named
placeholders via string.Template — never as f-strings/raw strings in code."""

from __future__ import annotations

from pathlib import Path
from string import Template

from .detection import DetectionResult
from .models import Ticket


def _bullet_list(items: list[str]) -> str:
    if not items:
        return "(none)"
    return "\n".join(f"- {item}" for item in items)


def render_plan_prompt(template_path: Path, ticket: Ticket, detection_result: DetectionResult) -> str:
    template = Template(template_path.read_text(encoding="utf-8"))
    return template.substitute(
        ticket_key=ticket.key,
        summary=ticket.fields.summary,
        description=ticket.fields.description or "(none)",
        acceptance_criteria=_bullet_list(ticket.fields.acceptance_criteria),
        labels=", ".join(ticket.fields.labels) or "(none)",
        components=", ".join(ticket.fields.components) or "(none)",
        detected_stack=detection_result.stack,
        build_command=detection_result.build_command or "(none)",
        test_command=detection_result.test_command or "(none)",
    )
