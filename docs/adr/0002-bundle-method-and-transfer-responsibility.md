---
status: accepted
---

# Bundle the method and transfer responsibility in Left Undone

Vini confirmed that Left Undone will ship the instructions and resources for `grill-with-docs`, `to-spec`, `to-tickets`, `implement-spec`, `code-review`, `retro`, `improve-codebase-architecture` and `teach`. Users enter at the action they need in an existing or new conversation, without installing the Matt Pocock plugin or invoking slash commands. The Main coordinates and reviews. Fresh workers implement bounded tickets. Both Main and worker handoffs must transfer responsibility with evidence. This decision supersedes the external skill lookup, one-line fallback and unchanged-engine constraint in [ADR 0001](0001-adopt-matt-pocock-skills.md), retained as history.

The current LU audit observed a stale imported list during `H`, reports remaining under the old Main after import, and a worker result closing a task without a formal verdict. Engine changes are in scope where identity, reconciliation, ownership, acceptance and completion require enforcement. Left Undone owns conversation tasks and handoffs. Watchdog's project work and execution are a separate scope. [Audit summary in the durable handoff](../handoffs/2026-11-23-left-undone-bundled-methods.md#auditoria-já-feita) · [Framework bibliography](../agent-orchestration-framework.md#11-sources) · [Optional local evidence: audit output](../evidence/auditoria-handoff-2026-11-23.json).

## Considered options

- **Local versioned catalogue and LU adaptations (proposed design).** Ship the selected resource graph and use LU's verified routing, tracker and dispatch paths. The manifest lets maintainers check exactly what reached each provider.
- **Embed the material in each prompt.** Requires fewer components initially. Repetition across providers increases message size and source drift, and prompt changes alone leave the demonstrated state transitions unenforced.
- **Install copies in each provider's skill directories.** Reuses provider discovery. Depends on account permissions and lookup behavior and introduces naming and version conflicts.

## Consequences

The proposed catalogue keeps upstream originals and LU adaptations separately identifiable, including original paths and SHA-256, MIT license and copyright, version, adaptation reasons and auxiliary credits. Maintainers own resource closure, updates and verification on both providers. The proposal also requires durable checkpoints, versioned state, recovery and compatible migration. Agents judge understanding and evidence. Code enforces binding, ownership, ordering, revision and effect.

Package, shortcut integration and runtime changes are future work. The [spec](../specs/orchestration-loop.md) and [registered plan](../plans/2026-11-23-lu-native-plan.md) describe the proposed design and acceptance. This ADR's accepted status applies to the confirmed decisions. All five product policies are now decided; runtime implementation and acceptance remain pending.

## Confirmed handoff scope

Vini approved transferring the entire operation of the bound conversation to the successor Main: private tasks and owners, active workers and linked dispatches, reports, reviews, approvals, history, and plans and decisions needed to continue. The preview exposes this scope; changes during the passage must be reconciled. After confirmed transfer the outgoing Main relinquishes command. Private tasks from other conversations retain their owners. A subset transfer was considered and set aside for the default handoff; partial delegation would require its own explicit responsibilities. This records an approved requirement, not an implemented guarantee.

## Confirmed recovery authority

Vini approved recovery without the outgoing Main after the successor reconstructs the available checkpoint, tasks and reports and presents the evidence and gaps. Vini explicitly authorizes that recovery; the verified successor then confirms understanding and accepts responsibility before transfer. Missing outgoing release and final checks remain recorded as unavailable. Waiting indefinitely for the origin was considered and set aside when Vini authorizes recovery. Identity and reconciliation checks still apply. This is an approved requirement for future implementation.

## Confirmed review policy

Vini approved two review axes for every delivery: Spec verifies the requested outcome against observed evidence; Standards checks architecture, project rules and quality. The Main remains responsible for the final verdict. Independent review in a fresh context is selected according to risk and applies to identity, data, migration and handoff changes. The Main may review simple adjustments directly. Requiring two fresh reviewers for every delivery was considered and set aside because it adds cost and time regardless of risk. This policy is approved; its runtime enforcement remains future work.

## Confirmed complete-release coverage

Vini approved complete release after acceptance in both Codex and Claude, covering the eight bundled routines, Main and worker handoffs, recovery, reports and delivery review. Implementation and testing may start with one provider, but the complete version requires both to pass, with separate evidence for each. Gradual release by provider was considered as an alternative; this decision selects acceptance of both as the criterion for the complete version. No implementation, provider acceptance or release is claimed by recording this policy.

## Confirmed learning destination

Vini delegated the destination choice to the Main and specified the NAS. The selected base is `vini-nas/01-pessoal/05-educacao/aprendizagem-ia/`, with one directory per project and learning mission. The `left-undone-herdr/` project directory has been prepared and checked writable over SSH. This follows the NAS education guide and keeps learning documents in the personal education area. Reuse mission, lesson, exercise, reference and progress records across authorized sessions, carrying the destination through handoffs with existing access boundaries. A private space tied only to one conversation was considered and set aside in favor of continuity on the NAS.

This selects Vini's configured destination; the distributed app must not hardcode his NAS address. LU12 still owns configuration, persistence and retrieval. Preparing the directory does not implement Teach or prove multi-session acceptance.

## Subsequent Grill decisions — provider choice and existing shortcuts

Vini requires choosing Codex or Claude at handoff, including switching between providers. The proposed same-provider-only first release was rejected. The destination still requires verified account, process and conversation; choosing a provider does not prove recipient identity or authorize copying credentials. Provider/account selection details remain to be specified, and acceptance must cover cross-provider continuity as well as same-provider paths.

Vini rejected a new Método entry. The existing shortcuts remain the user entry points, and Dispatch must orchestrate selected work using the bundled Matt instructions and resources. The action catalogue remains an internal capability model. Vini subsequently requested dedicated Arquitetura, Aprender and Retrospectiva buttons alongside the existing controls; these do not introduce a Método entry. This supersedes the menu proposed in the preserved original plan. These decisions do not claim runtime implementation.

## Confirmed Planning and Dispatch split

Vini approved Planning (`P`) preparing decisions, the spec and tickets for approval, while Dispatch (`0`) orchestrates approved execution and clarifies gaps when they arise. A mature task may enter Dispatch directly without first invoking Planning. Incorporated instructions guide both existing shortcuts; provider-native planning is an implementation capability within that contract. No new Método entry is introduced. Vini subsequently specified the three dedicated buttons and automatic completion notifications recorded below; Vini subsequently approved immediate panel updates and a pending message until a busy Main can receive it, preserving work in progress.

## Confirmed dedicated buttons and notification/curator flow

Vini requested buttons named Arquitetura, Aprender and Retrospectiva alongside existing controls. This replaces the recommendation to infer those three actions only from task text. Their matching Matt instructions/resources remain bundled. Existing shortcuts are preserved; no Método entry is added.

Vini also requires immediate automatic notification of the verified Main when a plan is ready or a worker delivers, together with updating Left Undone through the curator. The state must distinguish awaiting plan approval from awaiting delivery review; notification or curator activity does not replace the Main's verdict. The future implementation must use the exact ticket/attempt/result and avoid duplicate effects. Vini approved updating the panel immediately while a busy Main continues its work, then delivering the pending message at the next verified opportunity. The panel distinguishes pending from delivered. Transport uncertainty remains visible and must not trigger automatic duplicate sends. These are approved requirements, not evidence of implemented behavior.

## Remaining product policies

The original five questions and the subsequent Grill decisions are confirmed. The [v2 spec](../specs/2026-11-23-left-undone-remaining-v2.md) consolidates the current product contract. The [revised technical plan](../plans/2026-11-23-left-undone-remaining-v2.md) and its individual tickets are ready for review; their existence does not implement behavior or create a formal verdict for older tasks.
