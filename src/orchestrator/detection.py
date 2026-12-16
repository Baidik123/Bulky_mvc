"""Target-repo stack/build/test detection. One rule table (below), extendable
in this one module. Never guesses: ambiguity or a dirty repo always raises,
asking for a config value rather than picking something."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable, Optional

from pydantic import BaseModel, Field

from . import git_utils
from .config import DetectionConfig

_DetectResult = tuple[Optional[str], Optional[str], bool, list[str]]


class DetectionError(Exception):
    """Base for all detection failures that should stop the run and ask for config."""


class RepoNotCleanError(DetectionError):
    pass


class AmbiguousStackError(DetectionError):
    pass


class AmbiguousBuildTargetError(DetectionError):
    pass


class DetectionResult(BaseModel):
    stack: str
    default_branch: str
    build_command: Optional[str] = None
    test_command: Optional[str] = None
    tests_detected: bool
    notes: list[str] = Field(default_factory=list)


_DOTNET_TEST_PACKAGES = (
    "microsoft.net.test.sdk",
    "xunit",
    "nunit",
    "mstest.testframework",
)


def _detect_dotnet(repo_path: Path, overrides: DetectionConfig) -> _DetectResult:
    notes: list[str] = []
    sln_files = sorted(repo_path.glob("*.sln"))

    if overrides.build_command:
        build_command = overrides.build_command
    elif len(sln_files) == 1:
        build_command = f'dotnet build "{sln_files[0].name}"'
    elif len(sln_files) > 1:
        raise AmbiguousBuildTargetError(
            f"Multiple .sln files found ({[p.name for p in sln_files]}) — "
            "set detection.build_command in config.yaml to disambiguate."
        )
    else:
        csproj_files = sorted(repo_path.glob("*.csproj"))
        if len(csproj_files) == 1:
            build_command = f'dotnet build "{csproj_files[0].name}"'
        else:
            raise AmbiguousBuildTargetError(
                "No .sln file and not exactly one .csproj at the repo root — "
                "set detection.build_command in config.yaml."
            )

    test_projects = []
    for csproj in repo_path.rglob("*.csproj"):
        text = csproj.read_text(encoding="utf-8", errors="ignore").lower()
        if any(pkg in text for pkg in _DOTNET_TEST_PACKAGES):
            test_projects.append(csproj)

    if overrides.test_command:
        test_command: Optional[str] = overrides.test_command
        tests_detected = True
    elif test_projects:
        tests_detected = True
        if sln_files:
            test_command = f'dotnet test "{sln_files[0].name}"'
        else:
            test_command = f'dotnet test "{test_projects[0].relative_to(repo_path)}"'
    else:
        tests_detected = False
        test_command = None
        notes.append("No tests detected: validated by build only")

    return build_command, test_command, tests_detected, notes


_NODE_PLACEHOLDER_TEST_SCRIPT = 'echo "Error: no test specified" && exit 1'


def _detect_node(repo_path: Path, overrides: DetectionConfig) -> _DetectResult:
    notes: list[str] = []
    scripts: dict = {}
    package_json = repo_path / "package.json"
    if package_json.exists():
        try:
            scripts = json.loads(package_json.read_text(encoding="utf-8")).get("scripts", {}) or {}
        except json.JSONDecodeError:
            scripts = {}

    if overrides.build_command:
        build_command: Optional[str] = overrides.build_command
    elif "build" in scripts:
        build_command = "npm run build"
    else:
        build_command = None
        notes.append("No build step detected")

    if overrides.test_command:
        test_command: Optional[str] = overrides.test_command
        tests_detected = True
    elif "test" in scripts and scripts["test"].strip() != _NODE_PLACEHOLDER_TEST_SCRIPT:
        test_command = "npm test"
        tests_detected = True
    else:
        test_command = None
        tests_detected = False
        notes.append("No tests detected: validated by build only")

    return build_command, test_command, tests_detected, notes


def _pyproject_has_pytest_section(repo_path: Path) -> bool:
    pyproject = repo_path / "pyproject.toml"
    if not pyproject.exists():
        return False
    return "[tool.pytest" in pyproject.read_text(encoding="utf-8", errors="ignore")


def _detect_python(repo_path: Path, overrides: DetectionConfig) -> _DetectResult:
    notes: list[str] = []

    if overrides.build_command:
        build_command: Optional[str] = overrides.build_command
    else:
        build_command = None
        notes.append("No build step detected")

    if overrides.test_command:
        test_command: Optional[str] = overrides.test_command
        tests_detected = True
    else:
        has_pytest_config = (
            (repo_path / "pytest.ini").exists()
            or (repo_path / "tox.ini").exists()
            or _pyproject_has_pytest_section(repo_path)
        )
        has_tests = (repo_path / "tests").is_dir() or any(repo_path.glob("test_*.py"))
        if has_pytest_config:
            test_command = "python -m pytest"
            tests_detected = True
        elif has_tests:
            test_command = "python -m unittest discover"
            tests_detected = True
        else:
            test_command = None
            tests_detected = False
            notes.append("No tests detected: validated by build only")

    return build_command, test_command, tests_detected, notes


_STACK_MARKERS: dict[str, tuple[str, ...]] = {
    "dotnet": ("*.sln", "*.csproj"),
    "node": ("package.json",),
    "python": ("pyproject.toml", "requirements.txt"),
}

_STACK_DETECTORS: dict[str, Callable[[Path, DetectionConfig], _DetectResult]] = {
    "dotnet": _detect_dotnet,
    "node": _detect_node,
    "python": _detect_python,
}


def _present_stacks(repo_path: Path) -> list[str]:
    present = []
    for stack, markers in _STACK_MARKERS.items():
        if any(any(repo_path.glob(marker)) for marker in markers):
            present.append(stack)
    return present


def detect(
    repo_path: Path,
    overrides: DetectionConfig,
    default_branch_override: Optional[str] = None,
) -> DetectionResult:
    if not git_utils.is_clean(repo_path):
        raise RepoNotCleanError(
            f"{repo_path} has uncommitted changes. Commit, stash, or clean it before running the orchestrator."
        )

    default_branch = git_utils.get_default_branch(repo_path, default_branch_override)

    if overrides.force_stack:
        stack = overrides.force_stack
        if stack not in _STACK_DETECTORS:
            raise DetectionError(
                f"Unknown detection.force_stack '{stack}'. Known stacks: {sorted(_STACK_DETECTORS)}"
            )
    else:
        present = _present_stacks(repo_path)
        if not present:
            raise DetectionError(
                "Could not detect a stack (no *.sln/*.csproj, package.json, or "
                "pyproject.toml/requirements.txt found). Set detection.force_stack in config.yaml."
            )
        if len(present) > 1:
            raise AmbiguousStackError(
                f"Multiple stacks detected ({present}) — set detection.force_stack in config.yaml "
                "to disambiguate."
            )
        stack = present[0]

    build_command, test_command, tests_detected, notes = _STACK_DETECTORS[stack](repo_path, overrides)

    return DetectionResult(
        stack=stack,
        default_branch=default_branch,
        build_command=build_command,
        test_command=test_command,
        tests_detected=tests_detected,
        notes=notes,
    )
