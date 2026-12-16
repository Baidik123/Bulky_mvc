# Orchestrator

A local proof-of-concept that takes a ticket, creates an isolated git
branch, has Claude Code implement it headlessly, validates the result by
building/testing, commits it, and writes a report for a human to review and
merge manually.

There's no Jira or Bitbucket here yet — tickets are simulated locally as one
JSON file per ticket, and the target repo's branch lives in a local `git
worktree`. Both are implemented behind seams (`TicketSource`, `RepoHost`)
specifically so a real Jira adapter and a real Bitbucket adapter can be
dropped in later with **no changes to the orchestrator core** — see
[Filling in the Jira and Bitbucket stubs](#filling-in-the-jira-and-bitbucket-stubs).

The pipeline is fully autonomous: give it a ticket, and it explores the
codebase, implements the change, validates it, and commits to a feature
branch — no plan to approve, no checkpoint before edits happen. The only
human step is reviewing the diff/report afterward and merging it yourself.

## Directory layout

This repo (`Bulky_mvc`) is the **target** application the orchestrator
operates on — a .NET MVC app. The orchestrator's own source lives inside it
(`pyproject.toml`, `src/`, `tests/`, `templates/`), tracked by this repo's
own git history, for a practical reason specific to this proof-of-concept:
there was no separate place to track the orchestrator's code, so it's
tracked here instead.

That said, the orchestrator's **runtime state** does *not* live in here — it
lives one level up, in the parent folder (next to `Bulky_mvc/`):

```
POC_agentCode/                  <- parent folder, NOT part of this repo
├── Bulky_mvc/                  <- this repo: target app + orchestrator source
│   ├── pyproject.toml
│   ├── config.example.yaml
│   ├── src/orchestrator/
│   ├── templates/
│   ├── tests/                  <- gitignored here; not tracked, by request
│   └── BulkyWeb/                <- the actual target .NET app
├── config.yaml                 <- your real config (gitignored, never committed)
├── data/tickets/                <- one JSON file per ticket
├── runs/<KEY>/<run-id>/          <- plan-free run artifacts: baseline.json, report.md, audit.jsonl, ...
├── workspaces/                  <- `git worktree` checkouts, one per ticket run
└── audit/events.jsonl           <- global append-only audit log
```

`workspaces/` specifically **must** stay outside `Bulky_mvc/` — `git
worktree` checkouts can't safely nest inside the repo they're worktrees of.
Everything else just follows that same outside-the-repo convention for
consistency. If you're reusing this pattern on a fresh machine with its own
separate orchestrator repo, none of this split applies to you — just keep
`config.yaml`, `data/`, `runs/`, `workspaces/`, and `audit/` gitignored
wherever they end up, and point `repo.path` at whatever target repo you're
automating.

## Setup

Prerequisites: Python 3.11+, `git`, and the `claude` CLI, authenticated
(`claude auth status`). The orchestrator never reads or stores your API
key/login — it just shells out to whatever `claude` you already have set up.

From the parent folder (`POC_agentCode/`, one level above this repo):

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -e .\Bulky_mvc
.\.venv\Scripts\orchestrator init --repo-path .\Bulky_mvc --project-key DEMO
```

`init` validates the target path is a real git repo, writes `config.yaml`
from `config.example.yaml` with your project key and repo path filled in,
and then runs detection and prints what it found.

**One thing specific to this self-hosted setup**: because the orchestrator's
own source lives inside `Bulky_mvc` alongside the .NET app, stack detection
sees both a `.sln` *and* a `pyproject.toml` and — correctly — refuses to
guess which one matters. `config.yaml` already has this resolved via
`detection.force_stack: "dotnet"` and `diff_guard.protected_patterns`
entries that keep an agent run from ever touching the orchestrator's own
code while it's implementing a ticket for the .NET app. If you point this
orchestrator at a repo that *doesn't* also contain its own source, you
won't hit this at all.

## Configuration

Every key the code reads lives in `config.example.yaml`, documented inline.
The short version, by section:

| Section | What it controls |
|---|---|
| `project.key` | Ticket key prefix (`<KEY>-<n>`) |
| `paths.*` | Where runtime state lives (tickets, runs, worktrees, audit log) |
| `repo.*` | Target repo path, branch prefix/slug length, git identity for commits |
| `router.*` | Which repo + base branch a ticket's project key (and optionally component) routes to — no rule match is a hard failure, never a silent fallback |
| `statuses.*` / `trigger_label` | The exact status strings used, and the label required (alongside `ready` status) for `list_ready()` to pick up a ticket |
| `detection.*` | Overrides for stack/build/test command auto-detection |
| `build.*` / `test.*` / `validator.*` | Timeouts and how much output is captured |
| `env_scrub.patterns` | Env var *names* stripped from build/test subprocess environments (glob match; never applied to the `claude` subprocess) |
| `redaction.patterns` | Regexes for secret-looking *content*, used for transcript/audit redaction and DiffGuard's secret scan |
| `agent.*` | `claude` invocation: executable, turns, timeout, allowed tools, retries on validation failure |
| `diff_guard.*` | Max changed files, protected path patterns |
| `watch.poll_interval_seconds` | Polling interval for `watch` |

Config always overrides auto-detection. If a value isn't in
`config.example.yaml`, it isn't configurable yet — add it there rather than
hard-coding it in code.

## Walkthrough

```powershell
$orch = ".\.venv\Scripts\orchestrator.exe"

# Create and ready a ticket (simulates moving a Jira issue to "Ready for Dev")
& $orch ticket new --summary "Add a health-check endpoint" `
    --description "Expose GET /healthz returning 200 OK" `
    --acceptance-criteria "Returns 200 with body OK" `
    --label ai-ready
& $orch ticket ready DEMO-1

# Process it (or use `watch` to poll continuously instead)
& $orch run --once
```

What happens, in order, with no pause in between:

1. **Route** the ticket to a repo + base branch via `router.rules`.
2. **Detect** the stack and build/test commands (or use your `detection.*` overrides).
3. **Create a worktree** on a new branch (`<branch_prefix>/<KEY>-<slug>`) — your actual checkout of the target repo is never touched.
4. **Baseline-validate**: build (and test, if any exist) *before* any change, so a broken base branch is caught immediately rather than blamed on the agent.
5. **Implement**: `claude -p` explores the codebase and makes the change directly from the ticket's summary/description/acceptance criteria — no separate plan step.
6. **Validate again**, and if it fails, feed the failure output back to the agent and retry (up to `agent.max_retries`).
7. **DiffGuard**: reject the run if it touched a protected path, changed too many files, the diff contains secret-looking content, or (defensively) a path somehow resolves outside the worktree.
8. **Commit** on the feature branch (never the base branch), using `repo.git_identity` or falling back to `git config` in the target repo.
9. **Report**: write `runs/<KEY>/<run-id>/report.md` (ticket, routing, detected stack, diff stat, before/after build+test results, DiffGuard results, agent's own deviation notes, durations/turns, audit log location, and the exact `git` commands to review and merge) and add a ticket comment pointing at it.

Review and merge, yourself, using the commands printed at the bottom of the
report — the orchestrator never pushes, merges, or touches the base branch.

Once you're happy, remove the worktree (the branch is kept):

```powershell
& $orch cleanup DEMO-1
```

For continuous operation instead of one-shot batches:

```powershell
& $orch watch   # polls every `watch.poll_interval_seconds`; Ctrl+C stops after the current step, never mid-run
```

## Testing

```powershell
cd Bulky_mvc
..\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

All tests run against disposable `tempfile.TemporaryDirectory()` git repos
and a fake `claude` stand-in (`tests/fixtures/fake_claude.py`) — the real
`claude` binary is never invoked by the test suite.

## Filling in the Jira and Bitbucket stubs

`src/orchestrator/ticket_sources/jira.py` and
`src/orchestrator/repo_hosts/bitbucket.py` exist today as stubs: every
method raises `NotImplementedError`, with a docstring naming the exact REST
call it will make (e.g. `GET /rest/api/3/search` with a JQL filter for
`list_ready()`, `POST /2.0/repositories/{workspace}/{repo}/pullrequests` for
`open_review()`). Implementing them for real means:

1. Fill in the HTTP calls described in each docstring, authenticating from
   an environment variable (never a config file or anything committed —
   see the hard rule on secrets below).
2. Swap the construction site: `cli.py`'s `_ticket_source()` and
   `lifecycle.py`'s `LocalRepoHost(...)` calls are the only places that know
   which concrete adapter to build. Make that choice config-driven (e.g. a
   `ticket_source.kind: "local" | "jira"` key) rather than hard-coded.
3. Nothing else changes. `TicketRunner`, `Router`, `Validator`, `DiffGuard`,
   and `AgentRunner` only ever talk to the `TicketSource`/`RepoHost`
   abstract interfaces — that's the entire point of the seam.

The orchestrator itself never reads, stores, prints, or logs an API key or
token — `claude` uses its own existing login, and a future Jira/Bitbucket
adapter must source its credentials the same way: from the environment,
never from a file in this project.
