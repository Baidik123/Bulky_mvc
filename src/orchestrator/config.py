"""Pydantic settings schema mirroring config.example.yaml, plus the YAML loader.

Every key the orchestrator's code reads lives on `Settings` below. Nothing in
the rest of the codebase should hard-code a path, branch name, status string,
tool list, limit or timeout — if a value isn't here, add it here first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

import yaml
from pydantic import BaseModel, ConfigDict, Field


class GitIdentityConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    email: Optional[str] = None


class RepoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path
    default_branch: Optional[str] = None
    branch_prefix: str = "ai"
    slug_max_length: int = 40
    git_identity: GitIdentityConfig = Field(default_factory=GitIdentityConfig)


class ComponentOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")

    component: str
    repo: str
    base_branch: Optional[str] = None


class RouterRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_key: str
    repo: str
    base_branch: Optional[str] = None
    component_overrides: list[ComponentOverride] = Field(default_factory=list)


class RepoEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Path
    base_branch: Optional[str] = None


class RouterConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repos: dict[str, RepoEntry] = Field(default_factory=dict)
    rules: list[RouterRule] = Field(default_factory=list)


class PathsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tickets_dir: Path = Path("./data/tickets")
    runs_dir: Path = Path("./runs")
    workspace_dir: Path = Path("./workspaces")
    audit_log: Path = Path("./audit/events.jsonl")


class StatusesConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    backlog: str = "Backlog"
    ready: str = "Ready for Dev"
    in_progress: str = "In Progress"
    awaiting_approval: str = "Awaiting Approval"
    in_review: str = "In Review"
    failed: str = "Failed"
    rejected: str = "Rejected"


class DetectionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force_stack: Optional[str] = None
    build_command: Optional[str] = None
    test_command: Optional[str] = None


class BuildConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timeout_seconds: int = 600


class TestConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timeout_seconds: int = 600


class ValidatorConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    output_tail_lines: int = 200


class EnvScrubConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patterns: list[str] = Field(
        default_factory=lambda: ["*_API_KEY", "*_TOKEN", "*_SECRET", "*_PASSWORD"]
    )


class RedactionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patterns: list[str] = Field(
        default_factory=lambda: [
            r"(?i)api[_-]?key",
            r"(?i)secret",
            r"(?i)token",
            r"(?i)password",
        ]
    )


class AgentTurnsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: int = 20
    implement: int = 40


class AgentTimeoutConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: int = 600
    implement: int = 1800


class AgentAllowedToolsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    plan: list[str] = Field(default_factory=lambda: ["Read", "Grep", "Glob"])
    implement: list[str] = Field(default_factory=list)


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # A list lets you invoke via an explicit interpreter + script path
    # (e.g. ["python", "claude_wrapper.py"]) instead of a single PATH-resolved name.
    executable: Union[str, list[str]] = "claude"
    max_turns: AgentTurnsConfig = Field(default_factory=AgentTurnsConfig)
    timeout_seconds: AgentTimeoutConfig = Field(default_factory=AgentTimeoutConfig)
    allowed_tools: AgentAllowedToolsConfig = Field(default_factory=AgentAllowedToolsConfig)
    require_plan_approval: bool = True
    max_retries: int = 2


class DiffGuardConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_changed_files: int = 25
    protected_patterns: list[str] = Field(default_factory=list)


class WatchConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    poll_interval_seconds: int = 30


class ProjectConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project: ProjectConfig
    comment_author: str = "orchestrator"
    paths: PathsConfig = Field(default_factory=PathsConfig)
    repo: RepoConfig
    router: RouterConfig = Field(default_factory=RouterConfig)
    statuses: StatusesConfig = Field(default_factory=StatusesConfig)
    trigger_label: str = "ai-ready"
    detection: DetectionConfig = Field(default_factory=DetectionConfig)
    build: BuildConfig = Field(default_factory=BuildConfig)
    test: TestConfig = Field(default_factory=TestConfig)
    validator: ValidatorConfig = Field(default_factory=ValidatorConfig)
    env_scrub: EnvScrubConfig = Field(default_factory=EnvScrubConfig)
    redaction: RedactionConfig = Field(default_factory=RedactionConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    diff_guard: DiffGuardConfig = Field(default_factory=DiffGuardConfig)
    watch: WatchConfig = Field(default_factory=WatchConfig)


class ConfigError(Exception):
    """Raised when config.yaml is missing or fails schema validation."""


_PATH_FIELDS_BY_MODEL: dict[type[BaseModel], tuple[str, ...]] = {
    PathsConfig: ("tickets_dir", "runs_dir", "workspace_dir", "audit_log"),
    RepoConfig: ("path",),
    RepoEntry: ("path",),
}


def _resolve_paths(model: BaseModel, base_dir: Path) -> None:
    """Resolve every Path field on `model` (and nested models) relative to base_dir."""
    field_names = _PATH_FIELDS_BY_MODEL.get(type(model), ())
    for name in field_names:
        value: Path = getattr(model, name)
        if not value.is_absolute():
            setattr(model, name, (base_dir / value).resolve())

    for name in type(model).model_fields:
        value = getattr(model, name)
        if isinstance(value, BaseModel):
            _resolve_paths(value, base_dir)
        elif isinstance(value, dict):
            for item in value.values():
                if isinstance(item, BaseModel):
                    _resolve_paths(item, base_dir)
        elif isinstance(value, list):
            for item in value:
                if isinstance(item, BaseModel):
                    _resolve_paths(item, base_dir)


def find_config_path(explicit: Optional[Path] = None) -> Path:
    """Locate config.yaml: an explicit path wins, else ./config.yaml in the CWD."""
    if explicit is not None:
        if not explicit.exists():
            raise ConfigError(f"Config file not found: {explicit}")
        return explicit

    default_path = Path.cwd() / "config.yaml"
    if not default_path.exists():
        raise ConfigError(
            "No config.yaml found in the current directory. "
            "Run `orchestrator init` first, or pass --config <path>."
        )
    return default_path


def load_settings(config_path: Optional[Path] = None) -> Settings:
    """Load and validate config.yaml, resolving relative paths against its directory."""
    resolved_config_path = find_config_path(config_path)

    try:
        raw = yaml.safe_load(resolved_config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Could not parse {resolved_config_path}: {exc}") from exc

    try:
        settings = Settings.model_validate(raw)
    except Exception as exc:  # pydantic.ValidationError
        raise ConfigError(f"Invalid config at {resolved_config_path}:\n{exc}") from exc

    _resolve_paths(settings, resolved_config_path.parent)
    return settings
