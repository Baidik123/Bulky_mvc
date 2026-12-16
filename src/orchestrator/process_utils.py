"""Shared subprocess execution with a real timeout: on expiry, the whole
process tree is killed (not just the immediate shell/child), so a timed-out
build or agent invocation can't leave worker processes running in the
background. Used by both Validator and AgentRunner."""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Optional, Union

from pydantic import BaseModel


class ProcessResult(BaseModel):
    exit_code: Optional[int]
    stdout: str
    duration_seconds: float
    timed_out: bool


def run_with_timeout(
    command: Union[str, list[str]],
    cwd: Path,
    timeout: int,
    env: Optional[dict[str, str]] = None,
    shell: bool = False,
) -> ProcessResult:
    popen_kwargs: dict = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["preexec_fn"] = os.setsid

    start = time.monotonic()
    proc = subprocess.Popen(
        command,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        shell=shell,
        **popen_kwargs,
    )
    timed_out = False
    try:
        stdout, _ = proc.communicate(timeout=timeout)
        exit_code: Optional[int] = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc)
        stdout, _ = proc.communicate()
        exit_code = None
    duration = time.monotonic() - start
    return ProcessResult(exit_code=exit_code, stdout=stdout or "", duration_seconds=duration, timed_out=timed_out)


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
