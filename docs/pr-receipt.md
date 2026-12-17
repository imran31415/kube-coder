# PR receipt

Every pull request an agent opens from a KubeCoder workspace starts with a
short block called the **receipt**. It lets a reviewer approve from evidence
instead of from the agent's own summary.

```
### KubeCoder receipt
**Commit** `a1b2c3d` · generated 2026-12-18 10:00 UTC
**Checks** (run by KubeCoder) · ✅ server-tests 3m 41s · ✅ shell-syntax 2s · ⚠ helm-lint (optional) failed
**Test integrity** · ✅ no tests weakened
**Claims vs activity** · ✅ verified (autonomous_verified_success)
```

## Reading it

| Line | What it answers | Where the value comes from |
|---|---|---|
| **Commit** | Which exact commit this receipt describes. If the PR head is a different commit, the receipt is stale and says nothing about what you are reviewing. | `git rev-parse HEAD` when the receipt was made |
| **Checks** | Which project checks passed, failed or timed out, as run by the KubeCoder **server** in the Build's worktree, not by the agent. A timed-out check is never a pass. `(optional)` checks do not block. | `.kc/checks.yaml` (or the project's confirmed checks) run through `POST /api/claude/tasks/{id}/checks/run` |
| **Test integrity** | Whether the change deleted a test file, added a skip, or removed assertions to go green. | The entropy audit, `GET /api/claude/tasks/{id}/worktree?fresh=1` |
| **Claims vs activity** | Whether the agent's "done, checks pass" claim matches its activity trace: the same checks, run **after** its last edit, with exit 0. | `POST /api/claude/tasks/{id}/outcome`, evaluated by the server |

Icons: ✅ fine · ⚠ look at this before merging · ❌ a required check failed.

A line that reads `not run (…)` or `not checked (…)` means the server could
not provide that value. The reason is in the brackets. The agent is not
allowed to fill it in by hand.

Below the visible lines, an HTML comment `kc-receipt-json` holds the raw data
(full sha, each check's exit code, duration and output hash, the audit findings
and the outcome label) for tools.

## How it gets there

The `kc-pr-receipt` skill (`.claude/skills/kc-pr-receipt/`) asks the server
for the three values on the final commit and prints the block; `kc-ship-pr`
pastes it at the top of the PR body. Rules the skill enforces:

- it refuses a dirty tree and refuses to finish if HEAD moves while it runs;
- any new commit means a new receipt;
- the receipt is never edited after generation;
- when a test was weakened, the agent must stop and ask a human before the PR
  is opened (a warning, not a block, during the trial).

Outside a Build (a plain terminal) the Checks and Test integrity lines are
computed locally with the same code the server uses, and the Claims line reads
`not available outside a Build`.

## Known limit and the next step

In skill form the agent pastes the text, so it could in theory be altered. The
data still comes from the server and the commit id makes a mismatch with the
PR head visible. The follow-up moves receipt generation into the Factory's PR
delivery (`deliver_pr`), so the server attaches it directly and the Review
card can refuse merge when the PR head differs from the receipt's commit.
