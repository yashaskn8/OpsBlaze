# Structural temporal identification using independently recorded excitation

**Restricted offline research; a different evidence regime, not an improvement to the earlier 0/36 joint-Gaussian population.** An observational export record can be compatible with multiple physical lag graphs, even after a Gaussian latent fit. A materially distinguishing additional observation is an independently documented, previously recorded, one-to-one exogenous input to each physical service at known clock ticks. This work does not perform, propose or authorize live interventions. The controlled tests use only simulated ordinary exogenous signals; the stronger causal-identification assumptions must be independently substantiated for any real data.

For a stationary stable linear lag system X_t = sum_{k=1..p} B_k X_(t−k) + C U_t + error_t, where U is mutually independent white excitation and excluded from every structural/shared-disturbance mechanism, and where contemporaneous first-stage C is diagonal and full rank, define the normalized response moments H_h = Cov(X_t,U_(t−h))/Var(U). Then H_0=C and H_h=sum_{k=1..p} B_k H_(h−k), with H_l=0 for negative l. Consequently a triangular block moment system identifies the structural lag matrices under the declared population assumptions. An exact numerical population test recovers the coefficients of a stable lagged-feedback system with repeated signed lags. This is a conditional algebraic result, not proof that any external telemetry meets the design.

The method uses E's calibrated physical raw/exact declared export inverse when available; unknown measurement and excitation scope declines rather than selecting a convenient interpretation. Exact clock joins compare each actual output/input pair; missing input rows remain missing and never compress time. Two future-input horizons and contemporaneous off-target responses are negative diagnostics that can falsify strong violations of the declared nonanticipation/map. Weak or rank-deficient first stage and incompatible declared gains decline. These checks cannot authenticate independent assignment, exclusion or arbitrary nonlinear/serial input violations.

For eligible finite samples, solve overidentified impulse convolution through p+4; use block-resampled moment variation to weight a sparse support comparison and keep approximate simultaneous coefficient intervals. Point lag hypotheses and interval-supported subsets are reported separately. These intervals are approximate conditional sampling uncertainty under declared stable/noninformative acquisition assumptions, not finite-sample causal certificates or absence proofs. Unsupported scope reverts to the older E/A observational hypothesis with no supported edge claims.

Frozen source SHA-256 827f47746c05af9a18efd18b80af2a695c4f8938ab9db9190b123d0760797c05 from main 3680012e607af6571e8db02f2be938c84b2a7d67. Six authored numerical tests passed: exact population deconvolution, clean hidden/colored case, missing declaration, strong anticipation contradiction, duplicate/collinear clock/input controls, calibrated two-filter clock gaps. Enhanced Ruff checks pass.

## Disclosed strong-identifiability comparison

All 24 authored controlled systems had explicit one-to-one independent white inputs/gains, including eight hidden/colored direct systems, eight stable lagged-feedback systems, and eight with two externally calibrated export filters and missing/irregular observations. The observational graph baseline has **different information** and cannot be treated as an equally informed comparison. The same-info baselines use the same prepared physical coordinates and the same recorded excitation signals, including dense complete-row 2SLS with exact-clock HAC covariance. Dense OLS is also given the current inputs. Full-moment intervals give a same-moment alternative without sparse support selection.

| Model | Exact/24 | TP | FP | FN |
|---|---:|---:|---:|---:|
| A/E observation only (**different information**) | 8 | 85 | 25 | 3 |
| Dense OLS, same recorded inputs | 2 | 88 | 57 | 0 |
| Dense IV / 2SLS, same recorded inputs | **24** | **88** | **0** | **0** |
| Full response-moment intervals, same info | 22 | 88 | 2 | 0 |
| I sparse point hypothesis | 23 | 88 | 1 | 0 |
| I interval-supported selected subset | **24** | **88** | **0** | **0** |

The extra independent inputs create a legitimate conditional identification route; the strongest simple equal-information comparator also solves every authored case. Do not attribute the improvement over observational A/E solely to the new algorithm, and do not replace the prior joint Gaussian 0/36 result with this distinct evidence regime. The [actual disclosed matched receipt](temporal_excitation_development.json) includes per-family counts and hashes.

    python -m scripts.genesis30_temporal_excitation_eval RESULT.json
    python -m pytest --noconftest -q tests/test_genesis30_temporal_excitation.py

No production dispatch, branch, UI or operational action.

## Fresh independent 60-case qualification

48 eligible independently frozen simulated systems with the additional declared exogenous recording, plus 12 separate invalid-scope controls. H's earlier observational joint-Gaussian result (0/36) uses a different evidence regime and remains unchanged. The historical observational E comparator below did not receive the extra input information; it is not the strong same-information reference.

| Estimator | Exact/48 | TP | FP | FN |
|---|---:|---:|---:|---:|
| E observation-only (different info) | 28 | 147 | 34 | 5 |
| Independent same-info IV dense | **34** | 131 | 6 | 21 |
| Independent same-info dense impulse intervals | 30 | 148 | 21 | 4 |
| Worker same-info HAC IV | 19 | 60 | 1 | 92 |
| Worker same-info HAC OLS | 11 | 67 | 46 | 85 |
| I sparse point hypothesis | 35 | 146 | 11 | 6 |
| I interval-supported subset | **35** | 141 | 3 | 11 |

152 true lag triples. I supported edge F1 is 95.27%, versus the strongest exact comparator 90.66%; point F1 94.50%. However exact improvement is only one graph against IV dense (9 repairs, 8 broken), and supported exact counts by the six 8-case independent families were [8,5,5,6,5,6] versus matched IV dense [8,1,8,4,6,7]. Three family regressions are retained. All 12 invalid-scope cases returned exactly the E fallback with no supported-edge claim. The interval subset trades lower false extras for five more missed triples compared to I's own point hypothesis. Candidate CPU was 30.76 seconds versus IV dense 0.94 seconds and dense impulse 1.28 seconds on the independent run.

The additional recorded-excitation evidence enables a conditional identification regime and I shows a small legitimate same-information gain on these controlled systems, but substantial runtime cost and family regressions rule out a generic point estimator replacement. Interval-supported edges are approximate model-conditional evidence, not certified causal assertions. No field benchmark or natural incident score changed.
