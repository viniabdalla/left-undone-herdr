# Agent Orchestration Framework — protocol, message formats and handoff models

> Framework for running coding agents as a team managed by a human CEO.
> Two orchestration modes (single dispatch, team), the message formats between roles, and the handoff models for workers and orchestrators.
> Every structure comes from a real-world practice (origin in parentheses). Anything without a direct source is marked **(adaptation)**.
> Sections 0–9 describe the method and its proposed application in Left Undone. The [operational spec](specs/orchestration-loop.md) describes current behavior and future code guarantees.
> Section 10 preserves the historical install prompt. The durable handoff records the provenance of the working copy brought from Oma Office and summarizes the LU audit. [Framework bibliography (§11)](#11-sources) · [Handoff and provenance](handoffs/2026-11-23-left-undone-bundled-methods.md) · [Optional local evidence: original framework copy](evidence/agent-orchestration-framework-oma-office.md).

<!-- This framework originated in the copy Vini pasted into the Claude session on 2026-11-22 (Windows Downloads/agent-orchestration-framework (1).md). -->

---

## 0. Skills map

[ADR 0002](adr/0002-bundle-method-and-transfer-responsibility.md) records the decision to ship the eight routines and their resources. [ADR 0001](adr/0001-adopt-matt-pocock-skills.md) records the earlier external plugin and fallback approach. The [spec](specs/orchestration-loop.md) gives each action's trigger, output and proposed controls. Terms are in the [glossary](../GLOSSARY.md).

| Bundled action | Application in the framework |
|---|---|
| `grill-with-docs` | Sections 3–5.6 use `grilling` for decisions and `domain-modeling` for agreed terms and ADRs. |
| `to-spec` | Section 4 uses the spec format for agreed product behavior and test seams. |
| `to-tickets` | Sections 3–5.1 and 9 use vertical slices and dependencies, retaining the five-paragraph order and Commander's Intent. |
| `implement-spec` | Sections 3–5 use approved dependencies, bounded dispatch, back brief, TDD at named seams, change orders and SBAR blockers. |
| `code-review` | Sections 3–5.7 and 9 use Standards and Spec. The Main's verdict cites evidence per criterion. |
| `retro` | Team review can lead to a retro based on evidence from the selected run, using the `writing-for-agents` guide for proposed improvements. |
| `improve-codebase-architecture` | An architecture request can enter directly and produce a local HTML report with `codebase-design` vocabulary. The CEO selects the candidate for follow-up. |
| `teach` | A learning request can enter directly and produce a mission, lesson, exercise and learning record under the destination policy. |

The auxiliary `pr` format informs report evidence and risk (§5.5). The auxiliary `handoff` guidance helps write the I-PASS note (§6). The worker and Main protocols (§§7–8) derive their transfer steps from the original practices in §11. The app will resolve resources by action, including when a conversation already has a spec or ticket.

Agents write briefs, assess understanding, resolve questions and judge evidence. In the proposed workflow, the controller enforces binding, authorship, ownership, order, revisions and effects. The [handoff matrices](specs/orchestration-loop.md#proposed-handoff-protocols) pair each stage with a guarantee, failure and verification.

---

## 1. Principles

> Size tickets to one fresh context using `to-tickets`. Binding verification before sending remains a code responsibility.

- **State lives in artifacts, not in heads.** If it's not in git, in the ticket record, or in a written report, treat it as missing. (FAA position relief: major problems occur with heavy reliance on memory)
- **The best handoff is no handoff.** Size tickets to fit one context. Handoffs are the fallback.
- **The coordinator doesn't execute.** The orchestrator plans, briefs, assigns and reviews; workers implement. (Google SRE / PagerDuty incident commander)
- **Completion needs evidence.** A status or a claim doesn't prove done.
- **Verify before every send; never resend automatically.** An uncertain delivery stays visible for a human. (Left Undone engine rule, unchanged.)
- **The human gets decisions, not questions.** Plain language, options, a recommendation. (Completed Staff Work)

---

## 2. Roles

> The Reviewer uses the two axes of `code-review`. The current Main owns the formal verdict.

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

> Proposed LU flow. Enter using the applicable action and existing artifacts. A valid verdict closes a dispatched objective.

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

> Proposed LU flow. Spec, tickets, decisions, execution, review and retro can start from their corresponding artifacts. Worktree automation and stalled-worker handling are framework guidance outside the LU ticket plan.

Several tickets, several workers, possibly in parallel.

```
CEO selects tasks
  → Orchestrator: splits into tickets (one reviewable result each), maps dependencies
  → Orchestrator: batches open questions into one DECISION list for the CEO
  → For each independent ticket: TICKET SPEC → dispatch (parallel)
  → Dependent tickets wait for the accepted result of their dependency
  → Each worker: BACK BRIEF → work → BLOCKER / DONE REPORT
  → Each result: REVIEW (5.7) → Main verdict (Done / Not done)
  → Orchestrator: integrates, reports progress to the CEO in plain language
```

- **Isolation:** one worktree + branch per ticket is the target (feature-branch practice; Claude Code `.claude/worktrees/`). Until the engine supports it: parallel tickets in the same worktree are allowed only when their allowed files don't overlap **(adaptation)**.
- **Review:** every delivery is assessed on Spec and Standards, with the Main responsible for the final verdict. Use fresh independent review according to risk, including identity, data, migrations and handoffs; the Main may review simple adjustments directly. See the [approved review policy](specs/orchestration-loop.md#approved-review-policy). Runtime enforcement remains future work.
- **Batch decisions:** non-urgent CEO decisions go out together; only blocked tickets wait; others continue.
- **Stalled (historical framework guidance):** mark inactivity for review without automatic action. Watchdog operations belong to their own project scope.

---

## 5. Message formats

### 5.1 TICKET SPEC — orchestrator → worker (five-paragraph order, SMEAC + Commander's Intent)

> Use `to-tickets` for the result, dependencies and criteria, and `tdd` for test seams. Keep intent, scope and logistics in the brief.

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

> The worker confirms the brief before editing.

```markdown
BACK BRIEF — ticket <id>
Mission: <one line, own words>
Approach: <one or two lines>
Acceptance checks: <list>
Unclear: <none | items → send BLOCKER instead of guessing>
```

### 5.3 CHANGE ORDER — orchestrator → worker, after dispatch (FRAGORD)

> The Main issues an additive change order.

```markdown
CHANGE ORDER — ticket <id>
Changes: <what is different now>
Unchanged: everything else in the ticket spec
Effective: now
```

The original spec is never edited in place; changes are additive.

### 5.4 BLOCKER — worker → orchestrator (SBAR)

> The worker reports a blocking condition and a recommended action.

```markdown
BLOCKER — ticket <id>
S: <what is happening now>
B: <what was done before hitting it>
A: <my assessment of the cause>
R: <what I recommend / need; options A/B if any>
```

### 5.5 DONE REPORT — worker → orchestrator

> The auxiliary `pr` reference supplies summary, before/after evidence and merge risk. The report lists proof per criterion and goes to the Main for review.

```markdown
DONE — ticket <id>
Result: <one line>
Evidence per acceptance check:
  - <check> → <command run + observed result | file:line | commit sha>
Not done / limitations: <none | list>
Files changed: <list>
```

### 5.6 DECISION — orchestrator → CEO (Completed Staff Work)

> `grilling` supplies numbered questions with recommendations.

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

> Assess Standards and Spec separately against the pinned base, contract and result. The Main records the verdict with observed evidence per criterion.

```markdown
REVIEW — ticket <id>: DONE | NOT DONE
Standards: <rule and observed evidence>
Spec: <each acceptance check → observed evidence>
Revision: <base, commits, contract and result>
Reason (if NOT DONE): <what is missing>
```

---

## 6. Handoff note format (I-PASS)

> Use the auxiliary `handoff` guidance for the note. The receiver completes the I-PASS synthesis.

Used by any role that hands off. The software mapping of each letter is an **(adaptation)**; the five parts and the severity words are kept.

```markdown
# HANDOFF — <role> · <conversation / ticket>
I — Severity: stable | watcher | unstable — <one line why>
P — Summary: goal, what was done, current state (branch, last commit, tests).
    Main: active tickets with owner and state, report queue, pending CEO decisions.
    Worker: ticket and attempt, pending files, authorized commit, test results.
    Both: references to the contract and evidence.
A — Action list: next steps, each with owner (successor / worker X / CEO) and order.
S — Situation & contingency: "If X, then Y." Risks, decisions made + why, dead ends.
S — Synthesis by receiver: (filled by the successor) own-words summary + questions.
```

---

## 7. Handoff model — worker

Proposed LU protocol for context pressure or a worker that cannot continue. The original framework gives advisory thresholds (~60% warning and ~70% handoff) as an **(adaptation)**. The [worker matrix](specs/orchestration-loop.md#worker-handoff) defines enforcement and acceptance.

1. **Stop at a safe checkpoint** when the worker needs relief. Record commits if authorized, pending files, tests run or reason for omission, risks and next action in a private I-PASS note tied to the ticket and attempt. Send it to the Main. Origin: original §7 and I-PASS.
2. **Preview and synthesize.** A fresh successor reads the contract, note, checkpoint, `git status` and `git diff`, then restates the mission and remaining work and asks the Main. The Main answers and confirms or corrects the synthesis. If the old worker is absent, the Main names gaps and verifies the available state. Origin: FAA steps 1–2 and I-PASS. The Main answering in place of the outgoing worker is an **(adaptation)**.
3. **Accept and change responsibility.** The successor explicitly accepts. LU then activates the next attempt of the same ticket and keeps old reports under their original attempt. The Main confirms the transfer before retiring the old session. Origin: FAA step 3 and Google SRE. The attempt boundary is an **(adaptation)**.

## 8. Handoff model — orchestrator

Proposed LU protocol for `H`, when requested by the CEO or when nearing the Main’s context limit. The [Main matrix](specs/orchestration-loop.md#main-handoff) defines enforcement and acceptance. The current renewal transport supplies receipts and list import. Responsibility transfer requires the following additional steps.

| Step | Application | Origin |
|---|---|---|
| 1. Suspend assignments | Record the transition. Gate new requests and prepared launches. Let active reports arrive and surface already-started launches. | Kubernetes cordon, ICS transfer briefing |
| 2. Checkpoint | Pin the event position and private I-PASS note with situation, priorities, tickets, owners, report queue, decisions, actions and evidence. | ICS, I-PASS |
| 3. Preview | The verified successor reads the authorized records with the note and states the revision seen. | FAA step 1 |
| 4. Dialogue | The successor states questions or that there are none. The outgoing Main answers. | FAA step 2 |
| 5. Synthesis | The successor restates mission, priorities, tickets, decisions and actions. The outgoing Main validates or requests correction and fresh synthesis. | I-PASS synthesis by receiver |
| 6. Explicit transfer | The outgoing Main releases. The successor accepts the reviewed scope. Reconcile changes and present material deltas for renewed acceptance. Compare owner, generation and event position and transfer list, panel, monitor, dispatches, reports and review authority together. | FAA step 3, Google SRE, ICS. Transactional reconciliation is an **(adaptation)**. |
| 7. Announce | Tell the CEO which Main now owns the work, transfer time, running workers and pending items. | ICS transfer-time communication |
| 8. Final check | The outgoing Main gets one final check and can raise an omission to the successor. Record the response and any correction. | FAA step 4 |
| 9. Resume | Resume assignments after the check and close the origin after completion. | Kubernetes uncordon, FAA step 4 |

**Recovery (adaptation from write-ahead log replay).** Before transfer, cancellation restores assignment eligibility to the original Main. After transfer, resume under the new owner. If the origin disappeared, reconstruct the checkpoint and events, identify inconsistencies and missing confirmations, and collect synthesis and acceptance from the verified successor. Record the missing release as missing. Under the [approved recovery authority policy](specs/orchestration-loop.md#approved-missing-origin-recovery), present the recovered evidence and gaps to Vini, obtain his explicit authorization, then obtain successor acceptance before transferring responsibility. This remains a future runtime requirement.

The FAA guidance assigns shared responsibility to the outgoing and incoming roles for a complete briefing and satisfactory understanding before assumption.

---

## 9. Checklists

> Checklists for the proposed LU workflow. See the spec for controller checks and integrated acceptance.

**Before dispatch (orchestrator)**
- [ ] All 5 spec headings filled; Intent present; acceptance checks testable
- [ ] Do-NOT-touch listed; model/effort chosen
- [ ] Team mode: allowed files don't overlap between parallel tickets in the same worktree
- [ ] Questions only the CEO can answer → sent as DECISION, not inside the spec

**Before closing a ticket (reviewer)**
- [ ] Every acceptance check has evidence the reviewer observed
- [ ] Limitations listed; nothing closed on a claim alone

**For either handoff**
- [ ] Record the available checkpoint state, files or authorized commits, and test results or reasons for tests omitted.
- [ ] Record the I-PASS briefing, the verified successor's synthesis and explicit acceptance before the transfer.

**Normal path**
- [ ] Resolve pending questions and confirm the synthesis. If it needs correction, record and validate the revised synthesis.
- [ ] For a Main handoff, record explicit outgoing release, reconcile changes and renew acceptance for material changes. Announce the transfer and record the outgoing Main's final check before resuming assignments.
- [ ] For a worker handoff, have the Main validate the synthesis and activate the next attempt under the same logical ticket after acceptance.

**Recovery path**
- [ ] Reconstruct the checkpoint from available records and reconcile changes. Identify unresolved gaps and record unavailable steps, including any missing outgoing release or final check.
- [ ] For a Main handoff with the origin absent, verify authorization under the recovery policy before transferring ownership. The recovery record and successor acceptance document the passage. The [approved policy](specs/orchestration-loop.md#approved-missing-origin-recovery) requires presenting the recovered evidence and gaps, Vini's explicit authorization for this recovery and then successor acceptance before transfer.
- [ ] For a worker handoff with the origin absent, have the Main verify available evidence, record gaps and validate the successor's synthesis. Activate the next attempt under the same ticket after explicit acceptance.

---

## 10. Install prompt — Left Undone, separate worktree, for testing

> Historical prompt and test instructions. Current execution scope comes from the [spec](specs/orchestration-loop.md) and [registered plan](plans/2026-11-23-lu-native-plan.md).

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

> Original framework bibliography.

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
