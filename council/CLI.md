# Council through the CLIs

For sessions without T3's `delegate_task`, or when the user asks for CLI runs.
The roster, the provider rules, and everything outside "Run the reviewers" in
[`SKILL.md`](SKILL.md) still apply. The models are `gpt-6.3-astra` through
`codex exec`, `claude-opus-5-6` through `claude --print`, and
`Gemini Neon (High)` through `agy --print`. Verify the Neon display name with
`agy models`.

Create a unique scratch directory outside the reviewed repository for each
round. Set `repo` to the repository's absolute path and `scratch_round` to
that directory. Prepare separate `astra-prompt.txt`, `opus-prompt.txt`, and
`neon-prompt.txt` files with the same request, scope, relevant evidence,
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
  --model gpt-6.3-astra -c 'model_reasoning_effort="high"' \
  -c 'approval_policy="never"' --cd "$repo" --json \
  --output-last-message "$scratch_round/astra.txt" - \
  < "$scratch_round/astra-prompt.txt" \
  > "$scratch_round/astra.jsonl" 2> "$scratch_round/astra.err"

claude --print --model claude-opus-5-6 --effort high \
  --restricted --tools "Read,Glob,Grep" --allowedTools "Read,Glob,Grep" \
  --permission-mode dontAsk --permission-prompts none \
  --strict-mcp-config --no-chrome --disable-slash-commands \
  --no-session-persistence --output-format json \
  --add-dir "$repo" --add-dir "$scratch_round" \
  < "$scratch_round/opus-prompt.txt" \
  > "$scratch_round/opus.json" 2> "$scratch_round/opus.err"

agy --print "$(cat "$scratch_round/neon-prompt.txt")" \
  --model "Gemini Neon (High)" --sandbox \
  --disable-slash-commands --add-dir "$repo" --add-dir "$scratch_round" \
  --print-timeout 10m \
  > "$scratch_round/neon.txt" 2> "$scratch_round/neon.err"
```

If `repo` is not a Git repository, such as a manuscript folder, add
`--skip-git-repo-check` to the Codex command; it refuses to start otherwise.

For Neon, the effort level is part of the model name; `agy` rejects a separate
`--effort`. Append to its prompt: "Put your whole result in your reply; do not
create files or run commands. End with your answer under a heading
`## Answer`." Its sandbox denies commands and writes; a denied tool may discard
the answer despite exit code 0. Supply the diff in its prompt so it need not
run Git.

Do not edit reviewed files while the reviewers run. Wait for all processes
and read their answers before reporting. An empty answer, timeout, model
mismatch, or failed/denied necessary tool call is not approval. Inspect
`astra.txt` and its JSONL events; for Opus, inspect `result`, `is_error`,
`permission_denials`, and `modelUsage` in `opus.json`; for Neon, reject error
or "no output produced" responses. Stop a failed process before retrying;
do not duplicate active work. Report the selected model and effort, and
distinguish returned model identity from the requested setting when the CLI
does not expose it.
