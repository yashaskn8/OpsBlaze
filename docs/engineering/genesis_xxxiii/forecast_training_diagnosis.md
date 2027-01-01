# Forecasting root-cause diagnosis (older training data only)

The latest July field experiment (39/143 → 43/143 at 2,486 warnings) remains inconclusive, and its labels, score arrays and ledgers were not opened for this diagnosis. These calculations reuse exactly the 62 prior training observations panels: January, November, December 2025 and February 2026. The two diagnostic scripts and raw intermediate receipts remain private. No new model is proposed for default use.

## 1. Native random early stopping has almost no distinct event validation

Reconstructed every sampled conditional risk period in source order from the older historical source and compared all 1,324,554 labels and four strata with the preserved matrix receipt. Recreated the actual native stratified validation split of 132,456 person-periods.

* 124/129 validation-positive periods (96.12%) refer to a dated failure event also represented in the fitting partition.
* Of 120 distinct validation-positive failure events, 117 (97.50%) already occur in training. Only 3 are disjoint failures. Here event identity means physical-device/model epoch and dated event within each historical panel, not a sensor name or lead-time row.
* 78,735/132,456 validation periods (59.44%) share a drive with training in the same panel; 5,647/132,456 (4.26%) exactly share an origin across different hazard offsets. Only 2/129 validation-positive periods exactly share an origin in training. The much stronger dependence is the same event appearing at a different origin/horizon.
* The forward diagnostic February panel itself has 202,934 sampled drives, 189,293 appearing in earlier panels (93.28%); 121/137 positive drives appear earlier. Reappearing devices are legitimate prospective targets: time and future event separation matter most. This does not establish bias in July, which was frozen and independently scored.

The HGB stopping monitor therefore cannot be considered independent episode-level validation. It may favor overly specific patterns with similar training/validation examples; causation of any particular field miss is not demonstrated.

## 2. Added channel missingness primarily identifies hardware cohorts

Across 16,351,061 eligible older origins in 309 panel×model strata, decomposed Bernoulli availability variance for the added 18 channels. All 18 channels have 99.61–100% of their availability variance accounted for by between-stratum differences. Aggregate availability varies widely (e.g. about 7% for two rare raw fields and 99% for broadly reported fields).

To avoid a pooled missingness-vs-outcome confound, compared missingness within the same model and historical panel. There are 167 strata with both unresolved and known-negative origins; when standardized to the unresolved distribution, the absolute difference in missingness for all added fields is ≤0.036 percentage points, and among the 76 strata with known-positive and known-negative origins the corresponding positive-standardized difference is ≤0.665 percentage points.

Coverage alone is not informative about marginal risk. Most availability indicators encode the hardware/reporting profile. These observations neither prove equivalent raw units across vendors nor show that values, their evolution or telemetry withdrawal are uninformative. Reusing absence flags as a direct physical-health signal is unjustified.

## 3. Matched, converged conditional-information diagnostic

Predeclared bounded ridge-logistic comparison, identical seed, negative sample, fixed regularization, scaling/clipping, and odds correction. Fitted on 100,000 sampled negatives plus all 915 observed positive risk periods across the three earlier panels. Evaluated on all 305,119 sampled periods in the already exposed February training panel (370 positive periods); inverse sampling weights 40 for the negatives. This is an explanatory chronological development-block probe, not independent new evidence, episode recall, or a replacement for the HGB comparator. Both fits converged after 100 and 163 iterations. The first enriched run hit its 150-iteration solver limit; increasing the cap to 600 solely for convergence left the result effectively unchanged. No model hyperparameter or data was altered.

| Conditional period metric | Original 79 features | Expanded 223 features |
|---|---:|---:|
| Weighted average precision | 0.023173 | 0.010342 |
| Weighted log loss | 0.00026492 | 0.00032076 |
| Weighted Brier score | 0.00003131 | 0.00004540 |
| Estimated positive mass (370 actual) | 485.27 | 691.78 |
| Positive periods in approximate top weighted 0.5/1000 | 64 | 63 |

The expanded linear probe has weaker ranking and greater overprediction on this historical forward slice. This is not evidence that every extra measurement or model is harmful. It does show simply pooling all 144 new transformed fields does not guarantee additional transferable signal. Scores have rank correlation 0.887. Actual issue episodes, cooldown and censored labels were not targeted by this row model.

Audit and initial probe elapsed 63.99 s; converged objective replay elapsed 9.45 s, one numerical thread. No source reacquisition, full HGB fit, or new test label access.

## Next experiment

1. Freeze time/event-disjoint development partitions before any new fitting (Jan/Nov development fit, Dec/Feb validation). All dated failure events on opposite sides of this boundary differ. Device overlap is expected and recorded; recovery will be assessed on events rather than repeated lead rows.
2. Freeze limited candidate iteration counts using earlier validation *actual issue episodes* at the exact realized 0.5/1000 workload, known-false+unresolved accounting and lead horizon, not random validation log loss. Compare this training procedure against the exact strong survival baseline, with all 62 training days eventually refit at the fixed stage count. Never count the older exposed panels as new qualification.
3. Improve input semantics before architecture expansion: separate source-model/reporting support (learned only on earlier data) from physical value and within-device trajectory, exclude absent/under-supported channels rather than equating missing with healthy. If model-specific normalization is not robust in earlier forward controls, keep the prior fields. Calibration should report censor-rate and uncertainty separately; unknown origin outcomes never count healthy.
4. Only after this clears disclosed development checks, have the independent worker reserve one genuinely untouched post-training source window (e.g. available May chronology, verified not previously used), freeze model, threshold/workload, source/calendar/proof and matching policy, then compare exact realizations against the strong survival model at the same issued counts. Require a credible paired interval, no unexamined worsening in unresolved alerts, and no collapse under actual pre-roll and expected lead. Preserve any failure.

No production change, no newly qualified field score, no public raw serials, model identities, private receipt hashes or telemetry rows.
