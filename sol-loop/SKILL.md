---
name: sol-loop
description: Use when the user says "sol loop".
---

# sol-loop

This is a workflow for making your code changes more correct before (or
sometimes after) filing a pull request. tl;dr - use OpenAI's GPT Sol to review
your code in a loop.

Make the most minimal possible changes to appease the Sol reviewers. Be careful
of scope creep and don't be scared to push back.

## Budget

- Default: 3 rounds total. Round 1 is full. Later rounds check only
  changed code and open findings.
- Extend to 5 only for security, permissions, auth, data loss, or
  state/concurrency, while a blocker or should stays open with evidence. Or when
  the user asks.
- Stop early if a round returns only nits. Declined nits and comment,
  doc, or format-only fixes need no new round.
- One reviewer only. Sol must not start subagents or reviewers.
- Keep a ledger: id, severity, outcome, usage if returned. Never guess it.

## 1. Scope

Run `git status --short`. Do not stash, discard, or include unrelated
changes. Limit review to the change paths if they separate cleanly.
Otherwise stop and ask.

Find the base after `git fetch origin`:

- PR: `gh pr view <n> --json baseRefName,headRefOid`. Check out the branch
  only if clean. Confirm `HEAD` is the PR head, or ahead only by this
  change. Base: `git merge-base HEAD origin/<baseRefName>`.
- Local: `git merge-base HEAD origin/<default-branch>`. No remote: a base
  the user names, or `HEAD` for uncommitted changes only.

The change is base to working tree in those paths, with untracked files.
Use one diff command all rounds. State intent and out-of-scope in 1-2
sentences. Run covering checks. Do not send code this change breaks. Note
missing or pre-failing checks in the brief.

## 2. Start Sol

Use **GPT Sol 6.1 (`gpt-6.1-sol`) through the Codex CLI only**, at high
reasoning effort. This applies in T3 too. Do not route the reviewer through
OpenCode, OpenRouter, T3 `delegate_task`, another provider's CLI, or native
harness subagents. If the CLI or model is unavailable, report the blocker;
do not substitute a model or route.

Create a unique scratch directory outside the reviewed repository for each
round. Set `repo` to the repository's absolute path and `scratch_round` to
that directory. Write the complete brief to `sol-prompt.txt` there, then run:

```bash
codex exec --ignore-user-config --sandbox read-only \
  --model gpt-6.1-sol -c 'model_reasoning_effort="high"' \
  -c 'approval_policy="never"' --cd "$repo" --json \
  --output-last-message "$scratch_round/sol.txt" - \
  < "$scratch_round/sol-prompt.txt" \
  > "$scratch_round/sol.jsonl" 2> "$scratch_round/sol.err"
```

Use the harness's supported background/session mechanism and retain its
process handle. Read `sol.txt` for the answer and the logs for failures or
reported model identity. `--ignore-user-config` removes user-configured
plugins and MCP connections; the review needs only local read access.

Do not edit scoped files while review runs. Wait for completion using the
retained handle or native completion notice; do not start a second reviewer.
A nonzero exit, empty answer, error/turn.failed event, or timeout is not
approval. On failure, stop the process and verify it exited before retrying
with the ledger. Honor the user's cumulative spending limit across rounds.

Round 1 brief (each CLI run gets no conversation history):

```
Review only. Do not edit, commit, push, comment on PRs, or start subagents.
Repo: <abs path> Base: <sha> Intent: <intent> Out of scope: <scope> Checks: <results>
See: git diff <base> [-- <paths>]; git status --short (read untracked).
Read surrounding code. Find bugs, broken callers, mismatch with intent.
Skip style unless it hides a bug. Hold to the smallest change. Flag code,
tests, or guards the intent does not need. Other paths, rare cases, small
perf, extra compat: nits unless they affect the intended result, data
integrity, security, or reproducibility.
blocker = intended case wrong. should = real bug callers will hit, in intent. nit = rest.
Reply:
VERDICT: APPROVE or CHANGES
S1 [blocker|should|nit] <file>:<line> <claim>. Fix: <suggestion> (stable ids)
```

## 3. Answer findings

Check each finding and severity yourself. Another path, rare case, or
small cost is normally a nit; assess its actual impact on the intended
result, data integrity, security, and reproducibility before downgrading it.

- Agree: smallest fix. Prefer delete or narrow over new lock, cache,
  helper, or option. Fix the case that happened. Add one focused test
  that fails without the fix, if intent needs it.
- Disagree: say why, with evidence (file:line, test, output).
- Out of scope or nit: decline in one line. List as follow-up.

Update the ledger. Re-run checks and `git diff --shortstat <base>`. If
review grew the diff, cut first. Do not agree just to end the loop.

## 4. Next round

Start one only if budget remains and a blocker or should is open, behavior code
changed, or approval does not cover the current behavior diff. Start a fresh
Codex CLI run with the same pinned model and flags. Send the round 1 brief,
the ledger (`fixed:` / `disagree:` / `declined:` + evidence), the same base
diff, and the change since last round. Tell Sol: open ids and changed code only.
Mark each old id `resolved` or `still open: <reason>`.

## 5. Stop and ship

Agreed: APPROVE on the current behavior diff, no blocker or should open,
no concern of your own. Stuck: an item stays disputed after two replies,
or budget ends. Show both sides in 2-3 lines each. The user decides.
Budget end is not approval.

Do not push during the loop. Push after agreement only if the user asked
to push, ship, or update the PR. If you push to a PR, add above the model
blurb:

`Reviewed with sol-loop: <N> rounds with <model>. Sol verdict: approved`.

Add `on <effort>` only if verified.

Report: rounds, model, what Sol changed, diff size before/after, fixed and
declined findings with reasons, usage if exposed (else say not), pushed or not.
