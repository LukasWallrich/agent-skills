---
name: council
description: Trigger this if the user says 'council'.
---

# Council

Before an audit, address outstanding PR comments, fix known issues, and run
relevant checks. Give council the updated implementation; do not defer known
fixes until reviews return. If the user wants to discard the implementation
and explore new ideas, skip fixes to code being replaced.

Bring in these three reviewers, each through its own CLI, at high effort:

- **GPT Sol 6.1:** `gpt-6.1-sol` through `codex exec`.
- **Claude Opus 5.5:** `claude-opus-5-5` through `claude --print`.
- **Antigravity Argon:** `Gemini 4 Argon (High)` through `agy --print`.

Use this roster exactly unless the user explicitly changes it. Verify the
Argon display name with `agy models`. Never use OpenCode or OpenRouter for
any member, and never run Sol or Opus through Antigravity. These are direct
CLI runs even in T3: do not use `delegate_task`, native harness subagents,
or top-level threads as an alternative transport. If a required CLI or model
is unavailable, report the blocker rather than substituting.

## Run the CLI reviewers

Create a unique scratch directory outside the reviewed repository for each
round. Set `repo` to the repository's absolute path and `scratch_round` to
that directory. Prepare separate `sol-prompt.txt`, `opus-prompt.txt`, and
`argon-prompt.txt` files with the same request, scope, relevant evidence,
checks, and absolute input paths. Each run has no conversation history.
For code reviews, include the base SHA, scoped diff, relevant untracked
files, and enough surrounding code to assess callers. Ask for concrete
findings with file locations, evidence, severity, and an explicit verdict.
Tell each reviewer not to edit, run other reviewers, or post externally.

Run these three commands in parallel using the harness's supported
background/session mechanism, with the working directory set to `repo`.
Retain all process handles and use distinct files for each reviewer:

```bash
codex exec --ignore-user-config --sandbox read-only \
  --model gpt-6.1-sol -c 'model_reasoning_effort="high"' \
  -c 'approval_policy="never"' --cd "$repo" --json \
  --output-last-message "$scratch_round/sol.txt" - \
  < "$scratch_round/sol-prompt.txt" \
  > "$scratch_round/sol.jsonl" 2> "$scratch_round/sol.err"

claude --print --model claude-opus-5-5 --effort high \
  --restricted --tools "Read,Glob,Grep" --allowedTools "Read,Glob,Grep" \
  --permission-mode dontAsk --permission-prompts none \
  --strict-mcp-config --no-chrome --disable-slash-commands \
  --no-session-persistence --output-format json \
  --add-dir "$repo" --add-dir "$scratch_round" \
  < "$scratch_round/opus-prompt.txt" \
  > "$scratch_round/opus.json" 2> "$scratch_round/opus.err"

agy --print "$(cat "$scratch_round/argon-prompt.txt")" \
  --model "Gemini 4 Argon (High)" --effort high --sandbox \
  --disable-slash-commands --add-dir "$repo" --add-dir "$scratch_round" \
  --print-timeout 10m \
  > "$scratch_round/argon.txt" 2> "$scratch_round/argon.err"
```

For Argon, append: "Put your whole result in your reply; do not create files
or run commands. End with your answer under a heading `## Answer`." Its
sandbox denies commands and writes; a denied tool may discard the answer
despite exit code 0. Supply the diff in its prompt so it need not run Git.

Do not edit reviewed files while the reviewers run. Wait for all processes
and read their answers before reporting. An empty answer, timeout, model
mismatch, or failed/denied necessary tool call is not approval. Inspect
`sol.txt` and its JSONL events; for Opus, inspect `result`, `is_error`,
`permission_denials`, and `modelUsage` in `opus.json`; for Argon, reject error
or "no output produced" responses. Stop a failed process before retrying;
do not duplicate active work. Report the selected model and effort, and
distinguish returned model identity from the requested setting when the CLI
does not expose it.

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
| GPT Sol 6.1 (Codex CLI) | 8/10 | 10/10 |
| Claude Opus 5.5 (Claude CLI) | 7/10 | 9/10 |
| Gemini 4 Argon High (Antigravity CLI) | 7/10 | 9/10 |
```

If a delegate gives no score, write `no score`. Do not invent one.
If the PR is open, edit the description. Do not post a comment for this.
If there is no PR, put the same results in the final reply only.

Verify findings yourself. If you agree, make the smallest relevant changes
and request a fresh CLI review after behavior changes. Send each new round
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
