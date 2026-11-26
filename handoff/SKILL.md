---
name: handoff
description: Compact the current conversation into a handoff document for another agent to pick up.
argument-hint: "What will the next session be used for?"
disable-model-invocation: true
---

Write a handoff document summarising the current conversation so a fresh agent can continue the work. Save it in the ROOT of the current workspace as `scratch_handoff_<topic>_<YYYY-MM-DD>.md` (the `scratch` prefix lets `/wrap` offer to commit or delete it; never save handoffs under the OS temp directory, where they are lost between machines and invisible to wrap-up).

End the document with a short "When done" line telling the next agent to delete this handoff file (or let `/wrap` do it) once the work it describes is finished, so stale handoffs do not accumulate in the workspace.

Include a "suggested skills" section in the document, naming which skills the next agent should call the Skill tool for.

Do not duplicate content already captured in other artifacts (specs, plans, ADRs, issues, commits, diffs). Reference them by path or URL instead.

Redact any sensitive information, such as API keys, passwords, or personally identifiable information.

If the user passed arguments, treat them as a description of what the next session will focus on and tailor the doc accordingly.
