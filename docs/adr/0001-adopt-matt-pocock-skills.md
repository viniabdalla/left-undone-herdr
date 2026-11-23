---
status: accepted
---

# Adopt Matt Pocock's skills as the orchestration loop

Left Undone's dispatch and handoff prompts each invented their own structure, so briefs, done reports and verdicts varied. We decided that prompts call Matt Pocock's skills (`mattpocock-skills` plugin) by name for grilling, spec, tickets, tdd, two-axis code review, PR evidence, handoff and retro, and keep from our own framework only what those skills lack: back brief, change order, blocker, orchestrator handoff and verify-before-send. The engine stays untouched.

## Considered Options

- Keep only our framework's own formats: full control, but we maintain every format ourselves and they are untested in practice.
- Copy the skills' text into our prompts: works without the plugin, but long prompts that drift from upstream.
- Reference the skills by name, each with a one-line fallback (chosen).

## Consequences

- Trade-off: shorter prompts and a proven loop, in exchange for depending on an external plugin whose names and wording can change; every reference carries a one-line fallback so a prompt still works when a skill is missing.
- The plugin is a Claude Code plugin; Codex conversations do not have it and run on the fallback lines.
- The tracker is Left Undone itself and specs live in `docs/specs/`; we do not run `setup-matt-pocock-skills`, so skills that expect a configured tracker are pointed at those instead.
- `to-spec`, `to-tickets`, `handoff` and `retro` have `disable-model-invocation: true`, so an agent cannot invoke them. Prompts therefore tell the agent to invoke the skill if it can, otherwise to read its `SKILL.md` from the installed plugin (`~/.claude/plugins/cache/*/mattpocock-skills/*/skills/*/<name>/SKILL.md`) and follow it as written, otherwise to use the one-line fallback. We read the skill text at run time instead of copying it into our prompts.
- Framework sections replaced by a skill stay in the framework doc as the fallback text, marked with the skill that replaces them.
- Ticket blocking edges live in the spec and task text, not in storage (no engine change).
