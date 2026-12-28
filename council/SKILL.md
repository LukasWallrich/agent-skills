---
name: council
description: Trigger this if the user says 'council'.
---

# Council

Before an audit, address outstanding PR comments, fix known issues, and run
relevant checks. Give council the updated implementation; do not defer known
fixes until reviews return. If the user wants to discard the implementation
and explore new ideas, skip fixes to code being replaced.

Bring in these three reviewers at high effort. In T3, run each as a T3
delegate, so the user can see it in the thread:

| Reviewer | `providerInstanceId` | `model` | `options` |
| --- | --- | --- | --- |
| GPT Astra 6.3 | `codex` | `gpt-6.3-astra` | `reasoningEffort: high` |
| Claude Opus 5.6 | `claudeAgent` | `claude-opus-5-6` | `effort: high` |
| Gemini Neon | `antigravity` | `gemini-4-neon` | `thought_level: high` |

Use this roster exactly unless the user explicitly changes it. Each model runs
only through the provider listed: never OpenCode or OpenRouter for any member,
and never Astra or Opus through Antigravity. If a provider or model is
unavailable, report the blocker rather than substituting.

Without `delegate_task` (outside T3), or when the user asks for CLI runs, use
[`CLI.md`](CLI.md) for this step instead.

## Run the reviewers

1. Call `orchestrator_capabilities` once per thread and check the three rows
   above against it.
2. Create a new review folder for the round, outside the reviewed repository.
   Put one prompt file in it with the request, scope, relevant evidence, checks,
   and absolute input paths. Delegates have no conversation history. For code
   reviews, include the base SHA, scoped diff, relevant untracked files, and
   enough surrounding code to assess callers. Ask for concrete findings with
   file locations, evidence, severity, and an explicit verdict.
3. Send three `delegate_task` calls in one message, with `role: "review"`, the
   `target` from the table, a title naming the round and reviewer, and the same
   `task`: read the prompt file, follow it, and put the full review in the final
   reply.
4. Give the user the three `link` values, then end your turn or do unrelated
   work. Each completion wakes the thread.

Delegates have full access, so the task text is what keeps a review read-only
and independent. State in it: change no files outside a new directory under
`/tmp`, post nothing externally, start no other agents, and read only the review
folder, the reviewed repository, and public sources, not other threads. Put
prior findings they need in the prompt file. If the user wants reviewers kept unaware of something, such as
earlier scores, leave it out of both the prompt and the review folder.

Leave the reviewed files unchanged until all three reviews are in. An empty
answer, timeout, model mismatch, or failed necessary tool call is not approval.
Stop a failed delegate with `task_cancel` before retrying. Report the requested
model and effort, and the `executedModel` when T3 returns one. Start new
delegates for each round.

## Integrate the findings

Give each delegate the request and relevant context. For review or feedback,
keep their work read-only. Collect their responses and summarize the useful
findings, disagreements, and recommended next steps.

For a code review, ask each delegate for a score out of 10.
Count each full review pass as one round.
A fresh review after fixes starts a new round.

If the work ends in a pull request, put the results in the PR description.
Put this section before the model and harness line at the end:

```markdown
## Council review

Rounds: 2

| Delegate | Round 1 | Round 2 |
| --- | --- | --- |
| GPT Astra 6.3 (Codex) | 8/10 | 10/10 |
| Claude Opus 5.6 (Claude) | 7/10 | 9/10 |
| Gemini Neon High (Antigravity) | 7/10 | 9/10 |
```

If a delegate gives no score, write `no score`. Do not invent one.
If the PR is open, edit the description. Do not post a comment for this.
If there is no PR, put the same results in the final reply only.

Verify findings yourself. If you agree, make the smallest relevant changes
and request a fresh review after behavior changes. Send each new round
the original brief, all prior findings, responses, and unresolved objections;
ask it to focus on changed code and open findings. Model scores and agreement
do not replace direct checks of correctness.

Default to at most three rounds unless the user asks for more. Stop early
when only nits remain. Honor the user's cumulative spending limit across
all three members, rounds, and retries; estimate metered use before running.
At the limit or a persistent substantive disagreement, report both sides
and what remains unresolved. A round limit is not approval.

Do not let repeated reviews result in scope creep. It is your job to fight to
keep scope limited.
