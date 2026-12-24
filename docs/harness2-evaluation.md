# Spike: offline Harness² evaluation on kubecoder-bench

**Status:** spike complete · **Date:** 2026-12-24 · **Issue:** #1108
**Verdict: don't ship the evolved harness.** The full Propose → Probe → Compose bundle did not lift the budget model and cost 1.6–3× more per task. A **one-line "read every spec file first" guardrail** did better than the whole evolved bundle at lower cost. It is the only candidate default, and it needs a larger confirmation run before it ships.

Raw data, code and the per-task report: [`kubecoder-bench@feat/harness2-eval`](https://github.com/imran31415/kubecoder-bench/tree/feat/harness2-eval) (commit `ca900c8`). Start with `results/h2-medium-full-report.md`.

---

## TL;DR

| Held-out (10 Python tasks, unseen during evolution) | Pass | USD/task | Avg latency |
|---|---:|---:|---:|
| `deepseek-chat` (via Ante): baseline | 4/10 | $0.0132 | 28.7 s |
| `deepseek-chat`: **+ 1-line read-docs guardrail** | **7/10** | **$0.0112** | 24.1 s |
| `deepseek-chat`: + evolved Harness² bundle | 3/10 | $0.0212 | 42.1 s |
| `deepseek-reasoner`: baseline | 4/10 | $0.0210 | 22.2 s |
| `deepseek-reasoner`: + 1-line read-docs | 6/10 | $0.0244 | 26.0 s |
| `deepseek-reasoner`: + evolved Harness² bundle | 7/10 | $0.0404 | 34.3 s |
| Frontier (`agy`): baseline | 10/10 | subscription | 105.0 s |
| Frontier (`agy`): + evolved Harness² bundle | 10/10 | subscription | 138.4 s |
| Claude default (historical full-suite run, same tasks) | 8/10 | — | — |

Offline evolution (answer-free, never sees hidden tests): **658 s, $0.48** over 6 dev tasks, using `deepseek-reasoner` as the editor and `deepseek-chat` as the frozen executor.

**Caveat on the numbers:** n=10, one run per config. The best result, 4/10 → 7/10, has a one-sided Fisher p ≈ 0.19. Treat every delta here as a direction, not a significant result.

---

## Answers to the three spike questions

### 1. Cost/quality frontier: does an evolved harness lift cheap models?

**Not for the executor it was evolved for.** `deepseek-chat` with the evolved bundle went **4 → 3** on held-out and **2 → 1** on dev. Each task used 2–3.4× the input tokens: the model spent its budget following verification rituals instead of solving the task.

**A cheap, targeted intervention did lift it.** One guardrail line, *"read every doc/spec file, including addenda, before editing"*, took held-out from 40% to 70% and made each task cheaper. Three of the four tasks it gained (`pov`, `sgf-parsing`, `wordy`) ship a secondary spec file (`.docs/instructions.append.md` / `hints.md`), so the mechanism is plausible. That closes about three quarters of the gap to the Claude 80% held-out figure. It also matches the reasoner + evolved bundle score (7/10) at 28% of that config's cost.

**The evolved bundle did help the stronger cheap model.** `deepseek-reasoner` went 4 → 7, though the 1-line guardrail alone got it to 6 at 60% of the cost. The value of a heavy harness seems to depend on whether the executor can follow it. The weakest model was the one it was evolved for, and it got worse.

**Frontier is saturated.** `agy` scored 10/10 both ways. The bundle added +32% latency and +55% output tokens and gave nothing back.

### 2. Generalization vs. overfitting

The failure mode was not classic overfitting. The bundle **regressed `variable-length-quantity`, the dev task its `example-table-checks` skill was distilled from**, so it did not transfer even to its own source. On held-out tasks the budget model gained one task (`sgf-parsing`) and lost two (`connect`, `poker`). Answer-free evolution had nothing that told it to keep the harness small, and the composer kept adding guidance. Its own experience library even recorded *"keep the existing harness unchanged unless an edit shows a concrete correctness improvement"*, and it still grew from 0 to about 7.6 KB of guidance and skills.

Cross-language transfer was **not measured**. A `go_transfer` split is defined in `harness/splits.json` but was not run.

### 3. Upstreamable defaults for kube-coder

| Candidate | Evidence | Recommendation |
|---|---|---|
| "Read every referenced doc/spec file (incl. addenda) before editing, not just the first one named" | Only intervention that lifted both cheap models (+3, +2 held-out); no extra cost | **Candidate default.** Confirm with a ≥30-task, multi-seed held-out run, then fold a general version into the default agent prompt |
| "Only claim a check passed if an executed script asserted it" | Appeared in every composed harness; no measured lift | Already covered by the CLAUDE.md working protocol (verify each requirement, `report_outcome`). Nothing new to ship |
| `example-table-checks` / `sequence-fixtures` skills, long guardrails | Regressed the target executor; 2–3× tokens | **Do not ship** |
| Running Harness²-style evolution per workspace | $0.48 + 11 min per 6 tasks, net-negative here | Out of scope (spike non-goal) and not justified by these results |

---

## Method

- **Bench:** `kubecoder-bench` Aider-polyglot Python tasks, single attempt, hidden tests scored after the agent exits, parallel isolated workspaces.
- **Splits:** 6 dev tasks (`dot-dsl, tree-building, forth, grep, bowling, variable-length-quantity`) and 10 held-out (`phone-number, sgf-parsing, book-store, connect, dominoes, poker, pov, rest-api, two-bucket, wordy`). The sets do not overlap. This `h2-medium` subset was passed on the CLI; it is not the larger `python_full` split in `splits.json`.
- **Evolution:** `harness/harness2_eval.py`, `ANSWER_FREE` mode. For each dev task the editor proposes harness variants, probes them with executor rollouts (traces only, no hidden-test results), composes a winner and appends to `experience_library.md`. The harness is injected as files via `bench.py --harness-dir`.
- **Ablation:** a single-line `guardrails.md` (`results/harness2_runs/ablation_read_docs/`), hand-written. It is **not** the output of evolution.
- **Cost:** token counts from backend telemetry, priced by `bench.py`'s USD estimator at DeepSeek list prices. `agy` runs on a subscription, so no per-task USD.

## Limitations

- Small n and one seed per config. Several tasks flip between runs without any harness change (`two-bucket` failed under the 1-line ablation and passed on both other configs).
- Python only. No Go/cross-language data.
- Only DeepSeek models were tested as cheap executors. Haiku/Flash-class models (named in the issue) were not.
- The Claude row comes from the earlier full-suite run (27/34, 79.4%) and was not re-run with these runs.
- The editor was `deepseek-reasoner`. A stronger editor might evolve a leaner harness; that is untested.

## What would change the answer

- The 1-line guardrail holds up at n ≥ 30 held-out with 3 seeds and on the Go split → ship a general version as a default.
- A frontier-editor evolution with a hard size budget on the harness lifts `deepseek-chat` on held-out tasks → revisit evolved skills.
- A budget executor with stronger instruction-following (e.g. Haiku-class) gains from the full bundle the way `deepseek-reasoner` did → consider per-model harness profiles.

## Reproduce

```bash
git clone -b feat/harness2-eval https://github.com/imran31415/kubecoder-bench && cd kubecoder-bench
./setup.sh                                   # pinned polyglot dataset
python3 -m unittest discover harness         # 5 tests
python3 harness/harness2_eval.py --help      # --phase evolve | eval-budget | eval-frontier | all
python3 harness/make_report.py --help        # rebuild the report from results/*.json
```
