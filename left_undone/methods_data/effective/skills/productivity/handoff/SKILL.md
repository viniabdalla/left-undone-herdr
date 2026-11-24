Write a handoff document summarising the current conversation so a fresh agent can continue the work. Return the note to the verified handoff controller for its checkpoint. A note alone does not transfer responsibility.

Identify the pinned method, pending decisions, evidence and next steps. The successor synthesizes the note, asks questions and accepts through the controller.

Do not duplicate content already captured in other artifacts (specs, plans, ADRs, issues, commits, diffs). Reference them by path or URL instead.

Redact any sensitive information, such as API keys, passwords, or personally identifiable information.

If the user passed arguments, treat them as a description of what the next session will focus on and tailor the doc accordingly.
