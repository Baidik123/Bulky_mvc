"""Orchestrates one ticket through the full run lifecycle: route, detect,
create the worktree, baseline-validate, implement directly from the ticket
(with retries on validation failure), DiffGuard, commit, publish, and
report. Fully autonomous -- there is no plan phase and no human checkpoint;
the agent explores and implements the ticket in one shot.

Fail-safe by construction: any failure along the way comments the ticket
with a clear reason, transitions it to Failed, and raises LifecycleError.
Nothing here ever deletes a worktree or branch.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from . import detection, git_utils, naming
from .agent_runner import AgentError, AgentRunner
from .audit import AuditLog
from .config import Settings
from .detection import DetectionError, DetectionResult
from .diff_guard import DiffGuard
from .models import Ticket
from .prompts import render_prompt, render_retry_feedback
from .report import write_report
from .repo_hosts.local import LocalRepoHost, LocalRepoHostError
from .router import RouteResult, Router, RouterError
from .ticket_sources.base import TicketSource
from .validator import ValidationResult, Validator


class RunStatus(str, Enum):
    STARTED = "started"
    REPORTED = "reported"
    FAILED = "failed"


class RunState(BaseModel):
    run_id: str
    ticket_key: str
    status: RunStatus
    repo_path: Path
    base_branch: str
    branch_name: str
    workspace_path: Path
    run_dir: Path
    created_at: datetime
    updated_at: datetime


class LifecycleError(Exception):
    """Raised when a run fails. By the time this is raised, the ticket has
    already been commented on and transitioned to Failed."""


def _new_run_id() -> str:
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{timestamp}-{uuid.uuid4().hex[:8]}"


def _state_path(run_dir: Path) -> Path:
    return run_dir / "state.json"


def save_run_state(state: RunState) -> None:
    path = _state_path(state.run_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".tmp")
    tmp_path.write_text(state.model_dump_json(indent=2), encoding="utf-8")
    tmp_path.replace(path)


def load_run_state(run_dir: Path) -> RunState:
    return RunState.model_validate_json(_state_path(run_dir).read_text(encoding="utf-8"))


def find_all_run_states(runs_dir: Path, ticket_key: str) -> list[RunState]:
    """Every run for this ticket that has persisted state, oldest first."""
    ticket_runs_dir = runs_dir / ticket_key
    if not ticket_runs_dir.is_dir():
        return []
    states = [
        load_run_state(run_dir) for run_dir in ticket_runs_dir.iterdir() if _state_path(run_dir).exists()
    ]
    return sorted(states, key=lambda s: s.created_at)


class TicketRunner:
    """Runs one ticket through the full lifecycle, start to finish, in a
    single call. Construct once per `settings`/`ticket_source` pair and
    reuse it across tickets (e.g. inside `run --once`'s loop)."""

    def __init__(self, settings: Settings, ticket_source: TicketSource, templates_dir: Path):
        self._settings = settings
        self._tickets = ticket_source
        self._templates_dir = templates_dir
        agent = settings.agent
        self._agent_runner = AgentRunner(
            executable=agent.executable,
            allowed_tools=agent.allowed_tools,
            max_turns=agent.max_turns,
            timeout_seconds=agent.timeout_seconds,
            redaction_patterns=settings.redaction.patterns,
        )

    def run_ticket(self, ticket: Ticket) -> RunState:
        run_id = _new_run_id()
        run_dir = self._settings.paths.runs_dir / ticket.key / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        audit = AuditLog(
            global_path=self._settings.paths.audit_log,
            run_path=run_dir / "audit.jsonl",
            redaction_patterns=self._settings.redaction.patterns,
        )
        audit.record(run_id, ticket.key, "run_started", {"ticket_key": ticket.key}, "ok")
        self._tickets.transition(ticket.key, self._settings.statuses.in_progress)

        route = self._route(ticket, run_id, audit)
        result = self._detect(ticket, route, run_id, audit)
        host, workspace, branch_name = self._prepare_workspace(ticket, route, result, run_dir, run_id, audit)
        baseline = self._run_baseline(ticket, result, workspace, run_dir, run_id, audit)

        now = datetime.now(timezone.utc)
        state = RunState(
            run_id=run_id,
            ticket_key=ticket.key,
            status=RunStatus.STARTED,
            repo_path=route.repo_path,
            base_branch=result.default_branch,
            branch_name=branch_name,
            workspace_path=workspace,
            run_dir=run_dir,
            created_at=now,
            updated_at=now,
        )
        save_run_state(state)

        return self._continue(ticket=ticket, state=state, result=result, host=host, audit=audit, baseline=baseline)

    def _continue(
        self,
        *,
        ticket: Ticket,
        state: RunState,
        result: DetectionResult,
        host: LocalRepoHost,
        audit: AuditLog,
        baseline: ValidationResult,
    ) -> RunState:
        max_attempts = self._settings.agent.max_retries + 1
        attempt = 1
        retry_feedback: Optional[str] = None
        total_duration = 0.0
        total_turns = 0
        deviations = ""
        template_path = self._templates_dir / "implement.md"

        while True:
            prompt = render_prompt(template_path, ticket, result, retry_feedback=retry_feedback)
            try:
                agent_result = self._agent_runner.run(
                    prompt, cwd=state.workspace_path, run_dir=state.run_dir, attempt=attempt
                )
            except AgentError as exc:
                self._fail(ticket, state.run_id, audit, f"Implementation failed on attempt {attempt}: {exc}")
                raise LifecycleError(str(exc)) from exc

            deviations = agent_result.final_message
            total_duration += agent_result.duration_seconds
            total_turns += agent_result.turns_used or 0

            post = Validator(
                build_command=result.build_command,
                test_command=result.test_command,
                cwd=state.workspace_path,
                build_timeout_seconds=self._settings.build.timeout_seconds,
                test_timeout_seconds=self._settings.test.timeout_seconds,
                tail_lines=self._settings.validator.output_tail_lines,
                env_scrub_patterns=self._settings.env_scrub.patterns,
                notes=result.notes,
            ).run()
            (state.run_dir / f"post_validation_attempt{attempt}.json").write_text(
                post.model_dump_json(indent=2), encoding="utf-8"
            )
            audit.record(
                state.run_id, ticket.key, "implement_attempt",
                {"attempt": attempt, "passed": post.passed}, "ok" if post.passed else "error",
                agent_result.duration_seconds,
            )

            if post.passed:
                break
            if attempt >= max_attempts:
                self._fail(
                    ticket, state.run_id, audit,
                    f"Implementation failed validation after {attempt} attempt(s) — see "
                    f"{state.run_dir / f'post_validation_attempt{attempt}.json'}.",
                )
                raise LifecycleError("Implementation validation failed after all retries")

            retry_feedback = render_retry_feedback(attempt + 1, post)
            attempt += 1

        diff_result = DiffGuard(
            worktree_path=state.workspace_path,
            base_branch=state.base_branch,
            protected_patterns=self._settings.diff_guard.protected_patterns,
            max_changed_files=self._settings.diff_guard.max_changed_files,
            secret_patterns=self._settings.redaction.patterns,
        ).check()
        (state.run_dir / "diff_guard.json").write_text(diff_result.model_dump_json(indent=2), encoding="utf-8")
        audit.record(
            state.run_id, ticket.key, "diff_guard", {"changed_files": len(diff_result.changed_files)},
            "ok" if diff_result.passed else "error",
        )
        if not diff_result.passed:
            self._fail(
                ticket, state.run_id, audit, f"DiffGuard rejected the changes: {'; '.join(diff_result.violations)}"
            )
            raise LifecycleError("DiffGuard rejected the run")

        # DiffGuard staged everything, so a clean worktree here means this run
        # produced nothing new to commit. That's either a no-op run (the agent
        # did nothing -- a failure) or a resumed run whose work was already
        # committed by an earlier attempt (fine: keep the existing commit).
        if git_utils.is_clean(state.workspace_path):
            if not diff_result.changed_files:
                message = (
                    "The agent finished without making any changes, and the branch is identical to "
                    f"{state.base_branch}. Nothing was committed. See the transcript in "
                    f"{state.run_dir} for what the agent did."
                )
                self._fail(ticket, state.run_id, audit, message)
                raise LifecycleError("Agent produced no changes")
            commit_sha = git_utils.head_sha(state.workspace_path)
            print(f"  note: no new changes this run; branch already holds the work at {commit_sha[:12]}")
            audit.record(state.run_id, ticket.key, "commit", {"sha": commit_sha, "skipped": True}, "ok")
        else:
            changed_lines = (
                "\n".join(f"- {cf.status} {cf.path}" for cf in diff_result.changed_files) or "(no files changed)"
            )
            commit_message = (
                f"{ticket.key}: {ticket.fields.summary}\n\nChanged files:\n{changed_lines}\n\nRun: {state.run_id}"
            )
            try:
                commit_sha = host.commit(commit_message)
            except (git_utils.GitError, LocalRepoHostError) as exc:
                self._fail(ticket, state.run_id, audit, f"Commit failed: {exc}")
                raise LifecycleError(str(exc)) from exc
            audit.record(state.run_id, ticket.key, "commit", {"sha": commit_sha}, "ok")

        host.publish(state.branch_name)
        audit.record(
            state.run_id, ticket.key, "publish", {"result": host.last_publish_result},
            "ok" if host.last_publish_result in ("pushed", "disabled") else "error",
        )

        report_path = state.run_dir / "report.md"
        write_report(
            report_path=report_path,
            ticket=ticket,
            repo_path=state.repo_path,
            branch_name=state.branch_name,
            detection_result=result,
            baseline=baseline,
            post=post,
            diff_result=diff_result,
            deviations=deviations,
            total_duration_seconds=total_duration,
            total_turns=total_turns,
            attempts=attempt,
            run_id=state.run_id,
            run_dir=state.run_dir,
            global_audit_log=self._settings.paths.audit_log,
            commit_sha=commit_sha,
            publish_result=host.last_publish_result,
        )
        host.open_review(title=f"{ticket.key}: {ticket.fields.summary}", body=report_path.read_text(encoding="utf-8"))
        audit.record(state.run_id, ticket.key, "report", {"report_path": str(report_path)}, "ok")

        self._tickets.add_comment(
            ticket.key, f"Implementation complete and committed ({commit_sha[:12]}). Report: {report_path}"
        )
        self._tickets.transition(ticket.key, self._settings.statuses.in_review)

        state.status = RunStatus.REPORTED
        state.updated_at = datetime.now(timezone.utc)
        save_run_state(state)
        audit.record(state.run_id, ticket.key, "run_complete", {}, "ok")
        return state

    def _fail(self, ticket: Ticket, run_id: str, audit: AuditLog, message: str) -> None:
        self._tickets.add_comment(ticket.key, message)
        self._tickets.transition(ticket.key, self._settings.statuses.failed)
        audit.record(run_id, ticket.key, "run_failed", {"message": message}, "error")

    def _route(self, ticket: Ticket, run_id: str, audit: AuditLog) -> RouteResult:
        start = time.monotonic()
        try:
            route = Router(self._settings.router).route(ticket)
        except RouterError as exc:
            self._fail(ticket, run_id, audit, str(exc))
            raise LifecycleError(str(exc)) from exc
        audit.record(
            run_id, ticket.key, "route", {"repo_path": str(route.repo_path), "base_branch": route.base_branch},
            "ok", time.monotonic() - start,
        )
        return route

    def _detect(self, ticket: Ticket, route: RouteResult, run_id: str, audit: AuditLog) -> DetectionResult:
        start = time.monotonic()
        default_branch_override = route.base_branch if route.base_branch is not None else self._settings.repo.default_branch
        try:
            result = detection.detect(
                route.repo_path, self._settings.detection, default_branch_override=default_branch_override
            )
        except DetectionError as exc:
            self._fail(ticket, run_id, audit, str(exc))
            raise LifecycleError(str(exc)) from exc
        audit.record(
            run_id, ticket.key, "detect",
            {"stack": result.stack, "build_command": result.build_command, "test_command": result.test_command},
            "ok", time.monotonic() - start,
        )
        return result

    def _prepare_workspace(
        self, ticket: Ticket, route: RouteResult, result: DetectionResult, run_dir: Path, run_id: str, audit: AuditLog
    ) -> tuple[LocalRepoHost, Path, str]:
        start = time.monotonic()
        branch = naming.branch_name(
            self._settings.repo.branch_prefix, ticket.key, ticket.fields.summary, self._settings.repo.slug_max_length
        )
        host = LocalRepoHost(
            workspace_dir=self._settings.paths.workspace_dir,
            run_dir=run_dir,
            git_identity_name=self._settings.repo.git_identity.name,
            git_identity_email=self._settings.repo.git_identity.email,
            push_branch=self._settings.repo.push_feature_branch,
            remote=self._settings.repo.remote,
        )
        try:
            workspace = host.prepare_workspace(route.repo_path, result.default_branch, branch)
        except git_utils.GitError as exc:
            self._fail(ticket, run_id, audit, str(exc))
            raise LifecycleError(str(exc)) from exc
        if host.last_action != "created":
            print(f"  note: resumed existing branch '{branch}' ({host.last_action})")
        audit.record(
            run_id, ticket.key, "prepare_workspace",
            {"branch": branch, "workspace": str(workspace), "action": host.last_action},
            "ok", time.monotonic() - start,
        )
        return host, workspace, branch

    def _run_baseline(
        self, ticket: Ticket, result: DetectionResult, workspace: Path, run_dir: Path, run_id: str, audit: AuditLog
    ) -> ValidationResult:
        start = time.monotonic()
        validator = Validator(
            build_command=result.build_command,
            test_command=result.test_command,
            cwd=workspace,
            build_timeout_seconds=self._settings.build.timeout_seconds,
            test_timeout_seconds=self._settings.test.timeout_seconds,
            tail_lines=self._settings.validator.output_tail_lines,
            env_scrub_patterns=self._settings.env_scrub.patterns,
            notes=result.notes,
        )
        baseline = validator.run()
        (run_dir / "baseline.json").write_text(baseline.model_dump_json(indent=2), encoding="utf-8")
        duration = time.monotonic() - start

        if not baseline.passed:
            self._fail(
                ticket, run_id, audit,
                f"Baseline build/test failed on the base branch before any changes were made — "
                f"see {run_dir / 'baseline.json'}. Fix the base branch before retrying this ticket.",
            )
            audit.record(run_id, ticket.key, "baseline", {}, "error", duration)
            raise LifecycleError("Baseline validation failed")

        audit.record(
            run_id, ticket.key, "baseline",
            {"build_command": result.build_command, "test_command": result.test_command}, "ok", duration,
        )
        return baseline
