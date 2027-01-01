# Anchored measurement-error conditional innovations

**Experimental only.** Rejected earlier F used noisy pairwise cross-replicate moments across a dense lag design and stringent stability pruning; finite-sample ill-conditioning and uncertainty damaged edge recall. The new G instead retains the equally informed mean-replicate innovation graph as incumbent and corrects only the externally declared independent white nuisance-sensor errors.

With independently calibrated same-driver replicate measurements A=Z+e_A and B=Z+e_B, cross-covariance estimates Var(Z). Estimate separate sensor variances Var(A)−Cov(A,B) and Var(B)−Cov(A,B); require positivity and consistency across chronological blocks. Conditional on the external independent white-error law, inverse-variance fusion is the minimum-variance unbiased linear weighted estimate for two sensor readings. Use the actual available reading if only one is measured; retain its higher declared noise variance. The estimator does not authenticate source identities, independently assert complete confounder coverage or treat fused observations as precise latent state.

Correct only the nuisance portion of the joint normal equations rather than every pairwise matrix entry. For AR-innovation transformed regressors, the noise at lag k is e(t−k)−rho e(t−k−1); adjacent nuisance lags therefore share an exact negative rho-weighted noise covariance. Centering also changes the Gram: subtract the expected outer product of aggregate centered-row error coefficients, accounting for reuse of observations across overlapping lag windows. Actual clock indices determine these terms. An independently constructed full error-operator test matches the implemented covariance algebra. No row compression, unknown filter reconstruction, or imputed measurement is used.

Compare supports proposed by mean proxy, weighted proxy and local dense estimation using equal complete local windows, own physical lag plus AR disturbance, bounded numerical correction, the same candidate support penalties and three purged chronological folds. Subtract the modeled nuisance measurement-error contribution from conditional prediction loss; treat the fitted validation predictor as fixed, rather than claiming a causal posterior. Change a target only if its alternative wins every held-out block and total model-choice penalty. A failed or unavailable comparison keeps the mean-proxy anchor. If external identity/state/missingness or white-error scope is unavailable, retain the prior E/A observational graph. No new evidence is inferred from a passing numerical fit.

Frozen G SHA-256 221c8e7fd793b751dbc53039e24e1a337494b1a74907c8a1b066af13d96d4ed2, baseline main 7356b87eb0336ec2dbb71e4213e122f229a7e4ac. Five authored tests pass (covariance algebra, unequal variance, guards, identical replica refusal and two-filter clock-gap direct-lag example); enhanced Ruff passes.

## Disclosed prior mixed-source replay

All 12 earlier F stress plants replayed after G source freeze. These are now-exposed diagnostics, not independent generalization.

| Method | Exact/12 | TP | FP | FN |
|---|---:|---:|---:|---:|
| A observation-only | 0 | 53 | 33 | 1 |
| E | 2 | 54 | 18 | 0 |
| Same-info mean-proxy innovations anchor | 0 | 54 | 37 | 0 |
| Same-info mean-proxy dense | 4 | 54 | **14** | 0 |
| G | 4 | 54 | 16 | 0 |

All 12 variance profiles admitted, 14 compared target supports changed. G reduced false extras versus mean-innovations while retaining all true edge triples, but did not beat equally informed dense exact recovery and had two extra false triples. G took 18.92 CPU seconds (other methods were not individually timed). Do not promote a general replacement. Raw [actual replay evidence](temporal_corrected_development.json). Fifth-wave F and existing A/E evidence remain unchanged.

    python -m scripts.genesis24_temporal_corrected_eval RESULT.json
    python -m pytest --noconftest -q tests/test_genesis24_temporal_corrected.py

## Fresh independent within-team controlled qualification

The independent evaluator compared the frozen G source against identically prepared, equally informed mean-proxy innovations on a separately frozen 48-case eligible population. Mean-proxy anchor recovered **16/48 exact**, G **24/48 exact** (33.33% → 50%, net +8 graphs). False extra lag triples decreased from 44 to 28; missed true triples remained 1 for both. All 24 independently invalid scope declarations retained exactly the existing E fallback. This is genuine scoped evidence for the anchored comparison, not a claim of superiority to any not-yet-measured same-information competitor. It is a different population and endpoint from the earlier 82/112 A result and the previous 32/48 averaged-proxy result; never combine their denominators or interpret these numbers as a longitudinal general accuracy score. No generic production promotion.
