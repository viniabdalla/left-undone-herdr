# Spec — Left Undone orchestration loop

**Status (2026-11-23, `feat/handoff-v2`)** — LU01 documentation was accepted. The [remaining-work v2 spec](2026-11-23-left-undone-remaining-v2.md) is the current product revision confirmed after the Grill; the [revised implementation plan](../plans/2026-11-23-left-undone-remaining-v2.md) and its individual tickets are ready for technical review. This document preserves the detailed protocol matrices and historical graph. See [LU-NATIVE-PLAN, dispatch 27](../plans/2026-11-23-lu-native-plan.md), [ADR 0002](../adr/0002-bundle-method-and-transfer-responsibility.md) and the [framework](../agent-orchestration-framework.md).

## Problem and current behavior

Left Undone keeps a private task list for each conversation and can dispatch work to fresh workers. The Main coordinates and reviews. The binding identifies the recipient. Project scope governs explicit Markdown import and export. Watchdog has its own project work and execution scope.

The audit reproduced three Left Undone cases in temporary SQLite. The durable handoff summarizes the findings and their provenance. [Audit summary in the handoff](../handoffs/2026-11-23-left-undone-bundled-methods.md#auditoria-já-feita) · [Optional local evidence: audit output](../evidence/auditoria-handoff-2026-11-23.json).

| Observed today | Requirement for future work |
|---|---|
| During `H`, the origin closed A and created B after export. The successor imported A as open and missed B. | Reconcile all relevant changes through the ownership transfer. LU08–LU09. |
| Import copied tasks. Dispatches and reports stayed queryable under the old `parent` only. | Transfer authority over the approved list, dispatches and reports together. LU09. |
| A worker's `done` closed an item with zero formal verdicts. | Route results to review. Only the Main's valid verdict can close a dispatched objective. LU05–LU06. |

The internal package, instruction-guided existing shortcuts, verdict-controlled completion, ordered events and reconciliation, suspension of assignments, dispatch transfer, worker succession and the associated migrations are future work. The external plugin, one-line fallback and unchanged-engine limit describe the historical approach in [ADR 0001](../adr/0001-adopt-matt-pocock-skills.md). The new scope includes engine changes required for enforcement.

## Confirmed requirements

- Distribute the eight routines' instructions and resources with Left Undone, retaining origin, license and version or hash. Users enter through the app without installing the Matt Pocock plugin or typing slash commands.
- Enter at the action that fits the current conversation and artifacts. A conversation with an existing spec can start at **Dividir em tickets**. The whole sequence is optional.
- The Main plans, selects and briefs fresh workers for bounded tickets, then reviews each delivery. The method guides judgment. Code enforces identity, authority, state transitions and closure.
- Main and worker handoffs transfer responsibility with evidence. The protocol below maps each stage to the practices listed in the framework bibliography. The durable handoff records where the original framework came from. [Framework bibliography](../agent-orchestration-framework.md#11-sources) · [Handoff and provenance](../handoffs/2026-11-23-left-undone-bundled-methods.md) · [Optional local evidence: original framework copy](../evidence/agent-orchestration-framework-oma-office.md).

## Proposed method actions

Vini rejected a separate **Método** entry. Incorporate the Matt routines' instructions and resources through the existing shortcuts. In particular, `0` (Dispatch) must orchestrate the selected work using that material, rather than merely open a worker. Existing `P` (Planning: decisions, spec and tickets for approval), `R` (reports), `V` (review), `H` (Main handoff) and Agents remain entry points. Dispatch orchestrates approved execution; sufficiently defined work may enter it directly. Add dedicated **Arquitetura**, **Aprender** and **Retrospectiva** buttons alongside the existing controls, as Vini explicitly requested. Planning covers clarification/spec/tickets, Dispatch orchestrates execution, and the existing review path covers delivery review. Do not add a Método entry; new keyboard bindings for the three buttons have not been selected. Show the verified recipient and selected input items or artifacts as applicable. Cancel, failure or recipient change preserves the selection, page and draft.

| Action and source | Trigger | Agent output and approval |
|---|---|---|
| **Esclarecer** · `grill-with-docs` | Ambiguous design or scope | Read code, glossary and ADRs. Present numbered questions with recommendations, confirm understanding, and record agreed terms and decisions. |
| **Escrever spec** · `to-spec` | Agreed requirements or sufficient references | Produce a Markdown spec in `docs/specs/` with problem, solution, stories, decisions, tests, exclusions and open questions. Confirm test seams and show the exact revision for approval. |
| **Dividir em tickets** · `to-tickets` | Existing spec, plan or conversation | Propose numbered vertical slices, each with a stable ID, observable result, acceptance criteria and dependencies. After approval, publish once in LU. Reject cycles and missing dependencies. |
| **Executar spec** · `implement-spec` | Approved tickets with accepted dependencies | Main selects the frontier, briefs and chooses model/effort. Worker gives a back brief, applies TDD at agreed seams and supplies evidence per criterion. Recheck owner, contract and dependencies at launch. |
| **Revisar** · `code-review` | Delivered result or selected diff | Fix the base, commits, contract and result revision. Report Standards and Spec independently with cited evidence. Surface invalid bases, unexpectedly empty diffs and unproven criteria. The current Main issues the verdict. |
| **Retrospectiva** · `retro` | Request about an identified execution | Use authorized evidence from the run and rank improvements by severity. The CEO selects proposals to turn into edits or tickets. |
| **Arquitetura** · `improve-codebase-architecture` | Architectural friction or frequently changed area | Read history, glossary and ADRs. Produce local HTML with candidates, files, friction, alternatives and before/after diagrams. Deepen only the selected candidate. Bundle styles and diagrams for local reading. |
| **Aprender** · `teach` | Learning request tied to the user's context | Confirm mission and prior knowledge. Deliver a short HTML lesson, exercise with feedback, references and a learning record. Reopen authorized material in a later session. The exercise leaves implementation ticket status independent. |

### Distribution and resource closure

Use a selective, local catalogue from Matt Pocock's package **1.3.1**. Keep the full MIT license and `Copyright (c) 2026 Matt Pocock`. Record upstream origin, version, relative path and SHA-256 for each original. Keep each LU adaptation distinguishable, hashed and justified. Preserve the chosen version for each proposal and attempt.

| Action or shared protocol | Resources to resolve |
|---|---|
| Esclarecer | `grilling`, `domain-modeling`, its `GLOSSARY-FORMAT.md` and `ADR-FORMAT.md`. |
| Escrever spec and Dividir em tickets | Embedded spec and ticket templates. Map tracker and triage vocabulary to LU. |
| Executar spec | `tdd`, `tests.md`, `mocking.md`, the review format from `code-review`, and the framework brief, blocker and change order. |
| Revisar and reports | Embedded review instructions and two-axis format. Auxiliary `pr` reference for evidence and risk, including `CREDITS.md` and credit to Dex Horthy/Humanlayer. |
| Retrospectiva | `writing-for-agents` and conditional `SKILL-MECHANICS.md`. |
| Examinar arquitetura | `codebase-design`, `DEEPENING.md`, `DESIGN-IT-TWICE.md` and `HTML-REPORT.md`. |
| Aprender | `MISSION-FORMAT.md`, `RESOURCES-FORMAT.md`, the teaching `GLOSSARY-FORMAT.md` and `LEARNING-RECORD-FORMAT.md`. |
| Main and worker handoffs | `handoff` as note-writing guidance and framework I-PASS. |

Resolve mandatory and conditional references transitively from the installed LU directory. Validate paths and hashes before sending. Deliver required file content when the provider cannot read the local path. Treat `disable-model-invocation` as source metadata and resolve calls to skills, tracker and agents through LU. Distinguish bundled templates from project inputs and outputs, including the two glossary formats. Exclude caches, runtime dependencies of the original plugin, personal configurations and accounts. Remove the project's external plugin activation in the future delivery. Updates require source and adaptation diffs, license review, a new manifest and verification with both providers. LU02 must demonstrate resource closure.

## Proposed handoff protocols

Binding checks cover provider, account, conversation UUID, history, pane, terminal, PID and process start. A Main action also requires current ownership. A worker callback requires the logical ticket, attempt and verified sender binding. A token is one part of attribution. An uncertain send stays visible for human inspection. The framework's [bibliography](../agent-orchestration-framework.md#11-sources) supplies the practices named below.

### Main handoff

| Stage and origin | Agent responsibility | Code guarantee and failure avoided | Proposed verification |
|---|---|---|---|
| Suspend assignments · Kubernetes cordon and ICS | Main confirms origin and scope shown. | Record handoff, gate new requests and prepared launches, accept active worker reports, and surface launches already started. Prevent new work escaping the transfer. | LU08 attempts both assignment paths while a running worker reports. |
| Checkpoint and preview · ICS, FAA step 1, I-PASS | Outgoing Main records severity, situation, priorities, tickets and owners, expected reports, CEO decisions, actions with owners, contingencies and references to specs, commits, diffs and tests. Verified successor reads authorized records. | Persist a private checkpoint and event cursor. Preview shows the revision read. Prevent a stale or foreign snapshot from passing as current. | LU08–LU09 inspect checkpoint, preview revision and isolation from a third conversation. |
| Questions, answers and synthesis · FAA step 2 and I-PASS | Successor asks or records that there are no questions, then restates mission, priorities, tickets, decisions and next actions. Outgoing Main confirms or corrects. Successor revises a corrected synthesis. | Record authors and revisions. A pending answer or correction blocks transfer. `READY` and `RESTORED` attest transport. | LU09 exercises unresolved questions, corrected synthesis and transport-only replies. |
| Explicit release, acceptance and transfer · FAA step 3, Google SRE and ICS | Outgoing Main explicitly releases. Successor explicitly accepts the scope seen and acknowledges material changes since synthesis before renewing acceptance. | Reconcile item creation, edits, closures, owner changes and reports through the transfer. In one transaction compare owner, generation and event position and transfer authority for the approved list, panel, monitor, dispatches, reports and review. Prevent split ownership and lost work. | LU09 closes A, creates B and receives a worker report across the transition. The new Main sees and can review the report once. The third conversation is unaffected. |
| Final check, announcement and resumption · FAA step 4, ICS and Kubernetes uncordon | Announce new Main, transfer time, workers and pending items. Outgoing Main gets a last check and can flag omissions to the successor. | Record the check and any correction. Resume assignments after the final check and close the origin after completion. Prevent an incomplete transfer from losing its last witness. | LU09 resumes across a crash between announcement, final check and release of assignments. |
| Cancel or recover · journal replay, adapted from write-ahead log recovery | With the origin absent, reconstruct checkpoint and events, surface gaps and contradictions, and collect successor synthesis and acceptance under the recovery policy. Record unavailable confirmations as absent. | Before transfer, cancellation restores assignment eligibility to the old owner. After transfer, resume under the new owner. Identify recovery explicitly, preserve provenance and hold if destination identity is unproven. If the origin is absent after transfer, record its unavailable final check in the recovery history. | LU08–LU09 cancel before transfer, restart after it, and recover with origin absent and destination changed. |

### Worker handoff

| Stage and origin | Agent responsibility | Code guarantee and failure avoided | Proposed verification |
|---|---|---|---|
| Safe stop and note · original framework §7 and I-PASS | Outgoing worker finishes the smallest safe step and records contract, ticket and attempt, commits if authorized, pending files, test results or reason for omission, risks and next action. Main receives the note. | After the safe stop, suspend ticket execution for the handoff and pin the note to the current attempt. Prevent loss of checkpoint or accidental reassignment of another ticket. | LU10 hands off with a dirty diff and a test pending, and rejects a note for the wrong attempt. |
| Preview, dialogue and synthesis · FAA steps 1–2 and I-PASS, adapted to the Main | A fresh successor reads the contract, note, checkpoint, `git status` and `git diff`. It synthesizes and asks the Main, who answers and validates the understanding. If the worker disappeared, the Main records gaps and checks the available state before authorizing resumption. | Bind the candidate and record validation. Restrict the candidate to preview and dialogue until acceptance. Prevent work before a validated understanding. | LU10 attempts execution before acceptance and exercises a missing or corrected note. |
| Acceptance and attempt transfer · FAA step 3 and Google SRE | Successor explicitly accepts the ticket. The Main announces the new responsible worker and retires the old session after the switch. | Atomically activate a new attempt generation under the same logical ticket after acceptance. Keep late reports in the old attempt's history. Prevent a stale callback from closing or overwriting the current attempt. | LU10 exercises duplicate acceptance and a delayed old report while the new attempt awaits review. |

The Main uses the five-paragraph order and Commander's Intent for briefs, back brief before edits, FRAGORD for scope addenda, SBAR for blockers and Completed Staff Work for CEO decisions. The agent assesses understanding and evidence. The controller enforces who may act, in what order, on which revision, and with what effect.

## Proposed persistence and compatibility

- **Ownership.** Persist current owner, generation and explicit transfer history. Preserve stable item IDs, provenance and exchange keys. The transferred set comes from confirmed scope and verified ownership. Keep sibling conversations and unproven legacy items outside that set. `H` uses the private database. Markdown remains an explicit exchange.
- **Events and effects.** Record ordered events in SQLite with their corresponding writes, including collector changes. Keep transcript cursor and deduplication per physical session. A collector acting under an old generation revalidates before writing. Treat binding files and monitors as recoverable projections. Persist intent before external effects such as sending, opening tabs and closing sessions, then inspect uncertain outcomes before acting again. Herdr retains a window between identity verification and sending.
- **Results and verdicts.** Version the logical ticket, attempt, contract and result separately. A later valid result supersedes the review in flight and returns the objective to review. Identical callbacks apply once. Plans, receipts, blockers and worker reports leave dispatched implementation objectives open until a valid Main verdict closes each proven objective transactionally. Enforce this at all entry points, including manual closure, curation, `V`, collection, consolidation and native snapshots. Retain ordinary task behavior.
- **Concurrent documents.** SQLite is authoritative for LU tickets and owners. `TODO.md` can be an approved input or index. `.left-undone/tasks.md` is exchange. Pin input revisions and hashes and revalidate at approval, publication, launch and review. Surface conflicts with the draft intact. Use conditional atomic file replacement and an identifiable, resumable operation across file and database.
- **Migration.** Use an explicit schema version and additive transaction tested on a copy. Initialize ownership from verified session or `parent` records. Preserve IDs, members, selections, timestamps, exchange keys, closures, active callbacks and reviews. Keep legacy `done` without verdict identifiable as historical. Inventory pending `*.renewal.json` journals for assisted reconciliation and drain or identify old writers before enabling new guarantees. Failed migration leaves the database and journals recoverable. Installation and removal preserve persisted data.

## Confirmed product policy

Vini approved the default Main handoff scope in this conversation: transfer the entire operation of the bound conversation, including its private tasks and owners, active workers and linked dispatches, reports, reviews, approvals, history, and plans and decisions needed for continuity. Show the scope before transfer and reconcile changes during the passage. After confirmed transfer, the outgoing Main relinquishes command. Other conversations retain their private tasks and owners. Partial delegation is outside this default handoff scope. This is an approved requirement for future implementation, not a runtime guarantee already delivered.

### Approved missing-origin recovery

Vini approved recovery when the outgoing Main is unavailable: reconstruct the checkpoint, tasks and reports from available records; show the recovered evidence and unresolved gaps to Vini; obtain his explicit authorization for this recovery; then obtain the verified successor's synthesis and acceptance before transferring responsibility. Record absent outgoing release and final checks as unavailable, never as granted. The alternative of waiting for the origin is not required once this recovery is authorized. This is an approved future requirement; identity verification and reconciliation remain mandatory.

### Approved review policy

Vini approved reviewing every delivery on both Spec (requested outcome and observed evidence) and Standards (architecture, project rules and quality). The Main owns the final verdict. Independent review in a fresh context is required according to risk, including changes to identity, data, migrations and handoffs; the Main may review simple adjustments directly. Two fresh reviewers are not required for every delivery. This is an approved requirement for future implementation of the review controls.

### Approved complete-release coverage

Vini approved complete release only after acceptance in both Codex and Claude. Acceptance covers all eight bundled routines, Main and worker handoffs, recovery, reports and delivery review. Implementation and testing may begin with one provider; the complete version remains pending until both have passed, with results recorded separately. This decision sets the release criterion and does not claim that either provider has passed yet.

### Approved learning destination

Vini delegated choosing a suitable NAS destination. For his installation, use `vini-nas/01-pessoal/05-educacao/aprendizagem-ia/`, organized by project and learning mission. The `left-undone-herdr/` project directory is prepared on the NAS. Store the mission, lessons, exercises, references and learning record together and reuse the selected destination across authorized sessions; the handoff carries the destination while preserving access boundaries. This is a deployment choice for Vini, not a hardcoded NAS address for every app user. LU12 must persist and resolve the configured destination; no runtime integration was implemented by preparing the directory.

### Approved provider choice and shortcut integration

Vini requires choosing Codex or Claude as the handoff destination, including a change from the source provider. A same-provider-only first version was proposed and rejected. Verify the selected destination account, process and conversation without inheriting another provider's credentials or inferring a recipient from focus. The full-release acceptance must cover both same-provider and cross-provider paths, preserving the handoff's ownership, reconciliation and explicit-acceptance guarantees. Selection controls and account-selection behavior remain to be detailed before implementation.

Vini also rejected a separate Método entry: use the existing shortcuts, with Dispatch orchestrating via the incorporated Matt instructions and resources. The original registered plan remains preserved; this confirmed decision supersedes its proposed menu. These are approved requirements, not delivered runtime behavior.

### Approved Planning and Dispatch split

Vini approved `P` (Planning) preparing decisions, the spec and tickets for approval. `0` (Dispatch) orchestrates approved execution and clarifies gaps as needed. A sufficiently defined task may enter Dispatch directly without a mandatory prior Planning round. These controls use the relevant incorporated Matt instructions, not a separate Método entry. Native planning remains a provider capability; its invocation must serve this user-facing contract. The subsequent button and notification decisions below complete the high-level routing; detailed UI layout and delivery mechanics remain implementation design work under the confirmed notification policy below.

### Approved dedicated buttons and completion updates

Vini requested dedicated buttons named **Arquitetura**, **Aprender** and **Retrospectiva**, alongside the current controls, while keeping the rejection of a generic Método entry. Each button uses its matching bundled routine and authorized input context. Preserve the existing keyboard shortcuts; select any additional bindings without collisions during UI design.

Vini requires immediate automatic notification to the verified Main when a plan becomes ready or a worker delivers, and an update of Left Undone by the curator as well. Trigger this flow from the persisted readiness/delivery event rather than waiting for the user to open reports. Reflect plans as awaiting approval and worker deliveries as awaiting review; only the valid Main verdict can complete a dispatched objective. Bind updates to the exact ticket, attempt and result revision, and reconcile repeats without duplicate effects. The curator update and Main notification must both occur; neither alone proves delivery, approval or completion. Vini approved immediate panel updates when the Main is busy, with the message pending until the verified Main can receive it, preserving work in progress. Expose pending versus delivered notification state. Do not mistake submission uncertainty for confirmed delivery or automatically resend an uncertain message. This records requirements, not implemented notifications.

## Pending product policies

All five product policy questions have been decided in this conversation. LU01 documentation is accepted; the selected policies still require implementation and acceptance in their dependent tickets. The [five questions in the registered plan](../plans/2026-11-23-lu-native-plan.md#7-perguntas-ao-vini-para-aprovação) remain preserved as the original proposal.

## Proposed tickets and dependencies

**Historical graph:** this table records LU-NATIVE-PLAN before the latest Grill. Use the [revised graph and individual tickets](../plans/2026-11-23-left-undone-remaining-v2.md#tickets-e-ordem-recomendada) for the next execution review, including LU15–LU17. The original dependency rows below are preserved as history, not a second active dispatch contract.

The Main coordinates review and releases dependencies after acceptance. Each worker receives a bounded delivery. Today workers share the Main's working directory, so the Main serializes overlapping edits. Worktree automation, merge, PR publication and scheduled runs are outside this plan.

| Ticket | Blocked by | Proposed result | Proposed verification |
|---|---|---|---|
| LU01 | — | Reconcile spec, framework, glossary and TODO. Record ADR 0002 and historic links. | Review the eight actions, two protocols, origins and enforcement. Check the documentation-only diff. |
| LU02 | LU01 | **Esclarecer** with local catalogue, manifest, license and resolution for all eight actions. | Start a round without the plugin and resolve the ADR format. A missing required resource aborts before sending. |
| LU03 | LU02 | **Escrever spec** from current agreements and documents. | Approval writes the exact previewed revision. A concurrent edit preserves both draft and user file. |
| LU04 | LU02 | **Dividir em tickets** from a new or existing spec. | Approve and publish the graph once. Reject cycles, missing dependencies or stale approval. |
| LU05 | LU01 | Separate worker result, attempt generation and Main verdict. | Callback, `V` and collector leave candidates open. Use legacy fixtures and test partial acceptance in Together. |
| LU06 | LU02, LU05 | **Revisar** against fixed base, contract and result. | Observe two review axes and proof per criterion. A changed result invalidates an in-flight review. |
| LU07 | LU04, LU06 | **Executar spec** through `0` and `P` with bounded briefs and TDD guidance. | Check native planning and the outstanding plan-ready notice, accepted dependencies at launch, back brief and evidence format. |
| LU08 | LU05 | Main checkpoint, suspension and recoverable cancellation. | Block both assignment paths, display A closed, B new and incoming report, and restore original assignment eligibility on cancellation. |
| LU09 | LU02, LU08 | Complete Main handoff and recovery, including consistent transfer of dispatches and reports. | Verify explicit transfer and one owner across restarts, a worker finishing in flight, final check and identified missing-origin recovery. |
| LU10 | LU02, LU05 | Pass a worker's ticket to a new attempt through Agents. | Restrict candidate to preview before acceptance. A late report stays with the prior attempt and the logical ticket ID is stable. |
| LU11 | LU02 | **Arquitetura** button with local HTML and selected follow-up. | Inspect candidate friction, files and diagrams offline. Deepen only the selected candidate. |
| LU12 | LU02 | **Aprender** button with lesson formats and continuity. | An authorized second session retrieves mission, lesson, exercise and record in the selected destination. |
| LU13 | LU02 | **Retrospectiva** button from selected run evidence. | Each suggestion points to an observation. Only the selected proposal becomes a task or edit. |
| LU14 | LU03, LU07, LU09, LU10, LU11, LU12, LU13 | Integrated acceptance, README, operational limits and implementation retro. | Run the matrix below through normal installation and document recovery and limits for both providers. |

### Integrated acceptance

Use temporary state and disposable Codex and Claude sessions. Record separate provider results. Extend the existing dispatch, renewal, exchange, install, curation, review, identity and panel checks. Run `python3 -m unittest discover -s tests -q`.

| Future scenario | Required observation |
|---|---|
| Isolated installation without plugin, global skills or network resolution | All eight actions receive the right resources. Verify conditional references, both glossary templates, invalid hashes and paths outside the package. |
| Concurrent edits to TODO, spec, ticket or selected item | Preserve the draft and user edit. Stale approval fails and retry of valid approval publishes once. |
| Main handoff with A, B, an active worker and a third conversation in one project | A closed, B open and one report in `R` and Agents, review by new Main, third list unchanged. Repeat before, during and after transfer. |
| Interrupt before or after each stage and each Herdr side effect | A single owner, resumable state, identifiable recovery with missing confirmations, and no automatic retry of an uncertain send. Test cancellation and double confirmation. |
| Plan readiness or worker delivery | Notify the verified Main immediately and trigger the curator update for the exact revision; expose awaiting approval/review, preserve the objective as open, and prevent duplicate effects when the same event is observed again. |
| Worker succession with a late report, in-flight verdict and newer result | Old attempt remains history, stale verdict cannot close, Together supports partial acceptance, and plan or receipt leaves implementation open across entry points. |
| Handoff destination provider selection, including Codex → Claude and Claude → Codex | Verify the chosen destination account and conversation, preserve the full scope and reports, and require successor acceptance. Include same-provider paths and account/identity changes during selection. |
| Identity changes after selection, Codex `/new` or `/resume`, or busy Claude | Verified rejection or pause with selection and page intact. Uncertain sends remain open for inspection. |
| Legacy database with private tasks, imports, unproven owner, unreviewed result and interrupted handoff | Migration and repeated reopening preserve identity, history, pending work and exchange keys. Normal installation finds resources and removal preserves state. |

### Historical work and mapping

T1 was delivered in `5c9c83e` and `1e4a07a`, approved in the prior conversation and closed there. A formal recorded verdict is a separate decision. LU01 builds on those documents. The remaining historical scope maps as follows, with its open status preserved.

| Historical work | Current proposed scope |
|---|---|
| T2 · Dispatch request | Partially reused in LU02, LU04 and LU07. |
| T3 · Worker prompt | LU05 and LU07. |
| T4 · Main verdict | LU05 and LU06. |
| T5 · Handoff prompts | LU08–LU10. |
| T6 · README, TODO and retro | LU13 and LU14. |

The original checklist below records the historical scope, wording and markers. It is superseded as an execution contract. Use the status and mapping above for current planning.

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
