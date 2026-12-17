"""Renders report.md: the single human-facing summary of a run, from the
ticket through to the exact commands needed to review and merge manually."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from .detection import DetectionResult
from .diff_guard import DiffGuardResult
from .models import Ticket
from .validator import ValidationResult


_PUBLISH_DESCRIPTIONS = {
    "pushed": "yes, pushed to the remote",
    "disabled": "no (repo.push_feature_branch is false) -- local only",
    "no_remote": "no -- configured remote was not found",
    "failed": "no -- push failed (see console/audit log)",
}


def _validation_lines(label: str, result: ValidationResult) -> list[str]:
    lines = [f"**{label}**", ""]
    if result.build_command:
        status = "TIMED OUT" if result.build_timed_out else f"exit {result.build_exit_code}"
        duration = f"{result.build_duration_seconds:.1f}s" if result.build_duration_seconds is not None else "?"
        lines.append(f"- Build: `{result.build_command}` -> {status} ({duration})")
    else:
        lines.append("- Build: (none)")
    if result.tests_ran:
        status = "TIMED OUT" if result.test_timed_out else f"exit {result.test_exit_code}"
        duration = f"{result.test_duration_seconds:.1f}s" if result.test_duration_seconds is not None else "?"
        lines.append(f"- Tests: `{result.test_command}` -> {status} ({duration})")
    else:
        note = f" ({'; '.join(result.notes)})" if result.notes else ""
        lines.append(f"- Tests: not run{note}")
    return lines


def write_report(
    *,
    report_path: Path,
    ticket: Ticket,
    repo_path: Path,
    branch_name: str,
    detection_result: DetectionResult,
    baseline: ValidationResult,
    post: ValidationResult,
    diff_result: DiffGuardResult,
    deviations: str,
    total_duration_seconds: float,
    total_turns: int,
    attempts: int,
    run_id: str,
    run_dir: Path,
    global_audit_log: Path,
    commit_sha: str,
    publish_result: Optional[str] = None,
) -> Path:
    lines: list[str] = [f"# Report: {ticket.key}: {ticket.fields.summary}", ""]

    lines += ["## Ticket", "", f"- Key: {ticket.key}", f"- Summary: {ticket.fields.summary}", ""]
    lines += ["### Description", ticket.fields.description or "(none)", ""]
    lines += ["### Acceptance criteria"]
    lines += [f"- {c}" for c in ticket.fields.acceptance_criteria] or ["(none)"]
    lines.append("")

    lines += [
        "## Routing and branch",
        "",
        f"- Repo: `{repo_path}`",
        f"- Base branch: `{detection_result.default_branch}`",
        f"- Feature branch: `{branch_name}`",
        f"- Commit: `{commit_sha}`",
        f"- Published: {_PUBLISH_DESCRIPTIONS.get(publish_result, 'not attempted')}",
        "",
    ]

    lines += [
        "## Detected stack and commands",
        "",
        f"- Stack: {detection_result.stack}",
        f"- Build command: `{detection_result.build_command or '(none)'}`",
        f"- Test command: `{detection_result.test_command or '(none)'}`",
    ]
    lines += [f"- Note: {n}" for n in detection_result.notes]
    lines.append("")

    lines += ["## Files changed", "", "```", diff_result.diff_stat.strip() or "(no changes)", "```", ""]

    lines += ["## Build and test results", ""]
    lines += _validation_lines("Before (baseline)", baseline)
    lines.append("")
    lines += _validation_lines("After (post-implementation)", post)
    lines.append("")

    lines += ["## DiffGuard results", "", f"- Passed: {diff_result.passed}"]
    if diff_result.violations:
        lines += ["- Violations:"] + [f"  - {v}" for v in diff_result.violations]
    else:
        lines.append("- No violations.")
    lines.append("")

    lines += ["## Agent deviations", "", deviations.strip() or "None reported.", ""]

    lines += [
        "## Duration and turns",
        "",
        f"- Agent attempts: {attempts}",
        f"- Total agent time: {total_duration_seconds:.1f}s",
        f"- Total agent turns: {total_turns}",
        "",
    ]

    lines += [
        "## Audit log",
        "",
        f"- Run-specific: `{run_dir / 'audit.jsonl'}`",
        f"- Global: `{global_audit_log}`",
        "",
    ]

    lines += [
        "## Commands to review and merge manually",
        "",
        "```powershell",
        f'git -C "{repo_path}" log --oneline {detection_result.default_branch}..{branch_name}',
        # Three dots, not two: diffs against the merge-base rather than
        # {default_branch}'s current tip, so commits {default_branch} has
        # gained since this branch forked don't show up as spurious changes.
        f'git -C "{repo_path}" diff {detection_result.default_branch}...{branch_name}',
        f'git -C "{repo_path}" checkout {branch_name}',
        "# after review, merge it yourself, e.g.:",
        f'git -C "{repo_path}" checkout {detection_result.default_branch}',
        f'git -C "{repo_path}" merge --no-ff {branch_name}',
        "```",
        "",
        f"Run id: {run_id}",
        "",
    ]

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines), encoding="utf-8")
    return report_path
