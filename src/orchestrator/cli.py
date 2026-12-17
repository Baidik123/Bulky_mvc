"""Typer CLI. `init`, `ticket *`, `run`, `watch`, and `cleanup` are fully
wired. There is no `approve`/`reject` -- runs are fully autonomous, with no
plan phase or human checkpoint.
"""

from __future__ import annotations

import signal
import subprocess
import time
from pathlib import Path
from typing import List, Optional

import typer

from . import detection, git_utils
from .agent_runner import AgentNotFoundError
from .config import ConfigError, Settings, load_settings
from .lifecycle import LifecycleError, TicketRunner, find_all_run_states
from .ticket_sources.base import TicketNotFoundError
from .ticket_sources.local import LocalTicketSource

app = typer.Typer(help="Ticket -> branch -> AI implementation -> validation -> commit -> report orchestrator")
ticket_app = typer.Typer(help="Manage local tickets (simulates Jira until a real adapter exists)")
app.add_typer(ticket_app, name="ticket")


def _load_settings_or_exit(config: Optional[Path]) -> Settings:
    try:
        return load_settings(config)
    except ConfigError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1)


def _ticket_source(settings: Settings) -> LocalTicketSource:
    return LocalTicketSource(
        tickets_dir=settings.paths.tickets_dir,
        project_key=settings.project.key,
        default_status=settings.statuses.backlog,
        ready_status=settings.statuses.ready,
        trigger_label=settings.trigger_label,
        comment_author=settings.comment_author,
    )


def _find_config_example() -> Optional[Path]:
    candidates = [
        Path.cwd() / "config.example.yaml",
        Path(__file__).resolve().parent.parent.parent / "config.example.yaml",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _find_templates_dir() -> Path:
    candidates = [
        Path.cwd() / "templates",
        Path(__file__).resolve().parent.parent.parent / "templates",
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    typer.secho("Error: could not find the templates/ directory.", fg=typer.colors.RED)
    raise typer.Exit(code=1)


def _build_runner_or_exit(settings: Settings, source: LocalTicketSource) -> TicketRunner:
    """Constructs the TicketRunner, turning a misconfigured agent executable
    into a clear one-line error instead of a traceback."""
    try:
        return TicketRunner(settings, source, _find_templates_dir())
    except AgentNotFoundError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1)


def _dedupe_existing_by_workspace(states: list) -> list:
    """Keeps one entry per resolved workspace path, dropping paths that no
    longer exist on disk. A ticket's branch name (and therefore its worktree
    folder) comes only from the ticket itself, not the run attempt, so every
    retry's RunState points at the SAME physical path -- without this, acting
    on "every run" would try the same worktree once per retry."""
    by_path = {}
    for state in states:
        if state.workspace_path.exists():
            by_path[state.workspace_path.resolve()] = state
    return list(by_path.values())


def _process_ready_tickets(runner: TicketRunner, source: LocalTicketSource, should_stop=lambda: False) -> int:
    """Runs every currently-ready ticket to completion (or failure) and
    returns the number of failures. Each ticket's full lifecycle runs to
    completion before the next one starts; `should_stop` is checked only
    between tickets, never mid-run."""
    tickets = source.list_ready()
    failures = 0
    for ticket in tickets:
        if should_stop():
            break
        typer.echo(f"== {ticket.key}: {ticket.fields.summary} ==")
        try:
            state = runner.run_ticket(ticket)
        except LifecycleError as exc:
            failures += 1
            typer.secho(f"  failed: {exc}", fg=typer.colors.RED)
            continue
        typer.secho(f"  {state.status.value} — report at {state.run_dir / 'report.md'}", fg=typer.colors.GREEN)
    if not tickets:
        typer.echo("No ready tickets.")
    return failures


@app.command()
def init(
    repo_path: Optional[str] = typer.Option(None, "--repo-path", help="Path to the target git repo"),
    project_key: Optional[str] = typer.Option(None, "--project-key", help="Project key prefix for ticket keys"),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing config.yaml without asking"),
) -> None:
    """Write config.yaml from config.example.yaml, validating the target repo."""
    config_yaml_path = Path.cwd() / "config.yaml"
    if config_yaml_path.exists() and not force:
        overwrite = typer.confirm(f"{config_yaml_path} already exists. Overwrite?", default=False)
        if not overwrite:
            typer.echo("Aborted.")
            raise typer.Exit(code=1)

    if repo_path is None:
        repo_path = typer.prompt("Target repo path")
    if project_key is None:
        project_key = typer.prompt("Project key")

    resolved_repo = Path(repo_path).expanduser().resolve()
    if not resolved_repo.is_dir():
        typer.secho(f"Error: {resolved_repo} is not a directory.", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    check = subprocess.run(
        ["git", "-C", str(resolved_repo), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
    )
    if check.returncode != 0 or check.stdout.strip() != "true":
        typer.secho(f"Error: {resolved_repo} is not a git repository.", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    example_path = _find_config_example()
    if example_path is None:
        typer.secho("Error: could not find config.example.yaml.", fg=typer.colors.RED)
        raise typer.Exit(code=1)

    text = example_path.read_text(encoding="utf-8")
    text = text.replace('key: "DEMO"', f'key: "{project_key}"')
    text = text.replace('path: "./Bulky_mvc"', f'path: "{resolved_repo.as_posix()}"')
    config_yaml_path.write_text(text, encoding="utf-8")

    typer.secho(f"Wrote {config_yaml_path}", fg=typer.colors.GREEN)
    typer.echo(f"  project.key = {project_key}")
    typer.echo(f"  repo.path   = {resolved_repo.as_posix()}")
    typer.echo()

    settings = _load_settings_or_exit(config_yaml_path)
    try:
        result = detection.detect(
            settings.repo.path, settings.detection, default_branch_override=settings.repo.default_branch
        )
    except detection.DetectionError as exc:
        typer.secho(f"Detection could not complete: {exc}", fg=typer.colors.YELLOW)
        return

    typer.echo(f"Detected stack:    {result.stack}")
    typer.echo(f"Default branch:    {result.default_branch}")
    typer.echo(f"Build command:     {result.build_command or '(none)'}")
    typer.echo(f"Test command:      {result.test_command or '(none)'}")
    for note in result.notes:
        typer.echo(f"  note: {note}")


@ticket_app.command("new")
def ticket_new(
    summary: Optional[str] = typer.Option(None, "--summary"),
    description: Optional[str] = typer.Option(None, "--description"),
    acceptance_criteria: Optional[List[str]] = typer.Option(
        None, "--acceptance-criteria", help="Repeat the flag for multiple criteria"
    ),
    labels: Optional[List[str]] = typer.Option(None, "--label", help="Repeat the flag for multiple labels"),
    components: Optional[List[str]] = typer.Option(
        None, "--component", help="Repeat the flag for multiple components"
    ),
    config: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Create a ticket, interactively if no flags are given."""
    settings = _load_settings_or_exit(config)
    source = _ticket_source(settings)

    interactive = summary is None
    if interactive:
        summary = typer.prompt("Summary")
        description = typer.prompt("Description", default="", show_default=False)
        typer.echo("Acceptance criteria (one per line, empty line to finish):")
        criteria: List[str] = []
        while True:
            line = typer.prompt("  -", default="", show_default=False)
            if not line:
                break
            criteria.append(line)
        labels_line = typer.prompt("Labels (comma-separated)", default="", show_default=False)
        components_line = typer.prompt("Components (comma-separated)", default="", show_default=False)
        final_labels = [part.strip() for part in labels_line.split(",") if part.strip()]
        final_components = [part.strip() for part in components_line.split(",") if part.strip()]
    else:
        description = description or ""
        criteria = list(acceptance_criteria or [])
        final_labels = list(labels or [])
        final_components = list(components or [])

    ticket = source.create(
        summary=summary,
        description=description,
        acceptance_criteria=criteria,
        labels=final_labels,
        components=final_components,
    )
    typer.secho(ticket.key, fg=typer.colors.GREEN, bold=True)


@ticket_app.command("list")
def ticket_list(config: Optional[Path] = typer.Option(None, "--config")) -> None:
    """List every ticket (any status)."""
    settings = _load_settings_or_exit(config)
    source = _ticket_source(settings)
    tickets = source.list_all()
    if not tickets:
        typer.echo("No tickets yet. Create one with `orchestrator ticket new`.")
        return

    width_key = max(len(t.key) for t in tickets)
    width_status = max(len(t.fields.status) for t in tickets)
    for ticket in tickets:
        typer.echo(f"{ticket.key.ljust(width_key)}  {ticket.fields.status.ljust(width_status)}  {ticket.fields.summary}")


@ticket_app.command("show")
def ticket_show(key: str, config: Optional[Path] = typer.Option(None, "--config")) -> None:
    """Show full ticket detail including comments."""
    settings = _load_settings_or_exit(config)
    source = _ticket_source(settings)
    try:
        ticket = source.get(key)
    except TicketNotFoundError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1)

    typer.secho(f"{ticket.key}: {ticket.fields.summary}", bold=True)
    typer.echo(f"Status: {ticket.fields.status}")
    typer.echo(f"Labels: {', '.join(ticket.fields.labels) or '(none)'}")
    typer.echo(f"Components: {', '.join(ticket.fields.components) or '(none)'}")
    typer.echo()
    typer.echo("Description:")
    typer.echo(ticket.fields.description or "(none)")
    typer.echo()
    typer.echo("Acceptance criteria:")
    if ticket.fields.acceptance_criteria:
        for line in ticket.fields.acceptance_criteria:
            typer.echo(f"  - {line}")
    else:
        typer.echo("  (none)")

    if ticket.comments:
        typer.echo()
        typer.echo("Comments:")
        for comment in ticket.comments:
            typer.echo(f"  [{comment.timestamp.isoformat()}] {comment.author}: {comment.body}")


@ticket_app.command("ready")
def ticket_ready(key: str, config: Optional[Path] = typer.Option(None, "--config")) -> None:
    """Move a ticket to the configured 'ready' status (simulates a Jira transition)."""
    settings = _load_settings_or_exit(config)
    source = _ticket_source(settings)
    try:
        ticket = source.get(key)
    except TicketNotFoundError as exc:
        typer.secho(str(exc), fg=typer.colors.RED)
        raise typer.Exit(code=1)

    source.transition(key, settings.statuses.ready)
    typer.secho(f"{key} -> {settings.statuses.ready}", fg=typer.colors.GREEN)
    if settings.trigger_label not in ticket.fields.labels:
        typer.secho(
            f"Note: {key} doesn't have the trigger label '{settings.trigger_label}' yet — "
            "it won't be picked up by `run`/`watch` until that label is added.",
            fg=typer.colors.YELLOW,
        )


@app.command()
def run(
    once: bool = typer.Option(True, "--once", help="Process all currently-ready tickets once, then exit."),
    config: Optional[Path] = typer.Option(None, "--config"),
) -> None:
    """Process ready tickets one at a time, then exit.

    Each ticket runs the full lifecycle end to end, fully autonomously:
    route, detect, worktree, baseline, implement (with retries), DiffGuard,
    commit, publish, report. For continuous polling, use `watch` instead.
    """
    if not once:
        typer.secho("`run` always processes the current batch once; use `watch` for continuous polling.", fg=typer.colors.YELLOW)
        raise typer.Exit(code=1)

    settings = _load_settings_or_exit(config)
    source = _ticket_source(settings)
    runner = _build_runner_or_exit(settings, source)

    failures = _process_ready_tickets(runner, source)
    if failures:
        raise typer.Exit(code=1)


@app.command()
def watch(config: Optional[Path] = typer.Option(None, "--config")) -> None:
    """Poll for ready tickets at the configured interval until Ctrl+C.

    A Ctrl+C is only honored between steps (between tickets, or while
    waiting for the next poll) -- it never interrupts a ticket mid-run.
    """
    settings = _load_settings_or_exit(config)
    source = _ticket_source(settings)
    runner = _build_runner_or_exit(settings, source)
    interval = settings.watch.poll_interval_seconds

    stop_requested = False

    def _request_stop(signum, frame) -> None:
        nonlocal stop_requested
        stop_requested = True
        typer.echo("\nStopping after the current step (Ctrl+C received)...")

    previous_handler = signal.signal(signal.SIGINT, _request_stop)
    try:
        typer.echo(f"Watching for ready tickets every {interval}s. Press Ctrl+C to stop.")
        while not stop_requested:
            _process_ready_tickets(runner, source, should_stop=lambda: stop_requested)
            for _ in range(interval):
                if stop_requested:
                    break
                time.sleep(1)
    finally:
        signal.signal(signal.SIGINT, previous_handler)

    typer.echo("Stopped.")


@app.command()
def cleanup(
    key: str,
    config: Optional[Path] = typer.Option(None, "--config"),
    yes: bool = typer.Option(False, "--yes", help="Skip the confirmation prompt"),
) -> None:
    """Remove a ticket's worktree(s) only, after confirmation. Keeps the branch(es)."""
    settings = _load_settings_or_exit(config)
    states = find_all_run_states(settings.paths.runs_dir, key)
    existing = _dedupe_existing_by_workspace(states)
    if not existing:
        typer.echo(f"No worktrees found for {key}.")
        return

    typer.echo(f"Found {len(existing)} worktree(s) for {key}:")
    for state in existing:
        typer.echo(f"  - {state.workspace_path} (branch {state.branch_name}, run {state.run_id})")

    if not yes:
        confirmed = typer.confirm("Remove these worktrees? The branches will be kept.", default=False)
        if not confirmed:
            typer.echo("Aborted.")
            raise typer.Exit(code=1)

    for state in existing:
        try:
            git_utils.worktree_remove(state.repo_path, state.workspace_path, force=True)
            typer.secho(f"Removed {state.workspace_path}", fg=typer.colors.GREEN)
        except git_utils.GitError as exc:
            typer.secho(f"Failed to remove {state.workspace_path}: {exc}", fg=typer.colors.RED)


if __name__ == "__main__":
    app()
