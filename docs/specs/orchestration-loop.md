# Spec: orchestration loop (Matt Pocock's skills + Agent Orchestration Framework)

Status: draft, 2026-11-22. Branch `feat/handoff-v2`. Framework: `docs/agent-orchestration-framework.md`.

## Problem Statement

Left Undone already dispatches tasks to fresh workers and reviews them, but each prompt invents its own
structure. Briefs vary, workers report done without evidence in a fixed shape, the Main's Done/Not done
verdict has no method, and handoffs restate context instead of pointing at artifacts. Matt Pocock's
skills (`mattpocock/skills`) already define a proven loop: grilling, spec, tickets, implement with tdd,
two-axis code review, PR evidence with merge danger, retro. The framework adds what his skills lack:
back brief, blocker, change order and orchestrator handoff.

## Solution

Left Undone drives Matt's loop. The Main conversation is the orchestrator. Left Undone tasks are the
tickets. Prompts call Matt's skills by name instead of copying them, and add only the framework parts
his skills don't cover. The engine stays untouched (identity, verify, collector, curation, schema,
Herdr transport, no automatic resend).

## User Stories

1. As the CEO, I want the Main to grill me before a large change, so that workers build what I meant.
2. As the CEO, I want questions in a numbered form with a recommended answer, so that "yes" is enough.
3. As the CEO, I want each ticket sized to one fresh context, so that workers stay in the smart zone.
4. As the orchestrator, I want the dispatch request to tell me the ticket format (what to build, blocked by, acceptance criteria, do-not-touch), so that every brief stands alone.
5. As the orchestrator, I want to see which tickets are blocked by others, so that I dispatch only the frontier.
6. As a worker, I want to restate the ticket (back brief) before changing anything, so that misunderstandings surface early.
7. As a worker, I want to use `tdd` at seams agreed in the brief, so that tests check behaviour, not internals.
8. As a worker, I want a fixed blocker shape (situation, background, assessment, recommendation), so that the orchestrator can answer fast.
9. As the orchestrator, I want done reports with before/after evidence and merge danger (door, blast radius), so that I know how hard to review.
10. As the orchestrator, I want to review in two separate axes (standards, spec), so that one doesn't mask the other.
11. As the CEO, I want the Main's verdict to quote evidence per acceptance criterion, so that Done means done.
12. As the CEO, I want handoffs that point to the spec, tickets and commits and name the skills to use next, so that the successor doesn't depend on a long summary.
13. As the maintainer, I want a glossary and ADRs in the repo, so that agents use one name per concept.
14. As the maintainer, I want a retro after the run that lists what needs an engine change, so that phase 2 is grounded in evidence.

## Implementation Decisions

- Matt's skills are installed as the official plugin and referenced by name in prompts (`grilling`, `to-spec`, `to-tickets`, `tdd`, `code-review`, `pr`, `handoff`, `retro`). If a skill is missing, the prompt still works: each reference carries a one-line fallback instruction.
- The tracker is Left Undone itself (SQLite + `.left-undone/tasks.md`). Specs are markdown in `docs/specs/`. Blocking edges live in the spec and in the task text, not in the schema (engine untouched).
- Modules touched: the dispatch request prompt, the worker prompt and the verdict request (dispatch module); the handoff and restore prompts (renewal module); README; docs.
- Framework sections replaced by Matt's skills are marked as such in the framework doc; sections kept: back brief, change order, blocker, orchestrator handoff, verify-before-send.
- `GLOSSARY.md` and `docs/adr/` are created lazily, following `domain-modeling`.

## Testing Decisions

- Tests check the prompt text through the public functions that build it (dispatch request, worker prompt, verdict request, handoff prompt), using the existing temporary-state fixtures. They assert the required sections and skill names, not whole strings.
- Prior art: `tests/test_dispatch.py`, `tests/test_renewal.py`.
- Full suite: `python3 -m unittest discover -s tests -q`.

## Out of Scope (phase 2, needs an engine change)

- One worktree per ticket and an integration branch (dispatch always uses the Main's cwd).
- Stored blocking edges between tasks and automatic frontier dispatch.
- Freezing new dispatches during an orchestrator handoff.
- Scheduled runs (software factory) and a daily architecture review.

## Further Notes

- Tickets share one worktree, so tickets that edit the same file run in sequence.
- Workers start in the Main's cwd: the orchestrator conversation must run inside this worktree.

## Tickets

Tracker: Left Undone (`.left-undone/tasks.md`, imported in the orchestrator's panel). Skills come from the
project-scoped plugin `mattpocock-skills` (invoke as `mattpocock-skills:<name>` if the bare name is not found).
Do not run `setup-matt-pocock-skills`: the tracker is this list and specs live in `docs/specs/`.
Every worker works in this worktree, commits to `feat/handoff-v2`, never pushes, and never touches the
engine (see Out of Scope). Run the full suite before reporting done.

### T1: Glossary, first ADR and framework revision

**Blocked by:** None (can start immediately).

- [ ] `GLOSSARY.md` defines Main, orchestrator, worker, ticket, dispatch, binding, panel, handoff (H), verdict, following `domain-modeling` (no implementation details).
- [ ] `docs/adr/0001-adopt-matt-pocock-skills.md` records the decision and its trade-off.
- [ ] `docs/agent-orchestration-framework.md` marks which sections are replaced by which skill and which stay (back brief, change order, blocker, orchestrator handoff, verify-before-send).

### T2: Dispatch request to the Main

**Blocked by:** T1.

- [ ] The request tells the Main to run `grilling` first when the selected tasks are vague, asking in numbered rounds with a recommended answer.
- [ ] The brief format is the ticket: what to build, blocked by, acceptance criteria, do-not-touch, seams for `tdd`; sized to one fresh context.
- [ ] Each skill reference has a one-line fallback for when the skill is not installed.
- [ ] Tests in `tests/test_dispatch.py` assert the sections and skill names.

### T3: Worker prompt

**Blocked by:** T2 (same file).

- [ ] Back brief before any change: the worker restates the ticket in its own words and lists the files it will touch.
- [ ] Uses `tdd` at the seams named in the brief.
- [ ] `--outcome done` text: summary, before/after evidence, merge danger (door, blast radius), following the `pr` sections.
- [ ] `--outcome blocked` text: situation, background, assessment, recommendation.
- [ ] Tests assert these sections.

### T4: Main's verdict

**Blocked by:** T3 (same file).

- [ ] The verdict request asks for a two-axis review (`code-review`: standards, spec) of the worker's commits, with evidence quoted per acceptance criterion, then Done or Not done.
- [ ] Tests assert the request text.

### T5: Handoff prompts (H)

**Blocked by:** T1.

- [ ] The handoff request follows the `handoff` skill: point to the spec, tickets, commits and diffs instead of restating them, name the skills the successor should use, redact secrets.
- [ ] The restore request tells the successor to read those pointers first.
- [ ] Tests in `tests/test_renewal.py` assert the text; the journal and states stay unchanged.

### T6: README, TODO and retro

**Blocked by:** T2, T3, T4, T5.

- [ ] README gets a short section pointing to the framework, the spec and the skills.
- [ ] `retro` on this run produces the list of phase-2 engine changes, written to `TODO.md` under Next.
