---
status: ativo
area: omarchy
prioridade: media
resumo: Herdr panel for tracking tasks and promises by conversation
atualizado: 2026-11-23
---

# TODO — Left Undone for Herdr

## In progress

- [ ] Branch `feat/handoff-v2` (worktree `../left-undone-herdr-handoff-v2`): **LU01 documental concluído e aprovado pelo Main**. Grill da lista inteira concluído e entendimento confirmado; [spec v2](docs/specs/2026-11-23-left-undone-remaining-v2.md), [plano técnico e grafo](docs/plans/2026-11-23-left-undone-remaining-v2.md) e tickets individuais preparados para revisão. T1 (5c9c83e, 1e4a07a) recebeu [novo veredito documental do Main em 24/11](docs/reviews/2026-11-24-t1-documentary-verdict.md), registrado no painel sem fabricar callback histórico; T2–T6 conservam histórico e vínculos, sem fechamento por substituição. Priorizar entrega/veredito e continuidade dos handoffs; incorporar as oito skills sem plugin externo. P planeja, Dispatch orquestra; botões Arquitetura/Aprender/Retrospectiva, escolha Codex/Claude nos handoffs, avisos ao Main e atualização pelo curador. Aprendizagem no NAS configurado. Liberação completa depende do aceite nos dois provedores. Implementação permanece pendente. [Plano original histórico](docs/plans/2026-11-23-lu-native-plan.md) · [Handoff](docs/handoffs/2026-11-23-left-undone-bundled-methods.md).
- [ ] Review the partial protection for Codex after `/new` and `/resume` (commit `95f5e79` on branch `fix/codex-active-thread` in worktree `../left-undone-herdr-codex-title`).
- [ ] Make the promise auditor show user-owned tasks in sessions without a project. This is Dev's first Hermes assignment, following `~/Projects/dev-hermes-setup/docs/orquestracao.md`.

## Next

- [ ] On macOS, identify the Herdr fields that distinguish two disposable conversations and verify their values before and after `/resume`.
- [ ] On macOS, test Open Here and Send in both disposable conversations, including after `/resume`, and record the actual recipients.
- [ ] Adapt the panel, file locking and helper-process shutdown for native Windows.
- [ ] Check whether the previously stuck session was relaunched with the requested permission mode.
- [ ] Verify that each dispatch opens in its own tab and that one monitor below the panel gathers only that conversation's dispatches.
- [ ] Verify the dispatch monitor's per-agent tab, pane, availability, delivery and token usage, plus the footer total and progress bar. The exported reference is 500,000 tokens; the user deferred the cap decision.
- [ ] Idea for later: let the Ideas button tell the curator to keep the selected item as an idea. Agent promises stay in the pending list.
- [ ] Reprocess the two NAS replies from `nas-tropico` with the new curator and archive the old generic task.
- [ ] Require evidence of completion. The curator closed “check SATA errors” when the error count went up.
- [ ] Track the visible Codex conversation and correct a stale UUID after `/new` or `/resume` before the first reply. Repeat the live switch and resume checks that exposed this failure.
- [ ] Exclude Claude's automatic compaction summaries (`isCompactSummary`) from user requests during curation. Check `isMeta` and Codex system messages as well.
- [ ] Codex approval prompts (activity log, MCP calls) stall the handoff until someone approves; the 300 s waits can expire. Decide how to surface this in the panel.
- [ ] ai-memory: `memory_handoff_begin` with no workspace/project from Codex (a static client) silently fell back to the server's last active project (`tropico-agentes`, cwd null). The agent fixed it itself. Fix belongs in ai-memory: refuse project-scoped writes without scope for static clients. Ask the user before messaging that project.
- [ ] Panel shows "2 saved tasks in this repo, none imported" right after `import --id` of those same tasks (seen 2026-11-22). Refresh the notice after a CLI import.
- [ ] Plain `codex` panes registered by marker recovery or Herdr restore keep their old UUID after `/new` or `/resume` (the daemon announces it elsewhere). Decide whether to block sends on daemon-client panes or only warn.
- [ ] Pane `wH:pG` (kingston240) started the Codex daemon and is now refused. Restart the daemon outside Herdr (`codex app-server daemon restart`, may interrupt running Codex work) when convenient. Ask the user first.
- [ ] Running `panel` collectors started before 2026-11-19 17:30 use the old code. Reopen them to get the daemon-pane check.
- [ ] Apply the plug-and-play prompt idea (short prompt, skill named only if installed) to the other buttons that prompt the agent.
- [ ] Watch real use of the new picker and `open --current` from Codex (app-server tools may not descend from the TUI process; fallback is `CODEX_THREAD_ID`).

## Blocked

- [ ] Close the gap between verification and sending. This requires a Herdr API that can condition delivery on the UUID.
- [ ] Automatic identification of plain `codex` (daemon). Herdr's Codex hook runs inside the daemon with the pane that started it, and nothing outside Codex links a client process to its thread (the `thread-id` terminal title is truncated). Needs a Herdr hook or Codex change. Until then, use `codex --no-daemon` or marker recovery.

## Done

- [x] 2026-11-23 T1: GLOSSARY.md, ADR 0001 and skills map in the framework doc.
- [x] 2026-11-22 Orchestration loop spec (Matt Pocock skills + Agent Orchestration Framework), framework doc and diagrams saved on `feat/handoff-v2`; engine stays untouched in this phase.
- [x] 2026-11-22 Live dispatch of 2 tasks in a disposable Claude Haiku conversation (`~/Projects/lu-handoff-sandbox`): Separate opened 2 tabs and Together 1 tab; workers reported done and all 4 tasks closed. Test tabs closed.
- [x] 2026-11-19 Plain `codex` (daemon): `list` no longer offers the pane that started the Codex daemon (Herdr showed other panes' conversations there, a wrong-recipient risk), sends to it are refused, and daemon-client panes explain `codex --no-daemon` or marker recovery. Recovery explains the sandbox case. Verified live in a disposable tab: recovery, panel and send worked.
- [x] 2026-11-19 CLAUDE.md now documents dispatch, the agents monitor, handoff (H), per-turn completion review, the UI layout split and `pt.json` translation.
- [x] 2026-11-19 Dispatch workers on the default Claude account now start without `CLAUDE_CONFIG_DIR`, like handoff successors (shared `runtime.account_variable`).
- [x] 2026-11-19 Ran H live with Claude and Codex in disposable sandboxes (`~/Projects/lu-handoff-sandbox*`): every stage passed, and Claude /init detection waits for the reply end. Fixed default Claude account launch without `CLAUDE_CONFIG_DIR`, the successor transcript race, and the wrapped `/status` UUID in narrow panes.
- [x] 2026-11-19 Dispatch request prompt now gives ready-to-run commands, valid model/effort values per CLI (weakest for execution, strongest for planning), a brief checklist and a Herdr/Left Undone command reference.
- [x] 2026-11-19 Handoff (H) is universal for Codex and Claude: one short plug-and-play prompt that names an installed handoff skill only when found. Unit-tested; live run pending.
- [x] 2026-11-19 Agents monitor shows context used (e.g. 273k / 1M · 27%) with abbreviated totals; [B] sets the Claude context window (automatic by default). Agents button moved to the top row.
