# Targeted intelligence recovery

Starting main was `7aca2e762d96018ea5f76a3590f5ea2234b7be10`. Three concurrent top-level GPT-6.3 Astra agents ran at xhigh for forecasting, causal methods and independent grading. They resumed from checkpoints after interruption. The grader and coordinator shared a Windows workspace. This provides procedural separation only. The [independent report](grade.md) explains the freeze timing, matched comparisons, resource costs and uncertainty. Historical private rosters remain unavailable.

## What qualified

* **Temporal hypotheses, offline only.** [Continuous profiling of disturbance memory](causal.md) reduced false lagged edges from seven to one on the independent 36-system challenge. Exact graphs improved from 29 to 34, with two calibration fallbacks counted in both arms. No causal certificate was issued.
* **Effect-only measurements, offline only.** On 48 systems, 62 readings preserved the exact same effect alternatives as 88 readings, including 31 uniquely correct effects. Retain the original policy for jointly estimating origins and exposure. The [full scorecard](grade_causal.json) records the losses in those endpoints.
* **Rejected methods.** Neither the alternative source planner nor the [drive predictor](forecast.md) beat the strongest matched reference on its primary endpoint. Their code remains local. No deployment, execution authority, UI, API or safety defaults changed.

## Independent construction check

After the grader's first comparison, the coordinator froze a different 72-system construction and held both temporal solvers unchanged. The [aggregate receipt](temporal_stress.json) covers all cases. Compare new seeds with `python -m scripts.target_recovery_temporal_check SEED`. The original seed and individual answers remain private. The published generator and grader match the original function syntax trees, and the original observation hash was reproduced.

| Exact graph per 12 cases | Prior joint fit | Profiled fit |
|---|---:|---:|
| No cross-service paths | 10 | 11 |
| Separate state and disturbance memory | 9 | 10 |
| Real neighboring delays | 7 | 12 |
| Feedback | 11 | 12 |
| Missing records | 9 | 10 |
| Weak signal | 10 | 9 |
| Total | 56 | 64 |

Nine gains and one loss give a paired 95% bootstrap interval of +2.78 to +19.44 percentage points and an exact two-sided sign p-value of 0.0215. Edge precision rose from 90.45% to 95.95%, recall held at 98.61% and F1 rose from 94.35% to 97.26%. CPU cost rose from 45.50 to 86.45 seconds. The construction assumes a linear Gaussian system with calibrated replicates and noninformative missingness. The weaker low-signal result and added cost preclude a general default.

## Why forecast recall stayed low

The [source audit](signal_audit.json) reconciled all 6,101,766 training rows with independent daily projections. For September, two independent implementations agreed on 101 first failures. Twenty had no preceding observation in the panel and 17 had only older observations. At most 64 were reachable under the three-day protocol. The survival baseline missed 48 below the observed daily issue cutoff. The exact candidate also missed 48 below that cutoff and three that met it during cooldown. These are diagnoses at the realized cutoff, without reranking or changing the budget.

Across 5,162,345 origins, 103 immediate SMART188 changes disappeared under float32 rounding. No eligible target failure had such an erased change anywhere in its available contiguous 14-day feature history. Refitting can still change predictions elsewhere. Independent order-statistic selection reproduced the complete [three warning ledgers](grade_forecast.json) at 2,575 issues each. Exact sensor parsing stays intact.

## Verification

The existing Windows default suite recorded 5,343 passes, two platform skips and 15 failures. All 15 passed on native recheck after correcting historical source binding and a test SQLite handle, allowing native filesystem checks and isolating scikit-learn 1.8.0 for the historical optimizer. Forecast fitting used 1.9.1. Separate native PostgreSQL and Temporal tests passed 82/82. The historical forecast verifier checks both the archived original and the hardened current implementation. Compilation, migration chain, security scan, frontend build, 72 Node tests, dependency checks and packaged accessibility passed. No external qualification or production readiness claim follows.
