# Three-day drive failure forecasts: heterogeneous-model event likelihood

Offline research. No production alert, model or default changed.

## Prespecified mechanism

Earlier tests used a global histogram-boosting model; it knows capacity, age,
raw counters, counter change and missing flags, but does not use the model
identity. Error-counter meaning, missingness and prevalence can vary by
drive model. The new candidate is an explicitly model-aware, partially
pooled empirical likelihood ranker. It uses the same 11 source SMART raw
fields and the original January 1–20, 2025 training days, not a new sensor or
external inference. Learned model identity is a categorical training prior,
not a serial identifier or an inferred hardware fault label.

- Each observed first failure contributes total weight one, shared among
  its verified positive origins. Negative origins retain exposure weight one;
  censored origins do not train the model.
- Model-specific event rate shrinks toward the entire training fleet with
  50,000 prior exposures. Positive/negative class conditional histograms
  shrink toward global class histograms with 8 and 5,000 prior units.
- Six error channels (SMART 5, 187, 197, 198, 188, 199), each with one joint
  raw state and change-state factor: raw unavailable, zero, one, 2–9, 10–99,
  ≥100; observed one-/three-day reset, stable, small or ≥log(2) log-increase,
  or unavailable comparison. Calendar gaps and new model epochs do not borrow
  histories. A separate age-bin factor uses SMART 9.
- Clip each likelihood ratio in log space to [−4,4] and temper the sum by
  1/√7 to limit the contribution of correlated factors. Unseen models fall
  back to global priors and class-conditioned histograms. This score is not
  a calibrated probability.
- Primary candidate: equal log-score blend of that conditional rank and the
  unchanged boosted model odds. Pure conditional rank is a secondary diagnostic,
  not permitted as a post-hoc selected winner.

No hyperparameter search or threshold fit uses November/December. May 2025
calibration is retained only to reproduce incumbent issue counts using its
published threshold 0.01363986637443304. Candidate decisions follow the exact
same three-day renewal and issue-date workload as the existing hybrid;
a separate fixed quota of 0.5 issued warnings/1,000 eligible daily origins
is descriptive. All issued notifications, including false, unknown, and
duplicate-positive, consume capacity. The denominator includes first observed
failures without any eligible origin. No model can receive credit simply for
producing a high score.

`2026-02-10..23` was prospectively designated within this research cycle,
before opening outcome scoring; only fourteen member byte ranges were staged
by a separate evaluator from the official [2026 Q1 ZIP](https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q1_2026.zip)
listed by [Backblaze](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data).
Source code hashes were communicated before predictions. The [freeze receipt](forecast_freeze.json)
SHA-256 is 26410de12517237aa0f1df35cf5c9d2473ac7f5e275ed349e027b0d0c151918a,
matching the original HGB model digest b8c81667bec39e5052dbaeeaf60ebd38bfc131c80574629cba358fae78eb0a22
and conditional-table digest cddb1c401efe23c45eba179ac398da3d295a0d163bff78827b3ee1b093e18d05.
The two previous chronological panels were already exposed. The public-data
historical separation is procedural within the team, not a third-party trial
or provider-independent validation.

## Reproducibility and safety

Reuse the private January cache and the exact XIX historical freeze, without
redownloading development or calibration windows. Use Python NumPy 2.3.5,
PyArrow 25.0.1, SciPy 1.17.0, sklearn 1.8.0, one BLAS/OpenMP thread. Run
`python -m scripts.genesis21_forecast --phase freeze --train-cache PRIVATE_JAN
--historical-freeze docs/engineering/genesis_xix/forecast_freeze.json
--receipts PRIVATE_RECEIPTS`. For exposed diagnostics use `--phase exposed`
and supply `--november-cache` and `--december-cache`. For qualification, only
the independent evaluator supplies `--phase february`, the externally
recorded `--expected-freeze` and `--february-cache`; verify source member
hashes and independently audit all issued warning ledgers. Do not publish
daily Parquets, serial IDs, trained binaries or row-level ledgers.

Five authored local controls passed: model epoch separation, causal prefixes,
missing/stable/change distinctions, partial pooling for unseen models, and
model dictionary identity invariance. These do not establish actual forecasting
accuracy.

## Exposed replay results (not fresh qualification)

All older comparator failure and actual issue counts exactly reproduced.
The event-balanced model-aware candidate did **not** improve the primary
operational comparison.

| Candidate | November / 134, 2,268 issues | December / 37, 2,285 issues |
|---|---:|---:|
| Legacy threshold | 19 | 7 |
| Risk renewal | 21 | 8 |
| Existing hybrid | 22 | 8 |
| Pure conditional likelihood | 15 | 3 |
| Prespecified equal log blend | 21 | 5 |

November primary difference −1 (4 recovered, 5 lost; paired 95% interval
−5.22 to +3.73 percentage points). December difference −3 (1 recovered,
4 lost; interval −18.92 to +2.70 points). Under the separate fixed quota,
the blend tied the risk comparator (21/134 each, 1,848 issues) in November,
then warned 6/37 vs 4/37 at 1,859 issues in December (two gains, no losses;
interval 0 to +13.51 points). This secondary result did not trigger a
candidate or objective change.

Model heterogeneity alone, estimated from this sparse January training
population, is insufficient to establish better operational warning quality.
The old policies remain the reference. Candidate predictions on the reserved
2026 panel must still be retained, including unfavorable outcomes.

## Independently qualified February 10–23, 2026 calendar holdout

All fourteen source-day members passed original source CRC/hash verification. The independent evaluator recreated the frozen January training/model identity before evaluating February and separately reconstructed all nine issue ledgers. 4,745,022 observations, 170 distinct first failures (137 eligible), 3,726,584 forecast origins (343 positive, 3,717,697 verified negative, 8,544 unresolved). At exactly 2,708 issued warnings: original frozen HGB threshold warned 24/170, matched risk renewal 36/170, old hybrid 35/170, pooled generative 25/170, blended new candidate 37/170. Versus strongest matched risk, blend gains 8 and loses 7, paired 95% interval −4.12 to +5.29 percentage points; versus old hybrid gains 9, loses 7, CI −3.53 to +5.88 pp. Known false/unresolved: risk 2,598/74, old hybrid 2,594/79, blend 2,579/92. Separate fixed 1,857-warning arm: blend 39/170 vs risk 34/170 and old hybrid 37/170. Frozen model remains unpromoted: gains are inconclusive, unresolved episodes rise, and November/December exposed results regress. [Forecast score](february.json) · [Independent origin/issue oracle](february_independent.json) · [Third-wave report](../genesis_xxii/independent/README.md). This is a genuinely later historically held source cohort under procedural independence, not a real-time prospectively operated service. Raw data remains privately cached.
