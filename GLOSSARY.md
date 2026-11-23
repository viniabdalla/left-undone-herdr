# Left Undone

Left Undone keeps the open tasks of one agent conversation beside it, and lets a human send them back to that conversation or hand them to fresh workers.

## Language

### People and roles

**CEO**:
The human who decides product, money, access and priorities. Agents bring the CEO decisions, not open questions.
_Avoid_: user, owner, boss, client

**Main**:
The agent conversation a panel is bound to: the one that receives what the panel sends and that hands tickets out to workers.
_Avoid_: parent, linked agent, main session, source conversation

**Orchestrator**:
The role the Main plays when it plans, briefs, dispatches and reviews tickets instead of implementing them.
_Avoid_: coordinator, manager, lead

**Worker**:
A fresh agent conversation, on the same agent and account as the Main, that carries out one ticket and reports back.
_Avoid_: sub-agent, child, helper, dispatched session

### Panel

**Panel**:
The Left Undone view beside a conversation that lists its open tasks; it is where the human selects, sends, dispatches and hands off.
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
Handing one or more tickets to a new worker, and the record of that hand-over until the worker reports. Separate gives each ticket its own worker; Together gives them all to one.
_Avoid_: launch, spawn, delegation

**Verdict**:
The Main's Done or Not done judgement on a worker's report, with a short reason grounded in evidence.
_Avoid_: review result, approval, status

**Handoff (H)**:
Moving a Main's work into a new conversation of the same agent and account, after which the panel is bound to the successor.
_Avoid_: renewal, restart, reset, new session
