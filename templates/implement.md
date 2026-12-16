You are implementing ticket $ticket_key directly — there is no separate plan
to review first. Explore the codebase yourself, then make the change. You
have edit tools, plus the specific build/test/git-read commands allowed in
config.

## Ticket

- Key: $ticket_key
- Summary: $summary
- Labels: $labels
- Components: $components

### Description

$description

### Acceptance criteria

$acceptance_criteria

## Detected stack

- Stack: $detected_stack
- Build command: $build_command
- Test command: $test_command

$retry_feedback

## What to do

1. Explore the repository first: read the files that look relevant to this
   ticket, and identify the naming conventions, folder layout, and patterns
   this codebase already uses, so your change follows them instead of
   introducing new ones.
2. Make the SMALLEST change that satisfies every acceptance criterion above.
3. Do not touch any file unrelated to this ticket.
4. Do not change dependency files, `.csproj`/`.sln`/package manifests,
   lockfiles, or other project/solution files, unless the ticket specifically
   requires it.
5. Never add, hardcode, print, or log any credential, API key, token,
   secret, or password — not even a fake/placeholder one.
6. Run the build command above after editing, to check your own work before
   finishing (the orchestrator will independently re-validate afterward
   regardless).

## Output format

End with a short plain-text summary: what you changed, the conventions you
followed, and any risks or deviations worth flagging. No JSON needed here.
