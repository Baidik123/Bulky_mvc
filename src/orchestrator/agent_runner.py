"""Runs Claude Code headless (`claude -p`) with the worktree as its working
directory, implementing a ticket directly (there is no separate plan phase).
Captures --output-format stream-json output into the run's audit folder
(redacted first), and extracts the final structured message from the
terminal "result" event.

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
import shutil
from pathlib import Path
from typing import Optional, Union

from pydantic import BaseModel

from . import process_utils
from .redact import redact_text


class AgentError(Exception):
    pass


class AgentNotFoundError(AgentError):
    """The configured agent executable could not be resolved to a real file."""


def resolve_executable(tokens: list[str]) -> list[str]:
    """Resolves the executable to an absolute path up front, so a misconfigured
    `agent.executable` fails immediately with a clear message instead of a raw
    FileNotFoundError from CreateProcess once a run is already underway.

    Note this is deliberately stricter than a shell: subprocess runs with
    shell=False, so a bare name only works if it's on the PATH *this process*
    inherited. A tool installed somewhere your interactive shell's profile adds
    to PATH (e.g. ~/.local/bin) may well not be visible here -- hence the
    explicit resolution and the actionable error below.
    """
    name = tokens[0]
    resolved = shutil.which(name)
    if resolved is None:
        raise AgentNotFoundError(
            f"Could not find the agent executable {name!r} on PATH. "
            f"Set `agent.executable` in config.yaml to its absolute path "
            f"(e.g. \"C:/Users/you/.local/bin/claude.exe\"), or add its directory to PATH."
        )
    return [resolved, *tokens[1:]]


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
        allowed_tools: list[str],
        max_turns: int,
        timeout_seconds: int,
        redaction_patterns: list[str],
    ):
        # A list lets tests (and unusual real installs) invoke via an explicit
        # interpreter + script path, bypassing any shell/batch-file argument
        # relaying that can't carry a multi-line prompt argument intact.
        tokens = [executable] if isinstance(executable, str) else list(executable)
        # Resolve now, at construction: `run --once` builds the TicketRunner
        # before touching any ticket, so a bad executable fails before a
        # worktree is created or a ticket is transitioned to In Progress.
        self._executable_tokens = resolve_executable(tokens)
        self._allowed_tools = allowed_tools
        self._max_turns = max_turns
        self._timeout_seconds = timeout_seconds
        self._redaction_patterns = redaction_patterns

    def run(self, prompt: str, cwd: Path, run_dir: Path, attempt: int = 1) -> AgentRunResult:
        args = [
            *self._executable_tokens,
            "-p",
            prompt,
            "--output-format",
            "stream-json",
            "--verbose",  # required by the real CLI whenever -p is combined with --output-format stream-json
            "--max-turns",
            str(self._max_turns),
            "--allowedTools",
            ",".join(self._allowed_tools),
        ]

        process_result = process_utils.run_with_timeout(args, cwd=cwd, timeout=self._timeout_seconds, shell=False)

        stream_log_path = run_dir / f"implement_attempt{attempt}.stream.jsonl"
        stream_log_path.parent.mkdir(parents=True, exist_ok=True)
        redacted_lines = [redact_text(line, self._redaction_patterns) for line in process_result.stdout.splitlines()]
        stream_log_path.write_text(
            "\n".join(redacted_lines) + ("\n" if redacted_lines else ""), encoding="utf-8"
        )

        if process_result.timed_out:
            raise AgentError(f"attempt {attempt} exceeded timeout of {self._timeout_seconds}s")

        # Parsed before the exit-code check: claude's own "result" event usually
        # carries a human-readable reason (e.g. a rate-limit message) even on
        # failure, which is far more useful in a ticket comment than a bare
        # exit code -- so surface it instead of making someone dig through the
        # raw transcript for it.
        final_message, turns_used, is_error = _parse_stream_json(process_result.stdout)

        if process_result.exit_code != 0 or is_error:
            if final_message:
                raise AgentError(f"attempt {attempt} failed: {final_message}")
            raise AgentError(
                f"attempt {attempt} exited with code {process_result.exit_code}. "
                f"See {stream_log_path} for the transcript."
            )
        if not final_message:
            raise AgentError(
                f"attempt {attempt} produced no final result message. See {stream_log_path} for the transcript."
            )

        return AgentRunResult(
            exit_code=process_result.exit_code,
            final_message=final_message,
            turns_used=turns_used,
            stream_log_path=stream_log_path,
            duration_seconds=process_result.duration_seconds,
        )


def _parse_stream_json(stdout: str) -> tuple[str, Optional[int], bool]:
    final_message = ""
    turns_used: Optional[int] = None
    is_error = False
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
            is_error = bool(event.get("is_error", is_error))
    return final_message, turns_used, is_error
