"""Orchestrates one ticket through steps 1-5 of the run lifecycle: routing,
detection, worktree creation, baseline validation, and the plan phase with
its approval gate. Steps 6-10 (implement, validate, diff guard, commit,
report) are built in Phase 4 — see the comment in run_ticket() for exactly
where that picks up.

Fail-safe by construction: any failure along the way comments the ticket
with a clear reason, transitions it to Failed, and raises LifecycleError.
Nothing here ever deletes a worktree or branch.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Optional

from pydantic import BaseModel

from . import detection, git_utils, naming
from .agent_runner import AgentError, AgentPhase, AgentRunner
from .audit import AuditLog
from .config import Settings
from .detection import DetectionError, DetectionResult
from .models import Plan, Ticket
from .prompts import render_plan_prompt
from .repo_hosts.local import LocalRepoHost
from .router import RouteResult, Router, RouterError
from .ticket_sources.base import TicketSource
from .validator import Validator


class RunStatus(str, Enum):
    STARTED = "started"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    FAILED = "failed"
    REJECTED = "rejected"


class RunState(BaseModel):
    run_id: str
    ticket_key: str
    status: RunStatus
    repo_path: Path
    base_branch: str
    branch_name: str
    workspace_path: Path
    run_dir: Path
    plan_path: Optional[Path] = None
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


def find_latest_run_state(runs_dir: Path, ticket_key: str) -> Optional[RunState]:
    """The most recently updated run for this ticket that has persisted state, or
    None if it has never been run."""
    ticket_runs_dir = runs_dir / ticket_key
    if not ticket_runs_dir.is_dir():
        return None
    states = []
    for run_dir in ticket_runs_dir.iterdir():
        if _state_path(run_dir).exists():
            states.append(load_run_state(run_dir))
    if not states:
        return None
    return max(states, key=lambda s: s.updated_at)


def _render_plan_markdown(plan: Plan) -> str:
    lines = ["# Plan", "", "## Understanding", plan.understanding, "", "## Files"]
    lines += [f"- `{f.path}` — {f.reason}" for f in plan.files] or ["(none)"]
    lines += ["", "## Conventions followed"]
    lines += [f"- {c}" for c in plan.conventions] or ["(none)"]
    lines += ["", "## Risks"]
    lines += [f"- {r}" for r in plan.risks] or ["(none)"]
    lines += ["", "## Validation approach", plan.validation_approach]
    return "\n".join(lines) + "\n"


class TicketRunner:
    """Runs one ticket through steps 1-5. Construct once per `settings`/`ticket_source`
    pair and reuse it across tickets (e.g. inside `run --once`'s loop)."""

    def __init__(self, settings: Settings, ticket_source: TicketSource, templates_dir: Path):
        self._settings = settings
        self._tickets = ticket_source
        self._templates_dir = templates_dir
        agent = settings.agent
        self._agent_runner = AgentRunner(
            executable=agent.executable,
            allowed_tools={AgentPhase.PLAN: agent.allowed_tools.plan, AgentPhase.IMPLEMENT: agent.allowed_tools.implement},
            max_turns={AgentPhase.PLAN: agent.max_turns.plan, AgentPhase.IMPLEMENT: agent.max_turns.implement},
            timeout_seconds={
                AgentPhase.PLAN: agent.timeout_seconds.plan,
                AgentPhase.IMPLEMENT: agent.timeout_seconds.implement,
            },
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
        workspace, branch_name = self._prepare_workspace(ticket, route, result, run_dir, run_id, audit)
        self._run_baseline(ticket, result, workspace, run_dir, run_id, audit)
        plan, plan_path = self._run_plan_phase(ticket, result, workspace, run_dir, run_id, audit)

        now = datetime.now(timezone.utc)
        if self._settings.agent.require_plan_approval:
            self._tickets.transition(ticket.key, self._settings.statuses.awaiting_approval)
            self._tickets.add_comment(
                ticket.key,
                f"Plan ready for review: {plan_path}. Run `orchestrator approve {ticket.key}` or "
                f"`orchestrator reject {ticket.key} --reason \"...\"`.",
            )
            status = RunStatus.AWAITING_APPROVAL
            audit.record(run_id, ticket.key, "plan_complete", {}, "awaiting_approval")
        else:
            # Phase B (implement) isn't built yet — arrives in Phase 4. Fail cleanly
            # rather than pretend to continue past the plan.
            self._fail(
                ticket,
                run_id,
                audit,
                "agent.require_plan_approval is false, but the implement phase isn't built yet "
                "(arrives in Phase 4). Set agent.require_plan_approval: true to stop at the plan "
                "for manual review in the meantime.",
            )
            raise LifecycleError("Implement phase not available yet (Phase 4)")

        state = RunState(
            run_id=run_id,
            ticket_key=ticket.key,
            status=status,
            repo_path=route.repo_path,
            base_branch=result.default_branch,
            branch_name=branch_name,
            workspace_path=workspace,
            run_dir=run_dir,
            plan_path=plan_path,
            created_at=now,
            updated_at=now,
        )
        save_run_state(state)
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
    ) -> tuple[Path, str]:
        start = time.monotonic()
        branch = naming.branch_name(
            self._settings.repo.branch_prefix, ticket.key, ticket.fields.summary, self._settings.repo.slug_max_length
        )
        host = LocalRepoHost(
            workspace_dir=self._settings.paths.workspace_dir,
            run_dir=run_dir,
            git_identity_name=self._settings.repo.git_identity.name,
            git_identity_email=self._settings.repo.git_identity.email,
        )
        try:
            workspace = host.prepare_workspace(route.repo_path, result.default_branch, branch)
        except git_utils.GitError as exc:
            self._fail(ticket, run_id, audit, str(exc))
            raise LifecycleError(str(exc)) from exc
        audit.record(
            run_id, ticket.key, "prepare_workspace",
            {"branch": branch, "workspace": str(workspace)}, "ok", time.monotonic() - start,
        )
        return workspace, branch

    def _run_baseline(
        self, ticket: Ticket, result: DetectionResult, workspace: Path, run_dir: Path, run_id: str, audit: AuditLog
    ) -> None:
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

    def _run_plan_phase(
        self, ticket: Ticket, result: DetectionResult, workspace: Path, run_dir: Path, run_id: str, audit: AuditLog
    ) -> tuple[Plan, Path]:
        start = time.monotonic()
        template_path = self._templates_dir / "phase_a_plan.md"
        prompt = render_plan_prompt(template_path, ticket, result)

        try:
            agent_result = self._agent_runner.run(AgentPhase.PLAN, prompt, cwd=workspace, run_dir=run_dir)
        except AgentError as exc:
            self._fail(ticket, run_id, audit, f"Plan phase failed: {exc}")
            raise LifecycleError(str(exc)) from exc

        try:
            plan = Plan.model_validate(json.loads(agent_result.final_message))
        except Exception as exc:
            self._fail(
                ticket, run_id, audit,
                f"Plan phase did not return a valid plan: {exc}. See {agent_result.stream_log_path}.",
            )
            raise LifecycleError(str(exc)) from exc

        plan_json_path = run_dir / "plan.json"
        plan_md_path = run_dir / "plan.md"
        plan_json_path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
        plan_md_path.write_text(_render_plan_markdown(plan), encoding="utf-8")

        audit.record(
            run_id, ticket.key, "plan_phase", {"turns_used": agent_result.turns_used}, "ok", time.monotonic() - start
        )
        return plan, plan_json_path
