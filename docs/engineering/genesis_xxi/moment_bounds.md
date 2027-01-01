# Partial identification with independently bounded replicate moment error

**Research-only conditional uncertainty, never a causal certificate.** The previously evaluated spectral and replicated-sensor estimators rank individual hypotheses. They can miss a genuine effect, especially under cancellation, weak proxy information or overlap. A near-zero point estimate therefore cannot settle the existence of a cause. This follow-on is deliberately *not another directed-graph point ranker.* It asks which linear-effect values remain possible under an explicit independently sourced uncertainty budget.

## Contract and mechanism

For a centered Gram/moment matrix `S` and response moment `r`, let the unknown actual relation be

    (S + D) beta = r + v,
    abs(D) <= E, abs(v) <= e.

The nonnegative componentwise budgets `E,e` must cover the actual population or finite-design moment error. They may include correlated replicate sensor error and measurement attenuation, sampling uncertainty, and the bounded residual response moment associated with incompletely measured common causes. Bounds require independent justification, such as defensible instrument calibration plus a separate sampling/model analysis. Unknown errors, an unbounded omitted cause, arbitrary model mismatch, nonlinear effects or unresolved alignment do **not** become zero simply because the caller did not measure them. One cannot infer these budgets from a single guessed graph or from two correlated-looking sensors.

For the centered approximate solution `c` and approximate inverse `R`, use

    K = abs(I - R S) + abs(R) E
    d = abs(R) [abs(r - S c) + e + E abs(c)].

Every solution `beta` satisfying the declared uncertainty contract has

    abs(beta - c) <= d + K abs(beta - c).

Propose a positive componentwise width vector `w`, then independently verify the strict inequality `w > d + K w` using exact rational representations of the submitted floating values. If accepted, the weighted infinity norm of the error cannot exceed one: otherwise a maximal normalized coordinate contradicts this inequality. The strict margin also implies the contraction property for every matrix in the stated box. Therefore the exact enclosure `c +/- w` retains **all** solutions of the declared relation, not only one selected nominal solution. Endpoints are rounded outward for presentation. Floating matrix inversion supplies only a proposed witness; failure to verify produces all-real unresolved bounds. A severe correlation or weak proxy can prevent proof of a bounded effect.

The enclosure may be conservative; it is not a sharp identified set. The exact arithmetic verifies this conditional algebra, not the real-world validity of the declared budgets, sensor calibration, measurement clock or structural interpretation. No point-sign claim is made across an interval intersecting competing practically meaningful categories. `within_margin` means the entire verified box lies in the prespecified practical interval, **not proof of exact edge absence**.

The optional `scripts.genesis21_moment_scope.scoped_identify` requires unique declared coefficient identities, moment and calibration provenance references, and explicit declaration that sampling, sensor errors (including correlations), omitted-cause/model error and agreed lag basis are represented. These are unauthenticated declarations, not actual independent evidence. Without a complete declaration or budget it returns all-real bounds. `suggest_evidence` checks a prospective common reduction of the submitted uncertainty scales at fixed central moments. It returns only a sufficient ratio actually rechecked by the envelope, not proof of a necessary optimal ratio, a measurement resource recommendation, cost saving or acquired evidence.

There is no production integration, automatic instrumentation, API, UI, change execution or remediation. Preserve the earlier full graph hypothesis sets and the opt-in scopes. Any bounded coefficient in this local moment model remains an assumption-conditioned conclusion; no extra confidence in general causal coverage follows.

## Matched laboratory experiment

Each of eight developer-authored strata contains 80 population moment cases. The true structural coefficient and ideal matrix were fixed by the simulator. The submitted noisy moments and declared error budgets are generated within the known bounds; no true matrix or coefficient is supplied to the estimator. The nominal center estimate, conventional scalar infinity-norm enclosure and componentwise exact-checked enclosure use identical information. Scoring uses a prespecified practical margin of 0.10 on the first/direct coefficient; useful correct decisions mean a correct positive, negative or within-margin interval decision. Undefined intervals abstain rather than exclude. This is a population moment fixture, **not empirical operational calibration, real-incident diagnosis or unseen whole-graph accuracy.** Other coefficients remain in the enclosure; per-case full arrays and returned intervals are archived.

| Stratum (80 each) | Nominal correct / wrong | Uniform bound useful / wrong | Componentwise useful / wrong |
|---|---:|---:|---:|
| Direct | 80 / 0 | 72 / 0 | 76 / 0 |
| Common only | 80 / 0 | 0 / 0 | 1 / 0 |
| Cancellation | 79 / 1 | 23 / 0 | 29 / 0 |
| Overlapping | 80 / 0 | 17 / 0 | 47 / 0 |
| Weak proxy | 78 / 2 | 0 / 0 | 0 / 0 |
| Bounded omitted confounding | 77 / 3 | 7 / 0 | 13 / 0 |
| Large correlated error | 67 / 13 | 0 / 0 | 0 / 0 |
| Tight calibration | 80 / 0 | 80 / 0 | 80 / 0 |

Across all 640 systems, the ordinary nominal center had 621 correct practical classifications but **19 wrong** and no substantive uncertainty enclosure. Uniform and componentwise envelopes both retained the true direct coefficient in 640/640, both issued zero incorrect practical classifications. The componentwise method produced 246 useful classifications versus 199 (+47, 7.34 percentage points, 23.62% relative). It abstained 394/640, and completely withheld directional conclusions in the weak proxy and large correlated-error strata (160/160). The uniform envelope comparison is a safe-style fully informed mathematical baseline but only its approximate arithmetic is checked here; the componentwise certificate does not trust rounding of the inversion.

[Aggregate development record and preserved full-record digest](moment_bounds_dev.json). Source SHA-256 of the frozen bound calculation: `b520ae7a9e1674a7e2372559e9d77838973b9cf56f34439b7d33deb9a14edf46`. All earlier frozen algorithms unchanged.

## Reproduce

    python -m scripts.genesis21_moment_eval
    python -m pytest -q tests/test_genesis21_moment_bounds.py tests/test_genesis20_regime_graph.py tests/test_genesis20_multiview_graph.py tests/test_genesis20_spectral_graph.py tests/test_genesis18_hidden.py tests/test_genesis18_delay.py tests/test_genesis19_instrument.py

35 selected local checks passed, including a rational 2x2 oracle on 243 exact perturbation combinations (two coefficients each), distinct feasible signs for the same admitted moment uncertainty box, singular-data abstention, permutation invariance, invalid calibration refusal, practical null rather than exact absence and the prospective budget check. The independent evaluator, not these authored tests, controls fresh qualification.

## Independent conditional qualification

An internally independent evaluator generated 80 additional population moment systems containing 475 total coefficients. The frozen candidate returned finite enclosures for 380 coefficients, made 139 useful correct decisions, and issued zero incorrect decisions. There were zero exclusions of the actual coefficients and zero containment violations over 10,240 independently sampled symmetric perturbation-corner checks. A nominal point classifier had 53 wrong practical classifications. The envelope's abstentions remain in the denominator; the 139 useful decisions are not 475 recovered edges or improvement in unseen graph exactness. The evaluator checked the same declared-moment scope; no independently calibrated operational sensor population was used.

For the same independent 475-coefficient cohort, the fully informed conventional uniform infinity-norm enclosure made 126 correct decisive classifications, zero wrong and zero exclusions. The componentwise exact-checked enclosure made **139**, a gain of 13 useful decisions (2.74 percentage points; 10.32% relative) without sacrificing containment. Thus the incremental gain is not merely a refusal to classify the nominal point. Separately the independent evaluator supplied 320 missing/unsupported declarations (four variations for each system); all 320 remained undetermined and no certification was issued. Scope-wrapper SHA-256: `e8fda46e67e30d5cb41fe98e59198b1bea22ab1c6c2220d8bd7a2245eda56335`.
