"""Loads the implement-phase prompt template from templates/ and fills in
named placeholders via string.Template — never as f-strings/raw strings in
code. There is only one phase: the agent explores and implements the ticket
directly, no separate plan step."""

from __future__ import annotations

from pathlib import Path
from string import Template
from typing import Optional

from .detection import DetectionResult
from .models import Ticket
from .validator import ValidationResult


def _bullet_list(items: list[str]) -> str:
    if not items:
        return "(none)"
    return "\n".join(f"- {item}" for item in items)


def render_retry_feedback(attempt: int, failed_validation: ValidationResult) -> str:
    lines = [f"## Previous attempt (#{attempt - 1}) failed validation — this is attempt #{attempt}", ""]
    if failed_validation.build_command:
        status = "TIMED OUT" if failed_validation.build_timed_out else f"exit {failed_validation.build_exit_code}"
        lines.append(f"Build (`{failed_validation.build_command}`) -> {status}")
        lines.append("```")
        lines += failed_validation.build_output_tail or ["(no output captured)"]
        lines.append("```")
    if failed_validation.tests_ran and failed_validation.test_exit_code != 0:
        status = "TIMED OUT" if failed_validation.test_timed_out else f"exit {failed_validation.test_exit_code}"
        lines.append(f"Tests (`{failed_validation.test_command}`) -> {status}")
        lines.append("```")
        lines += failed_validation.test_output_tail or ["(no output captured)"]
        lines.append("```")
    lines.append("")
    lines.append("Fix the issue above and try again. Stay as close as possible to your previous approach unless the fix itself requires a different one — if so, explain why in your final message.")
    return "\n".join(lines)


def render_prompt(
    template_path: Path,
    ticket: Ticket,
    detection_result: DetectionResult,
    retry_feedback: Optional[str] = None,
) -> str:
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
        retry_feedback=retry_feedback or "",
    )
