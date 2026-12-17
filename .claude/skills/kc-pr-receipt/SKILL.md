---
name: kc-pr-receipt
description: Generate the KubeCoder receipt for the commit you are about to ship — the exact commit, the project checks the server ran, whether any test was weakened, and whether your claim matches your activity trace — as a short block for the top of the PR body. Use right before kc-ship-pr opens or updates a PR, whenever someone asks to "prove the checks ran", or after any new commit on a branch that already has a receipt.
user-invocable: true
allowed-tools: Bash, Read
argument-hint: "[--requirements file.json] (default: this Build, HEAD of the current checkout)"
---

# kc-pr-receipt — evidence, not trust

A reviewer should be able to approve an AI-written PR from five lines of fact
instead of re-checking the agent's summary against the diff. The receipt is
those five lines. Every value comes from the KubeCoder server, which already
ran the checks and audited the diff for this Build. You paste it; you never
write it.

```
### KubeCoder receipt
**Commit** `a1b2c3d` · generated 2026-12-18 10:00 UTC
**Checks** (run by KubeCoder) · ✅ server-tests 3m 41s · ✅ shell-syntax 2s · ⚠ helm-lint (optional) failed
**Test integrity** · ✅ no tests weakened
**Claims vs activity** · ✅ verified (autonomous_verified_success)
```

A hidden `kc-receipt-json` comment under it carries the raw data (sha, each
check's exit code, duration and output hash, the audit findings, the outcome
label) so a tool can read it later.

## Do this when invoked

Commit everything first. The receipt describes exactly one commit and refuses
a dirty tree. Then:

```bash
python3 "$CLAUDE_SKILL_DIR/receipt.py" --out /tmp/kc-receipt.md
echo "exit=$?"
```

The receipt is printed to stdout and saved to `/tmp/kc-receipt.md` for
`kc-ship-pr`. Progress goes to stderr, one line per server call.

| Exit | Meaning | What you do |
|---|---|---|
| `0` | receipt written | paste `/tmp/kc-receipt.md` at the **top** of the PR body |
| `2` | stale: HEAD moved while it ran | run the command again |
| `3` | uncommitted changes | `git add` / `git commit`, then run again |
| `4` | receipt written **and** a test was weakened | **stop and ask the human** before opening the PR; show them the ⚠ line. For this trial it is a warning, not a block. If they agree, ship the receipt unchanged |
| `5` | not a git checkout | `cd` into the repo (or pass `--repo PATH`) |

Pass `--requirements file.json` (`[{"text": "...", "status": "met", "evidence": ["pytest tests/x_test.py"]}]`)
if you kept a requirements list for `report_outcome`; the receipt reports the
outcome for you, so you do not call `report_outcome` separately afterwards
with fewer details.

## Rules

1. **Never edit the receipt.** Not a word, not an emoji. Paste the file as
   generated. The commit id makes any mismatch with the PR head visible.
2. **A new commit makes it stale.** Any commit after the receipt means running
   the skill again before pushing. `kc-ship-pr` replaces the old block between
   the `<!-- kc-receipt:start -->` / `<!-- kc-receipt:end -->` markers.
3. **A failed call stays in the text.** If the server was unreachable, a line
   reads `not run (server unreachable at 127.0.0.1:6080)`. Leave it. Do not
   run the checks yourself and type the result in; that is exactly what the
   receipt exists to prevent.
4. **Test weakening is a conversation, not a fix.** Removing the skip or
   restoring the assertion to make the line green is fine *if the human asked
   for that*; silently doing it is not.

## What it reads (so a server change is a one-line fix)

| Step | Call | Fields used |
|---|---|---|
| Checks | `POST /api/claude/tasks/$KC_TASK_ID/checks/run` | `state`, `source`, `revision`, `results[].{name,kind,required,status,exit_code,duration_ms,timed_out,tail}` |
| Test integrity | `GET /api/claude/tasks/$KC_TASK_ID/worktree?fresh=1` | `entropy_audit.{test_weakening,unsafe,acknowledged,max_severity,scores,fingerprint,findings[]}` |
| Claims | `POST /api/claude/tasks/$KC_TASK_ID/outcome` with `claim=done` and the check **names** from step 1 | `outcome.{label,ok,reasons[],verified_checks[]}` |

Order matters: the worktree call persists the audit on the task before the
outcome call evaluates it. Auth is the bearer token in
`$KC_WORKSPACE_HOME/.claude-tasks/.api-token` (default `/home/dev`), the same
file the `dashboard` MCP server reads. The server runs all checks inside one
request, so the helper waits up to `--timeout` (1500 s) per call rather than
the MCP client's 30 s.

## Outside a Build

With no `KC_TASK_ID` (a plain terminal) there is no Build to ask about, so the
helper runs `check_registry` and `entropy_audit` directly against the checkout
(from `/tmp/browser` in a pod, or `charts/workspace` in a kube-coder clone).
The Checks and Test integrity lines are real; the Claims line says
`not available outside a Build`, because there is no activity trace to compare
against. Say so in the PR if you ship a receipt made this way.

## See also

- **kc-ship-pr** runs this as its step 2b and puts the file at the top of the PR body.
- **kc-scope-pr** → **kc-preflight** → **kc-pr-receipt** → **kc-ship-pr** is the order.
- `docs/pr-receipt.md` explains the lines to a reviewer.
