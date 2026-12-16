"""Runs Claude Code headless (`claude -p`) for one phase, with the worktree
as its working directory. Captures --output-format stream-json output into
the run's audit folder (redacted first), and extracts the final structured
message from the terminal "result" event.

Fully verified 2026-12-16 against real `claude` 2.1.348, including an actual
tool invocation (Read): -p + --output-format stream-json requires --verbose
(added below); --allowedTools takes a single comma-joined string and alone
(no --permission-mode) is sufficient to auto-approve listed tools headlessly
-- confirmed via a real "Read" tool_use that completed with
permission_decision {"decision":"accept","source":"config","reason_type":
"rule"} and no interactive prompt; the terminal event is
{"type":"result","result":<final text>,"num_turns":<n>,...}, matching
_parse_stream_json() exactly. Unknown event types (e.g. "rate_limit_event")
are safely ignored by the parser.
"""

from __future__ import annotations

import json
from enum import Enum
from pathlib import Path
from typing import Optional, Union

from pydantic import BaseModel

from . import process_utils
from .redact import redact_text


class AgentPhase(str, Enum):
    PLAN = "plan"
    IMPLEMENT = "implement"


class AgentError(Exception):
    pass


class AgentRunResult(BaseModel):
    exit_code: int
    final_message: str
    turns_used: Optional[int] = None
    stream_log_path: Path
    duration_seconds: float


class AgentRunner:
    def __init__(
        self,
        executable: Union[str, list[str]],
        allowed_tools: dict[AgentPhase, list[str]],
        max_turns: dict[AgentPhase, int],
        timeout_seconds: dict[AgentPhase, int],
        redaction_patterns: list[str],
    ):
        # A list lets tests (and unusual real installs) invoke via an explicit
        # interpreter + script path, bypassing any shell/batch-file argument
        # relaying that can't carry a multi-line prompt argument intact.
        self._executable_tokens = [executable] if isinstance(executable, str) else list(executable)
        self._allowed_tools = allowed_tools
        self._max_turns = max_turns
        self._timeout_seconds = timeout_seconds
        self._redaction_patterns = redaction_patterns

    def run(self, phase: AgentPhase, prompt: str, cwd: Path, run_dir: Path) -> AgentRunResult:
        allowed_tools = self._allowed_tools[phase]
        max_turns = self._max_turns[phase]
        timeout = self._timeout_seconds[phase]

        args = [
            *self._executable_tokens,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",  # required by the real CLI whenever -p is combined with --output-format stream-json
            "--max-turns",
            str(max_turns),
            "--allowedTools",
            ",".join(allowed_tools),
        ]

        process_result = process_utils.run_with_timeout(args, cwd=cwd, timeout=timeout, shell=False)

        stream_log_path = run_dir / f"{phase.value}.stream.jsonl"
        stream_log_path.parent.mkdir(parents=True, exist_ok=True)
        redacted_lines = [redact_text(line, self._redaction_patterns) for line in process_result.stdout.splitlines()]
        stream_log_path.write_text(
            "\n".join(redacted_lines) + ("\n" if redacted_lines else ""), encoding="utf-8"
        )

        if process_result.timed_out:
            raise AgentError(f"{phase.value} phase exceeded timeout of {timeout}s")
        if process_result.exit_code != 0:
            raise AgentError(
                f"{phase.value} phase exited with code {process_result.exit_code}. "
                f"See {stream_log_path} for the transcript."
            )

        final_message, turns_used = _parse_stream_json(process_result.stdout)
        if not final_message:
            raise AgentError(
                f"{phase.value} phase produced no final result message. See {stream_log_path} for the transcript."
            )

        return AgentRunResult(
            exit_code=process_result.exit_code,
            final_message=final_message,
            turns_used=turns_used,
            stream_log_path=stream_log_path,
            duration_seconds=process_result.duration_seconds,
        )


def _parse_stream_json(stdout: str) -> tuple[str, Optional[int]]:
    final_message = ""
    turns_used: Optional[int] = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            final_message = event.get("result") or final_message
            turns_used = event.get("num_turns", turns_used)
    return final_message, turns_used
