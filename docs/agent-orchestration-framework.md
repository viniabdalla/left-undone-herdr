# Agent Orchestration Framework — protocol, message formats and handoff models

> Framework for running coding agents as a team managed by a human CEO.
> Two orchestration modes (single dispatch, team), the message formats between roles, and the handoff models for workers and orchestrators.
> Every structure comes from a real-world practice (origin in parentheses). Anything without a direct source is marked **(adaptation)**.
> Section 10 has the prompt to install it in a separate worktree of Left Undone for testing; it is superseded by docs/specs/orchestration-loop.md and kept as history.
> Skills map and the decision to adopt Matt Pocock's skills: see section 0 and ADR 0001. Spec: docs/specs/orchestration-loop.md.

<!-- Saved verbatim-in-substance from the copy Vini pasted into the Claude session on 2026-11-22 (original: Windows Downloads/agent-orchestration-framework (1).md). -->

---

## 0. Skills map

Decision: [ADR 0001](adr/0001-adopt-matt-pocock-skills.md). Spec: [orchestration-loop](specs/orchestration-loop.md). Terms: [GLOSSARY.md](../GLOSSARY.md).
Matt Pocock's skills (`mattpocock-skills` plugin) replace or complete parts of this framework. Each section below carries a status line.

| Framework section | Status | Skill / what stays |
|---|---|---|
| Header / intro | Kept | Note pointing to ADR 0001 and the spec |
| 1. Principles | Kept | Verify-before-send kept; "size tickets to one context" applied through `mattpocock-skills:to-tickets` |
| 2. Roles | Kept | Link to `GLOSSARY.md`; Reviewer uses `mattpocock-skills:code-review` |
| 3. Mode A — Single dispatch | Partly | Flow kept; `mattpocock-skills:grilling`, `mattpocock-skills:to-tickets`, `mattpocock-skills:tdd`, `mattpocock-skills:code-review` |
| 4. Mode B — Team | Partly | `mattpocock-skills:to-spec`, `mattpocock-skills:to-tickets`, `mattpocock-skills:grilling`, `mattpocock-skills:code-review`, `mattpocock-skills:retro`; kept: worktree isolation, stalled workers |
| 5.1 TICKET SPEC | Partly | `mattpocock-skills:to-tickets` content; kept: Intent, Do-NOT-touch, Admin & logistics, Command & signal |
| 5.2 BACK BRIEF | Kept | — |
| 5.3 CHANGE ORDER | Kept | — |
| 5.4 BLOCKER (SBAR) | Kept | — |
| 5.5 DONE REPORT | Partly | `mattpocock-skills:pr` gives Summary, before/after Evidence, Merge Danger; kept: evidence per acceptance check |
| 5.6 DECISION | Partly | `mattpocock-skills:grilling` gives numbered questions with a recommended answer; kept: the DECISION message and the one-letter test |
| 5.7 REVIEW | Partly | `mattpocock-skills:code-review`; kept: Done / Not done verdict with cited evidence |
| 6. Handoff note (I-PASS) | Partly | `mattpocock-skills:handoff`; kept: Severity, Synthesis by receiver |
| 7. Handoff model — worker | Partly | Step 3 uses `mattpocock-skills:handoff`; rest kept |
| 8. Handoff model — orchestrator | Kept | Step 2 written with `mattpocock-skills:handoff`; freeze / unfreeze are phase 2 |
| 9. Checklists | Partly | `mattpocock-skills:to-tickets`, `mattpocock-skills:grilling`, `mattpocock-skills:code-review`, `mattpocock-skills:handoff` |
| 10. Install prompt | Superseded | By the spec; kept as history |
| 11. Sources | Kept | — |

## 1. Principles

> **Kept** — verify-before-send stays (ADR 0001); "size tickets to one context" is applied through `mattpocock-skills:to-tickets`.

- **State lives in artifacts, not in heads.** If it's not in git, in the ticket record, or in a written report, treat it as missing. (FAA position relief: major problems occur with heavy reliance on memory)
- **The best handoff is no handoff.** Size tickets to fit one context. Handoffs are the fallback.
- **The coordinator doesn't execute.** The orchestrator plans, briefs, assigns and reviews; workers implement. (Google SRE / PagerDuty incident commander)
- **Completion needs evidence.** A status or a claim doesn't prove done.
- **Verify before every send; never resend automatically.** An uncertain delivery stays visible for a human. (Left Undone engine rule, unchanged.)
  - **Kept** — not covered by Matt's skills (ADR 0001).
- **The human gets decisions, not questions.** Plain language, options, a recommendation. (Completed Staff Work)

---

## 2. Roles

> **Partly**: the Reviewer role uses `mattpocock-skills:code-review`; kept here: all roles. Terms are defined in `GLOSSARY.md`.

| Role | Who | Does | Doesn't |
|---|---|---|---|
| CEO | Human | Decides product, money, access, priorities, irreversible actions | Review code, manage tickets |
| Orchestrator | The Main conversation | Plans, writes ticket specs, chooses model/effort, dispatches, answers workers, reviews, escalates | Implement tickets |
| Worker | Dispatched session | Executes one ticket, reports | Talk to the CEO directly, change scope |
| Reviewer | Orchestrator, or a fresh session (team mode) | Checks result vs acceptance checks, with evidence | Fix the work |

Escalation ladder (ICS chain of command):

```
Worker ──▶ Orchestrator ──▶ CEO
```

The orchestrator resolves alone: technical choices, ambiguity it can settle from code/docs, re-planning, splitting.
It escalates to the CEO only: product behavior, money, access/credentials, irreversible or external actions (prod deploy, deleting data, contacting clients), conflicting priorities, scope change.

---

## 3. Orchestration mode A — Single dispatch

> **Partly**: flow kept; questions to the CEO use `mattpocock-skills:grilling`, the ticket format comes from `mattpocock-skills:to-tickets`, execution follows `mattpocock-skills:tdd`, review uses `mattpocock-skills:code-review`.

One ticket, one worker. Also covers Together (several tasks, one worker).

```
CEO selects task(s)
  → Orchestrator: reviews context, resolves what it can, asks the CEO only via DECISION (5.6)
  → Orchestrator: writes TICKET SPEC (5.1), chooses model/effort, dispatches
  → Worker: BACK BRIEF (5.2) before any change
  → Worker: executes; if stuck → BLOCKER (5.4); changes from the orchestrator arrive as CHANGE ORDER (5.3)
  → Worker: DONE REPORT (5.5)
  → Orchestrator: REVIEW (5.7) with evidence → Done / Not done
  → Ticket closed only on Done with evidence
```

- Same structure as team mode, shorter: the five spec headings must be covered whether the order is big or small. (Five-paragraph order: covered whether issued by a battalion commander or a fire-team leader)
- Together: one Mission; each task becomes a numbered objective with its own acceptance check. Only objectives with evidence close.
- Reviewer = the orchestrator.
- Decisions to the CEO can go one at a time.

---

## 4. Orchestration mode B — Team

> **Partly**: `mattpocock-skills:to-spec` writes the spec, `mattpocock-skills:to-tickets` splits it into tickets with dependencies, `mattpocock-skills:grilling` batches decisions, `mattpocock-skills:code-review` serves the fresh reviewer, and the final integration step adds `mattpocock-skills:retro`; kept here: worktree isolation and stalled-worker handling (phase 2, engine).

Several tickets, several workers, possibly in parallel.

```
CEO selects tasks
  → Orchestrator: splits into tickets (one reviewable result each), maps dependencies
  → Orchestrator: batches open questions into one DECISION list for the CEO
  → For each independent ticket: TICKET SPEC → dispatch (parallel)
  → Dependent tickets wait for the accepted result of their dependency
  → Each worker: BACK BRIEF → work → BLOCKER / DONE REPORT
  → Each result: REVIEW (fresh reviewer recommended) → Done / Not done
  → Orchestrator: integrates, reports progress to the CEO in plain language
```

- **Isolation:** one worktree + branch per ticket is the target (feature-branch practice; Claude Code `.claude/worktrees/`). Until the engine supports it: parallel tickets in the same worktree are allowed only when their allowed files don't overlap **(adaptation)**.
- **Fresh reviewer:** a session that didn't write the spec or the code checks the result (independent code review).
- **Batch decisions:** non-urgent CEO decisions go out together; only blocked tickets wait; others continue.
- **Stalled:** a running ticket with no activity for N minutes is marked stalled, with no automatic action **(adaptation of a watchdog timer; Herdr Watchdog uses 20 min)**.

---

## 5. Message formats

### 5.1 TICKET SPEC — orchestrator → worker (five-paragraph order, SMEAC + Commander's Intent)

> **Partly**: `mattpocock-skills:to-tickets` supplies what to build, blocked by and acceptance criteria, and `mattpocock-skills:tdd` the test seams; kept here: Intent, Do-NOT-touch, Admin & logistics, Command & signal.

```markdown
# TICKET <id>: <title>
## 1. Situation
What exists now, what was already tried, relevant files.
## 2. Mission
Who / what / where / when / why — one sentence.
## 3. Execution
Intent: why it matters and what "good" looks like at the end (use judgment if reality differs).
Approach / steps. In scope: … Out of scope: … Do NOT touch: …
Acceptance checks (testable) + how to verify each.
## 4. Admin & logistics
Worktree/cwd, commands to run and test, model/effort, limits (commits/pushes only if asked, etc.).
## 5. Command & signal
Report with <callback> --outcome done|blocked. Questions go in a BLOCKER (5.4).
Report language: <CEO's language, plain words>.
```

### 5.2 BACK BRIEF — worker → orchestrator, before any change (military back brief)

> **Kept** — not covered by Matt's skills (ADR 0001).

```markdown
BACK BRIEF — ticket <id>
Mission: <one line, own words>
Approach: <one or two lines>
Acceptance checks: <list>
Unclear: <none | items → send BLOCKER instead of guessing>
```

### 5.3 CHANGE ORDER — orchestrator → worker, after dispatch (FRAGORD)

> **Kept** — not covered by Matt's skills (ADR 0001).

```markdown
CHANGE ORDER — ticket <id>
Changes: <what is different now>
Unchanged: everything else in the ticket spec
Effective: now
```

The original spec is never edited in place; changes are additive.

### 5.4 BLOCKER — worker → orchestrator (SBAR)

> **Kept** — not covered by Matt's skills (ADR 0001).

```markdown
BLOCKER — ticket <id>
S: <what is happening now>
B: <what was done before hitting it>
A: <my assessment of the cause>
R: <what I recommend / need; options A/B if any>
```

### 5.5 DONE REPORT — worker → orchestrator

> **Partly**: `mattpocock-skills:pr` gives Summary, before/after Evidence and Merge Danger; kept here: evidence per acceptance check. This text stays as the fallback when the skill is not available.

```markdown
DONE — ticket <id>
Result: <one line>
Evidence per acceptance check:
  - <check> → <command run + observed result | file:line | commit sha>
Not done / limitations: <none | list>
Files changed: <list>
```

### 5.6 DECISION — orchestrator → CEO (Completed Staff Work)

> **Partly**: `mattpocock-skills:grilling` gives numbered questions with a recommended answer; kept here: the DECISION message and the one-letter test. This text stays as the fallback when the skill is not available.

```markdown
DECISION <n> — <short title>   (blocks: ticket <id> | nothing)
Context: 2–3 lines, plain words.
Options:
  A) … → consequence
  B) … → consequence
Recommendation: A, because …
Answer: A, B, or a short instruction.
```

Test before sending: "If I were the CEO, could I just answer one letter?" If not, keep working on it.

### 5.7 REVIEW — reviewer → record

> **Partly**: `mattpocock-skills:code-review` (standards and spec axes); kept here: the Done / Not done verdict with evidence cited per criterion.

```markdown
REVIEW — ticket <id>: DONE | NOT DONE
Checked: <each acceptance check → evidence observed by the reviewer>
Reason (if NOT DONE): <what is missing>
```

---

## 6. Handoff note format (I-PASS)

> **Partly**: `mattpocock-skills:handoff` generates the note; kept here: Severity and Synthesis by receiver.

Used by any role that hands off. The software mapping of each letter is an **(adaptation)**; the five parts and the severity words are kept.

```markdown
# HANDOFF — <role> · <conversation / ticket>
I — Severity: stable | watcher | unstable — <one line why>
P — Summary: goal, what was done, current state (branch, last commit, tests).
    Orchestrator only: active tickets with owner and state; pending CEO decisions.
A — Action list: next steps, each with owner (successor / worker X / CEO) and order.
S — Situation & contingency: "If X, then Y." Risks, decisions made + why, dead ends.
S — Synthesis by receiver: (filled by the successor) own-words summary + questions.
```

---

## 7. Handoff model — worker

> **Partly**: step 3 (the note) uses `mattpocock-skills:handoff`; the other steps are kept.

1. **Trigger:** context near the limit, or the worker can't continue. Thresholds are an **(adaptation)**: warn ~60%, hand off ~70%.
2. **Stop cleanly:** finish the current micro-step; no half-edited files; run the tests; commit if the spec allows it, otherwise list the uncommitted files.
3. **Write the HANDOFF note (6)** and send it with the report.
4. **Successor preview:** a new worker in the same worktree reads the ticket spec + handoff note + `git status` / `git diff`. (FAA step 1: self-brief from the status information)
5. **Synthesis:** the successor sends the orchestrator its own-words summary and questions (the "S" of I-PASS). The orchestrator answers, because the old worker is usually gone **(adaptation: in the FAA SOP the outgoing specialist answers)**.
6. **Assumption:** the successor states "I have taken ticket <id>". The ticket's owner changes only then. (FAA step 3; Google SRE explicit handoff)
7. The old worker's session is closed.

---

## 8. Handoff model — orchestrator

> **Kept** — not covered by Matt's skills (ADR 0001). Step 2 (checkpoint) is written with `mattpocock-skills:handoff`; freeze / unfreeze (steps 1 and 9) are phase 2 (engine).

Trigger: the CEO requests it (Left Undone `H`), or context near the limit.

| # | Step | Origin |
|---|---|---|
| 1 | Freeze new dispatches. Running workers continue; their reports keep landing in the record | Kubernetes cordon |
| 2 | Checkpoint: the outgoing orchestrator writes the HANDOFF note (6), covering situation, objectives/priorities, active tickets + owners, pending decisions, communications (where reports arrive), concerns | ICS transfer-of-command briefing |
| 3 | Successor preview: the new session reads the note + exported tasks + ticket records + reports, then says "preview done" | FAA step 1 |
| 4 | Briefing / Q&A: the successor asks; the outgoing orchestrator answers completely | FAA step 2 |
| 5 | Synthesis: the successor states mission, priorities, active tickets, pending decisions, next actions; the outgoing one confirms or corrects | I-PASS synthesis by receiver |
| 6 | Explicit transfer: the outgoing one says "You are now the orchestrator"; the successor says "I have assumed the orchestrator role". Only now does the panel rebind | Google SRE; FAA step 3 |
| 7 | Announce: the ticket records point to the new orchestrator; the CEO is told which session now owns waiting workers | ICS: the transfer time is communicated to all |
| 8 | Relieved review: the old session gets one last message ("you are relieved; check nothing was left out"), replies, then is closed | FAA step 4 |
| 9 | Unfreeze dispatches | Kubernetes uncordon |

**Crash path** (old session already gone; steps 4, 5-confirm and 8 are impossible): the successor rebuilds from the last checkpoint (handoff note + exported tasks) and replays the records written since (ticket states, reports, closures), lists inconsistencies, and sends the CEO a DECISION only for what it can't resolve. (Write-ahead log: last checkpoint + replay)

**Precautions (FAA):** don't rush or be pressured to rush. Responsibility for the briefing is shared: the outgoing must be complete, and the incoming must be satisfied before assuming.

---

## 9. Checklists

> **Partly**: before dispatch use `mattpocock-skills:to-tickets` / `mattpocock-skills:grilling`, before closing `mattpocock-skills:code-review`, before handoff `mattpocock-skills:handoff` plus the kept synthesis.

**Before dispatch (orchestrator)**
- [ ] All 5 spec headings filled; Intent present; acceptance checks testable
- [ ] Do-NOT-touch listed; model/effort chosen
- [ ] Team mode: allowed files don't overlap between parallel tickets in the same worktree
- [ ] Questions only the CEO can answer → sent as DECISION, not inside the spec

**Before closing a ticket (reviewer)**
- [ ] Every acceptance check has evidence the reviewer observed
- [ ] Limitations listed; nothing closed on a claim alone

**Before handing off (anyone)**
- [ ] Tests run, state recorded, files listed or committed
- [ ] HANDOFF note complete (I-P-A-S)
- [ ] Successor did synthesis and explicitly assumed

---

## 10. Install prompt — Left Undone, separate worktree, for testing

> Superseded by docs/specs/orchestration-loop.md; kept as history.

Paste in the agent, at the root of the `left-undone-herdr` checkout, with this file at hand.

```text
Goal: install the Agent Orchestration Framework (agent-orchestration-framework.md) into
Left Undone, in a separate worktree, for testing. The engine stays the same.

0. Setup
   git worktree add ../left-undone-herdr-framework -b feat/orchestration-framework
   Work ONLY in that worktree. Copy agent-orchestration-framework.md to docs/ there.
   Read README.md, CLAUDE.md, AGENTS.md, TODO.md and the framework doc first.

Hard limits (engine untouched):
   - No changes to runtime.py identity/verify logic, core.py collector, curation.py,
     projects.py, the SQLite schema, or Herdr transport.
   - Keep every verify() call, every callback, every existing state, and the
     no-automatic-resend rule. Never infer a recipient from focus/cwd/env.
   - If a step seems to need an engine change, stop and report it instead of doing it.

Phase 1 — Dispatch prompts (left_undone/dispatch.py), framework sections 3, 4, 5
   a. dispatch_prompt (to the Main/orchestrator):
      - Orchestrator coordinates and does not implement tickets (2, principle 3).
      - Single dispatch vs team: same spec format; Together = one Mission with
        numbered objectives, each with its own acceptance check (3).
      - Team: one ticket per reviewable result; dependencies; allowed files must not
        overlap for parallel tickets in the same worktree (4).
      - Questions to the user in DECISION format (5.6); batch when several.
      - The standalone brief = TICKET SPEC (5.1).
   b. Worker prompt (the fresh sub-agent text):
      - BACK BRIEF before any change (5.2).
      - --outcome blocked text in BLOCKER/SBAR format (5.4).
      - --outcome done text in DONE REPORT format with evidence per check (5.5).
      - CHANGE ORDER handling (5.3).
      - Handoff when context is near the limit: worker handoff model (7) with the
        HANDOFF note (6) in the report.
   c. Review guidance for the Main's Done/Not done verdict in REVIEW format (5.7).
   Tests: update/add tests in tests/test_dispatch.py for the new prompt text.
   Run python3 -m unittest discover -s tests -q. Commit: "framework: dispatch prompts".

Phase 2 — Orchestrator handoff (left_undone/renewal.py, the H flow), framework section 8
   - Handoff note in I-PASS form (6) with the ICS headings (8, step 2).
   - Order: freeze new dispatches from this panel during H → checkpoint → successor
     preview → Q&A → synthesis → explicit transfer lines → rebind → relieved review.
   - Crash path when the old session is gone (8).
   - Every message to either session goes through the existing verify() and receipt
     mechanics; no automatic resend; uncertain delivery stays visible.
   - If freezing dispatches or any step needs a schema or engine change, implement
     what's possible with existing state and list the rest in the report.
   Tests: tests for renewal ordering and the freeze. Run the full suite.
   Commit: "framework: orchestrator handoff".

Docs: add a short section to README.md pointing to docs/agent-orchestration-framework.md;
update TODO.md per repo conventions.

Do not push. Do not merge. Do not reinstall the plugin from this worktree.

Final report, in plain words:
   - what changed per phase (files), tests run + results
   - what could not be done without touching the engine
   - how to try it: install from the worktree, test, then restore the main install
```

**How to test after the install**
- In the worktree: `python3 install.py` (this switches the installed links to the worktree), then reopen the panel.
- Single: dispatch one small task. Check: spec in 5 headings → back brief → done report with evidence → review.
- Team: select 2–3 independent tasks as Separate. Check: no file overlap, DECISION batching, parallel reports.
- Blocker: give a deliberately ambiguous task → expect SBAR, not a guess.
- H: run H with a worker running. Check: no new dispatch allowed, Q&A, synthesis, explicit transfer, worker report still received.
- Restore: `python3 install.py` in the main checkout.

---

## 11. Sources

> **Kept** — not covered by Matt's skills (ADR 0001).

- FAA JO 7110.65, Appendix A — Transfer of Position Responsibility: https://www.faa.gov/air_traffic/publications/atpubs/atc_html/appendix_a.html
- FEMA IS-200, Transfer of Command: https://emilms.fema.gov/is_0200c/groups/520.html
- Google SRE Book, ch. 14 Managing Incidents: https://sre.google/sre-book/incident-response/
- Incident commander role (PagerDuty guidance, summarized): https://statuspal.io/blog/2023-10-04-what-is-the-role-of-an-incident-commander
- I-PASS (AHRQ PSNet, Handoffs): https://psnet.ahrq.gov/primer/handoffs
- SBAR (ASQ): https://asq.org/quality-resources/sbar
- Completed Staff Work (1942 memo): https://govleaders.org/completed-staff-work.php
- Five-paragraph order / Commander's Intent (USMC): https://www.trngcmd.marines.mil/Portals/207/FGHT%201004%20Introduction%20to%20the%20Operations%20Order%20SO%20Excerpt.pdf
- Operations order, FRAGORD: https://en.wikipedia.org/wiki/Operations_order
- Write-ahead log and crash recovery: https://www.snowflake.com/en/developers/postgres/wal-write-ahead-log/
- Kubernetes cordon/drain: https://kubernetes.io/docs/tasks/administer-cluster/safely-drain-node/
- Claude Code worktrees: https://code.claude.com/docs/en/worktrees
