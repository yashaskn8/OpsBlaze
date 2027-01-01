# Temporal graph recovery: measurement memory is not propagation

**Disposition: offline research only.** The user’s 53.75% and 58.04% are different endpoints: exact visible lag graphs in 43/80 exposed filtered simulations and 65/112 previously independently generated mixed simulations. We replayed them on the same inputs against five estimators. Neither endpoint is natural-incident accuracy.

## What failed and what changed

1. A first-order recorder filter can turn one propagation lag into multiple apparent lags. XIX proposes a finite set of poles using all channels. A poor pole or a missed downstream cancellation can preserve a false edge even when several upstream signals pass through the same sensor.
2. XIX discards a window if *any* channel or intermediate lag is missing. All 16 overlapping/missing historical cases were skipped, losing all 56 real lag triples. Removing missing rows and compressing time is not an acceptable fix.
3. Shared disturbances and a real dynamic link can produce the same pair distribution. A better least-squares score is not a causal certificate. Deriving an “instrument” from an observed graph does not establish exogeneity or exclusion.

**A: local incident/transfer model.** Estimate apparent memory continuously from incoming parent signals. Use the inverse to reconstruct a candidate state and refit its directed lag graph. Contrast an export-only filter with actual physical memory using the observed child equations, jointly refine its pole, and penalize model size. Compete the *unchanged topology* under the same observation model. Every target compares on exactly matched finite, correctly aligned timestamps. No missing value is interpolated. A filter is a candidate model, not its true mechanism. Degenerate observations and weak fits cannot certify anything. A superseded development version failed (12 vs 13 exact filtered in 25 separate simulations) and was rejected.

**B: optional incomplete-data arbiter.** Compare a jointly conditioned lag regression with the sparse proposal, their union and their intersection. If full conditioning is impossible, omit the least informative, most expensive source group rather than selecting convenient isolated lag columns. A rival cannot drop links merely because it omitted a sensor. Compare every target on the same eligible observations using three chronological folds with purged boundaries, equal physical/AR-disturbance nuisance flexibility and a support-size penalty. This tests coefficient transport conditional on data-proposed supports, **not** independent model selection or proof of an intervention. B leaves complete regular input unchanged and does not use allegedly exogenous instruments.

## Frozen identities

- Base: `61c4666a9cd7e175021cec8d95e735da6501b637`
- Independently scored A is preserved at [temporal_A_frozen.py.txt](archive/temporal_A_frozen.py.txt), SHA-256 `79688df0207878b61578ee7982446b5530289988404173f3737f804023a534a0`.
- Independently scored B is preserved at [temporal_B_frozen.py.txt](archive/temporal_B_frozen.py.txt), SHA-256 `8521fb2010f47c42094d3e5a262a643f113784ba4d912530fc1c1df89c3935d2`, depends on frozen A.

The maintained files explicitly bind loop variables in immediate optimizer callbacks (A, `37a83b1d61a7e604ceb334c37dc22e28954fdcf8644d341637afa261728a0903`) and drop an unused fold index (B, `9f7d970682366abeae69a7e0194448d2ed0aea4f36f8047ff04e8e5a593bcb27`). This is a disclosed maintenance delta, not another independent evaluation. The [matched cleanup replay](temporal_cleanup_compat.json) compares the full edge, status and evidence receipts against the untouched freezes.

## Matched historical measurements

| Scope | XIX | A | Comparison |
| --- | ---: | ---: | --- |
| Filtered / 80 | 43 | **55** | 13 repaired, 1 broken. Net +15.0 pp; paired within-family bootstrap 95% interval +7.5 to +23.75 pp. |
| Physical persistence / 80 | **69** | 65 | 0 repaired, 4 broken. Net −5.0 pp; interval −10 to −1.25 pp. |
| Direct / 80 | 80 | 80 | Unchanged. |
| Hidden common / 80 | 10 | 10 | No improvement. |
| Mixed direct/shared / 80 | 25 | 25 | XVIII remains stronger at 27. |
| Equal persistence, latent / 80 | 12 | 12 | Unchanged. |
| White persistent-state / 80 | 79 | 79 | Dense VAR scored 80. |
| Serial disturbances / 80 | 72 | 72 | Unchanged. |
| Historical seven-family panel / 112 | 65 | **66** | 1 repaired, 0 broken; interval 0 to +2.68 pp. Edge F1 87.16% → 91.85%. |
| Overlapping missing / 16 within the 112 | 0 | 0 | XIX TP/FP/FN 0/0/56; A 53/26/3; B 53/25/3. Native dense VAR was **8/16**, 46/3/10, faster and more precise. |

No weighted headline combining these panels: some of the 640 historical simulations reuse underlying generated innovations in different persistence arms. All source, input and output digests, exact and edge scores, and CPU times are in [640 replay](temporal_xviii_640.json), [112 replay](temporal_xix_112.json) and [B comparison](temporal_overlap_16.json). CPU totals in this cloud process: 113.58 vs 59.38 seconds over 640 (A/XIX); 11.64 vs 3.02 seconds over 112. Not a platform-wide latency guarantee.

## Independent within-team qualification

The independent worker’s frozen 96-system panel gave **67/96 exact for both A and XIX**, with identical predicted graphs (TP 384 / FP 34 / FN 0). A took 14.70 CPU seconds vs 7.43. No fresh gain on that population. On a distinct, harder 72-system panel, A gave **24/72 vs 20/72**, including 12/12 vs 8/12 in the intermediate-filter arm, but introduced **14 extra false triples overall**. This endpoint disagreement rules out a general replacement. These are controlled observational simulations, not independent external validation or production deployment. The 72 comparison was already discussed before B freeze and is not an unseen B population.

Independent audit detail: on the harder 72, A had TP312/FP78/FN0 vs XIX TP264/FP64/FN48, 4 exact fixes and 0 breaks. Paired cluster bootstrap interval for the exact-score difference was +1.39 to +9.72 percentage points (12 clusters); 11.09 vs 4.29 CPU seconds. On a **third**, genuinely unexposed 60-system comparison, all three methods scored **8/60**: XIX TP297/FP84/FN13 in 5.30 CPU seconds, A TP308/FP82/FN2 in 13.11 seconds, B TP308/FP86/FN2 in 14.02 seconds. B added four false lag triples with zero additional true triples or exact graphs. Reject B as a replacement. A improved partial recovery here but not the primary exact graph endpoint. Timing belongs to each run, not to a specified deployment platform.

## Replay

From repo root with the existing numerical research dependencies on the import path:

    python -m scripts.genesis20_temporal_eval xviii temporal_xviii_640.json
    python -m scripts.genesis20_temporal_eval xix temporal_xix_112.json
    python -m scripts.genesis20_temporal_eval xix temporal_overlap_16.json --only overlap_missing --local
    python -m scripts.genesis20_temporal_compat temporal_cleanup_compat.json
    python -m pytest --noconftest -q tests/test_genesis19_temporal.py tests/test_genesis20_temporal.py tests/test_genesis20_temporal_local.py

The numerical tests are self-contained; no application, database, live service, credential, fault injector or operational action is used. No runtime dispatch or UI was modified. A single observational graph cannot separate all latent generators or validate a real-world error budget.
