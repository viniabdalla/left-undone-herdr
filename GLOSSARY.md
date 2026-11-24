# Left Undone

Left Undone keeps the open tasks of one agent conversation beside it, and lets a human send them back to that conversation or hand them to fresh workers.

## Language

### People and roles

**CEO**:
The human who decides product, money, access and priorities. Agents bring the CEO decisions, not open questions.
_Avoid_: user, owner, boss, client

**Main**:
The agent conversation a panel is bound to: the one that receives what the panel sends.
_Avoid_: parent, linked agent, main session, source conversation

**Orchestrator**:
The role the Main plays when it plans, briefs, dispatches and reviews tickets instead of implementing them.
_Avoid_: coordinator, manager, lead

**Worker**:
A fresh agent conversation that carries out one ticket under the Main's coordination and reports back. Its provider and account belong to its verified assignment.
_Avoid_: sub-agent, child, helper, dispatched session

### Panel

**Panel**:
The Left Undone view beside a conversation that lists its open tasks.
_Avoid_: sidebar, widget, pane (a pane is Herdr's, not ours)

**Binding**:
The verified link between one panel and exactly one conversation (agent, account and conversation). It alone decides who receives what the panel sends.
_Avoid_: target, attachment, focused pane, current session

### Work

**Task**:
An open item in a panel's list: something promised, requested or left undone in a conversation. A ticket is a task briefed for one worker.
_Avoid_: todo, item, promise, issue

**Ticket**:
A task briefed for exactly one worker: what to build, what blocks it, its acceptance criteria and what not to touch, sized to one fresh context.
_Avoid_: issue, job, brief (the brief is the text that carries a ticket)

**Dispatch**:
Handing one or more tickets to a new worker.
_Avoid_: launch, spawn, delegation

**Verdict**:
The Main's Done or Not done judgement on a worker's report, with a short reason grounded in evidence.
_Avoid_: review result, approval, status

**Handoff (H)**:
Passing the Main's work and responsibility to a verified successor conversation that accepts them, after which the panel is bound to the successor. The CEO can choose Codex or Claude as the destination provider.
_Avoid_: renewal, restart, reset, new session

**Method action**:
An entry point into one orchestration routine, chosen to fit the conversation's current goal and artifacts.
_Avoid_: slash command, mandatory stage

**Responsibility**:
The authority and obligation to carry work forward. The Main is responsible for the assigned conversation work, and a worker is responsible for its accepted ticket.

**Checkpoint**:
A recorded point in the work that a successor uses to understand progress, pending actions and evidence.

**Attempt**:
One worker's stint of responsibility for a ticket. The same ticket can have successive attempts.

**Worker handoff**:
Passing the same ticket to a fresh worker who accepts responsibility for the next attempt.
_Avoid_: new ticket, rerun

**Worker report**:
The worker's account of an attempt's outcome and evidence, submitted for the Main's review.
_Avoid_: verdict, approval
