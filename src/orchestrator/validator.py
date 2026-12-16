"""Runs the detected/configured build and test commands with a scrubbed
environment and a hard timeout, capturing exit code, duration, and the tail
of combined output. Kills the whole subprocess tree on timeout, not just the
immediate shell, so a timed-out `dotnet build` can't leave MSBuild workers
running in the background."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field

from .redact import scrub_env


class ValidationResult(BaseModel):
    build_command: Optional[str] = None
    build_exit_code: Optional[int] = None
    build_duration_seconds: Optional[float] = None
    build_output_tail: list[str] = Field(default_factory=list)
    build_timed_out: bool = False

    test_command: Optional[str] = None
    tests_ran: bool = False
    test_exit_code: Optional[int] = None
    test_duration_seconds: Optional[float] = None
    test_output_tail: list[str] = Field(default_factory=list)
    test_timed_out: bool = False

    notes: list[str] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        build_ok = self.build_command is None or self.build_exit_code == 0
        test_ok = not self.tests_ran or self.test_exit_code == 0
        return build_ok and test_ok


class Validator:
    def __init__(
        self,
        build_command: Optional[str],
        test_command: Optional[str],
        cwd: Path,
        build_timeout_seconds: int,
        test_timeout_seconds: int,
        tail_lines: int,
        env_scrub_patterns: list[str],
        notes: Optional[list[str]] = None,
    ):
        self._build_command = build_command
        self._test_command = test_command
        self._cwd = cwd
        self._build_timeout = build_timeout_seconds
        self._test_timeout = test_timeout_seconds
        self._tail_lines = tail_lines
        self._env_scrub_patterns = env_scrub_patterns
        self._notes = list(notes or [])

    def run(self) -> ValidationResult:
        result = ValidationResult(
            build_command=self._build_command, test_command=self._test_command, notes=list(self._notes)
        )

        if self._build_command:
            exit_code, duration, tail, timed_out = self._run_command(self._build_command, self._build_timeout)
            result.build_exit_code = exit_code
            result.build_duration_seconds = duration
            result.build_output_tail = tail
            result.build_timed_out = timed_out
            if timed_out:
                result.notes.append(f"Build timed out after {self._build_timeout}s")

        if self._build_command and result.build_exit_code != 0:
            return result  # a broken/timed-out build means there's nothing to test

        if self._test_command:
            exit_code, duration, tail, timed_out = self._run_command(self._test_command, self._test_timeout)
            result.tests_ran = True
            result.test_exit_code = exit_code
            result.test_duration_seconds = duration
            result.test_output_tail = tail
            result.test_timed_out = timed_out
            if timed_out:
                result.notes.append(f"Tests timed out after {self._test_timeout}s")

        return result

    def _run_command(self, command: str, timeout: int) -> tuple[Optional[int], float, list[str], bool]:
        env = scrub_env(dict(os.environ), self._env_scrub_patterns)
        popen_kwargs: dict = {}
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            popen_kwargs["preexec_fn"] = os.setsid

        start = time.monotonic()
        proc = subprocess.Popen(
            command,
            cwd=str(self._cwd),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            shell=True,
            **popen_kwargs,
        )
        timed_out = False
        try:
            stdout, _ = proc.communicate(timeout=timeout)
            exit_code: Optional[int] = proc.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_tree(proc)
            stdout, _ = proc.communicate()
            exit_code = None
        duration = time.monotonic() - start

        output_lines = stdout.splitlines() if stdout else []
        tail = output_lines[-self._tail_lines :] if self._tail_lines > 0 else output_lines
        return exit_code, duration, tail, timed_out

    @staticmethod
    def _kill_tree(proc: "subprocess.Popen") -> None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
