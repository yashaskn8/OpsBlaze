# Unified hidden/direct and temporal evidence: paired state and nuisance sensors

**Research-only, external evidence required.** F combines E's calibrated physical-state coordinates and exactly paired independent sensor observations of the *same* relevant shared nuisance drivers. The user is not asked to assume a missing hidden cause becomes measurable. When those calibrated observations or declared assumptions are unavailable, no new adjusted interpretation is warranted; preserve the previous observational hypothesis. The full raw/export measurement and recurrence hierarchy remains separately auditable.

The structural model is a local linear state equation with a first-order physical own-state term, visible distributed lags, measured nuisance-driver lags, and AR(1) disturbances. If Z is the true measured nuisance driver and the independent calibrated replicates A=Z+e_A and B=Z+e_B have independent zero-mean errors, E[A B^T] contains the driver covariance without the replicate-specific error variance. Conditioning on that cross-moment can reduce attenuation from noisy nuisance measurements.

The source implements pairwise centered cross-replicate moments of the transformed regressors and response, (1−rho L). For each expected cross moment, retain its own actual observed pair intersection, using the identical pair mask for all four polynomial terms in rho. Thus an unrelated dropped tick or unavailable counter need not veto every target equation. Exact lag endpoints are never compressed or interpolated. All proposed visible lags and declared shared-driver lags enter the local design; own physical memory and disturbance memory are separate. The symmetric Gram may be ill-conditioned or indefinite due finite samples; a bounded stabilizer (floor scale/sqrt(n), maximum correction 12% of the median diagonal) is disclosed and larger repairs decline. Five purged chronological leave-block-out estimates demand a stable sign and coefficient magnitude of at least four jackknife standard errors. This is conservative ranking, not a calibrated causal posterior or absence proof.

External declarations must support:

- actual physical-state measurements or valid paired/derived states from E;
- same-unit, same-source, separately measured nuisance replicates with mutually independent errors and independence from relevant structural disturbances;
- relevant shared-input coverage, exogeneity, stationary linear lag structure;
- noninformative dropout for comparing moment-specific masks.

These are external trust requirements, not established by fingerprints, Boolean assertions or observed covariance. Correlated replica errors, unobserved confounders, nonstationarity, selective missingness or aliasing can invalidate the moment equation; duplicate clocks and near-identical replica series are explicitly rejected but general authentication is impossible from this numerical fit. Results retain unresolved targets; an unresolved target falls back to its existing observational estimate rather than claiming absence. Lack of ranked adjusted edges also does not prove no physical relation.

## Frozen implementation and tests

`scripts/genesis20_temporal_unified.py` SHA-256 `2878c18ce69561469a7b59c15cd4f7a1e8f363709ce3aef32f4d1f28e7304d74`, separately preserved unchanged for fifth-wave evaluation. Five authored numerical tests passed: matched-mask polynomial covariance identity, missing external scope rejection, duplicate/identical replica guards, actual gap-aware direct lag, and combined calibrated two-filter/replicate scenario. Enhanced Ruff checks passed. These authored checks are not independent accuracy. No older source freezes modified.

All model outputs are conditional lag hypotheses. No runtime dispatch, operational action, UI, branch or deployment changes.

## Disclosed mixed-source stress: failed replacement

Twelve authored controlled systems contain physical and innovation memory, two export filters, independent noisy nuisance replicates, source-visible hidden/direct coupling and clock/raw/replica gaps. Models A/C/E receive their respective observation/calibrated evidence; two strong same-information baselines aggregate actual replicate measurements and fit lag hypotheses on the same prepared state table. Every case was scored and input/output digests preserved in the [actual development receipt](temporal_unified_development.json).

| Method | Exact /12 | TP | FP | FN |
|---|---:|---:|---:|---:|
| A observed only | 0 | 53 | 33 | 1 |
| C measured raw | 2 | 52 | 17 | 2 |
| E calibrated hierarchy | 2 | 54 | 18 | 0 |
| Mean-replicate innovations, same data | 0 | 54 | 37 | 0 |
| Mean-replicate dense, same data | **4** | **54** | **14** | **0** |
| F pairwise replicated moments | 0 | 28 | 26 | 26 |

F admitted numerical fits for all 60 targets, yet lost half the real lag triples and added 26 false triples. Numerical rank, bounded regularization and jackknife sign stability did not establish structural validity. The exact score and edge recall are materially worse than the connected simple same-information baseline. Reject F as a production or general observational replacement; preserve it to expose the limits of pairwise finite-sample moment fitting. No new claims from the passing unit checks.

    OPENBLAS_NUM_THREADS=1 python -m scripts.genesis20_temporal_unified_eval RESULT.json
    python -m pytest --noconftest -q tests/test_genesis20_temporal_unified.py

## Independent evidence and failure analysis

Fresh paired-source qualification: 48 eligible controlled systems, 12 separate scope-invalid controls. E scored 0/48 exact, TP228/FP107/FN0; F scored 8/48 exact, TP225/FP79/FN3. The strongest same-information **mean-replicate innovations** baseline scored 32/48 exact, TP228/FP18/FN0. W1's complete regular multiview comparator was applicable to 24/48 only and scored 0/24 exact, TP108/FP40/FN0; the other 24 are explicitly not applicable. All 12 invalid scope declarations returned the unchanged E observational fallback. F admitted all 240 target equations, but their graph accuracy remained inferior. Preserve the negative result.

Why the conditional moment equation is insufficient in finite samples: the cross-replicate covariance correction is consistent only under the independent sensor-error and missingness contract. Its finite-sample Gram G and right-hand side c use different pairwise available samples and contain noise products from both replicas. Even when expected moments are correct, errors ΔG and Δc can be magnified by the inverse. Under ordinary nonsingular perturbation conditions, the coefficient error is bounded in terms of ||G^{-1}|| (||Δc||+||ΔG|| ||β||)/(1−||G^{-1}ΔG||), not by the fact that a stabilized matrix is numerically invertible. A stabilizer also introduces shrinkage bias. In a densely lagged, strongly persistent model, weak eigen-directions and correlated lag predictors make this bias/variance trade-off important. Five overlapping leave-block-out fits can give uncertain coefficients; requiring four estimated standard errors then suppresses true edges as well as some false ones. Admitting a numeric fit cannot certify the associated significance or source identity.

An averaged proxy still has measurement error, but two independent equally noisy sensors halve the error variance of their average. A modest bias can be outweighed by reduced sampling variance in these finite controls. That is consistent with the stronger simpler baseline, not a universal theorem that averaging dominates cross-replicate correction. The fresh F recall loss and false-edge count demonstrate why simply relaxing thresholds would not be a sound correction. No retuning of F on these now-exposed labels. Separate production numerical fixes are documented elsewhere.
