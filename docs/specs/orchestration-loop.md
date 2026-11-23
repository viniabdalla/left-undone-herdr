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
