# Recovering a screened-out lagged influence with replicated measurements

**Conditional offline research only.** The earlier spectral ranking cannot recover any edge its marginal screen omitted. Near cancellation is a fundamental example: if a hidden disturbance induces a positive association and a genuine negative direct effect offsets it, the marginal correlation may approach zero. Even an excellent observational model cannot simply assign a unique cause. This experiment adds *two independently noisy measurements of each known shared disturbance*, requires a restricted dynamic model, and uses all eligible predictor lags rather than screening them out. It is not a same-input improvement over the unavailable hidden-driver benchmark and does not modify production.

## Mechanism

For two synchronized sensor views with unknown additive errors, write A = Z + eA and B = Z + eB for latent disturbance Z. The observable system and the paired views must share exact regularly sampled timing. Lagged design matrices use all candidate source history and the two respective disturbance histories. Assuming the sensor errors are mutually independent and independent of the true lagged design and mechanism noise, E[(A'B + B'A)/2] recovers the unobserved design Gram in expectation; the symmetrized response moment similarly recovers E[X'y]. Rather than using a noisy proxy as if exact, solve the error-corrected normal equations. This is an errors-in-variables construction, not a claim that noisy sensors are exogenous interventions.

Fit unknown target disturbance persistence using cross-replicate residual autocovariance, with bounded iterative prewhitening. Score each coefficient against a HAC moment-based uncertainty scale, using a four-scale ranking threshold. Rank-deficient or indefinite corrected Gram matrices, weak identification, constant/identical replicate views, or missing records yield unresolved targets. The threshold is not a calibrated causal confidence level after iterative nuisance estimation.

This assumes lagged linear stationary feed-forward responses and genuinely exogenous structural disturbances adequately described by first-order autoregression. It needs complete coverage of relevant shared disturbances with independent replicate errors. Unknown sensor calibration, dependent errors, hidden additional factors, unobserved lags, nonlinear/feedback response and unreported timing gaps can break inference. Data alone cannot certify these assumptions. Two plausible-looking channels do not establish independent errors. A missing direct edge is not evidence of its absence.

The opt-in wrapper `scripts.genesis20_multiview_scope.scoped_rank` enforces bounded inputs, strict integer regular identical timestamps for both replicate arrays and the observation matrix (units and epoch must already be reconciled), distinct declared sensor identities, an explicit provenance reference, named shared inputs, independence/coverage/model declarations, and a separate unresolved status. Caller declarations remain *unverified*. There is no authenticated evidence of those declarations, nor permission to use the result operationally. Even after the gate accepts, `certified=False` and the output is conditional. No production action, hosted service, UI, API, or default behavior is connected.

Frozen numerical estimator SHA-256: `b5d432b2a282c82252b13c865844b4ba2567284503658e3f624c045583774bbd`. The earlier no-extra-view spectral source and evidence remain unchanged. Separately developed scope guard is not counted as an accuracy gain.

## Matched developer-run post-freeze experiment

All seven strata use the same 24 generated disturbance systems with varied signed coefficients, permutations, AR parameters and ordinary downstream propagation. The plain and two supplied-view references run the unchanged XVIII innovation estimator. Both supplied-view and average-view baselines receive the exact same sensor arrays as the candidate. The table measures whole visible directed-lag graph equality across every case. Cancellation is a structural edge whose direct and shared-factor contributions oppose, not a perturbation of its ground truth. This deliberately stresses the ceiling of a marginal lag screen; it is authored development data, not independent field evidence.

| Stratum (24 each) | No views | Both views | Average view | Corrected all-lag |
|---|---:|---:|---:|---:|
| Shared only | 0 | 23 | 24 | 24 |
| Near cancellation | 0 | 0 | 0 | 24 |
| Reinforcing shared and direct | 6 | 22 | 23 | 24 |
| Two overlapping shared factors | 0 | 3 | 6 | 24 |
| Correlated replicate error (outside scope) | 0 | 0 | 0 | 23 |
| Feedback (outside scope) | 0 | 6 | 6 | 24 |
| Silent timestamp gaps (outside scope) | 0 | 0 | 0 | 23 |

On the four supported strata, the candidate ranked 96/96 whole graphs compared with 48/96 for both-view XVIII and 53/96 for average-view XVIII. This comparison includes a materially bigger lag search and more statistical estimation; therefore it is not a controlled ablation isolating the covariance transformation. The adverse strata run the raw numerical function specifically to demonstrate that it cannot reliably detect out-of-scope data. The correlated-error stratum missed one genuine triple and the silent-gap stratum added one false triple. Strong-looking feedback performance does not establish validity outside the model. Correctly declaring these invalid regimes and submitting actual timestamp gaps causes the new scope wrapper to abstain, but a false declaration can still fool it.

The synthetic fixture is not a free operational capability: systems must already expose or be authorized to acquire the paired measurements. Additional measurement/maintenance costs were not measured; no real observation or independently validated sensor independence was established. [Complete per-case development receipts](multiview_development.json).

Reproduce with NumPy/SciPy and project test dependencies:

    python -m scripts.genesis20_multiview_eval
    python -m pytest -q tests/test_genesis20_multiview_graph.py tests/test_genesis20_spectral_graph.py tests/test_genesis18_hidden.py tests/test_genesis18_delay.py tests/test_genesis19_instrument.py

25 selected numerical, scope, and inherited tests passed locally. The additive test covers numeric cross-moment recovery, a genuine marginal cancellation example, replicate ordering and common scaling, nonmutation, missing/short/identical sensor guards, proper timestamps, explicit no-independence/no-coverage and other unresolved design statuses. These test passes are not independent graph accuracy.

## Stronger same-information ablation

The ordinary average-proxy all-lag model (same disturbance-persistence fit, nuisance variables, rank threshold, and lag universe; replace error-corrected cross-moments with ordinary moments of the averaged proxy) also ranks **96/96** supported development graphs exactly. Thus the large gain over screened XVIII can be reproduced by the simpler all-lag adjustment in this noise regime. There is **no demonstrated benefit attributable uniquely to the error-correction formula** on these supported controls. The error-corrected estimator is a candidate only. Under the unsupported correlated-sensor and silent-gap strata, ordinary all-lag gets 22/24 each, versus corrected 23/24 each; their apparent small advantage is not valid causal qualification. [Stronger ablation with every scored outcome](multiview_ablation.json).

    python -m scripts.genesis20_multiview_ablation

## Separate internal independent qualification

The independent evaluator scored 40 qualified synthetic systems with noisy paired disturbance measurements. Observed data alone recovered 10/40 exact graphs; the supplied-view reference recovered 33/40; the frozen adjusted candidate recovered **38/40** (95%). The matched informed reference had TP/FP/FN 78/6/2, versus 80/2/0 after correction. All 20 invalid-proxy panels were withheld by the numerical estimator. The independently exercised declaration wrapper returned the correct conditional status on 40 declared controls and withheld hypotheses on 300 invalid source/design/clock controls, with no certificates. The genuine gains are scoped to paired disturbances; these do not replace the no-extra-sensor ranking results. The stronger all-lag comparison must also be considered.

**Stronger independent ablation:** W6 also evaluated the otherwise identical all-lag ordinary regression using the mean of both supplied measurement proxies, the same prewhitening, coefficient threshold, and allowed lag universe. It recovered 30/40 exact (TP80/FP13/FN0), while the replicate-error-corrected estimator recovered 38/40 (TP80/FP2/FN0). This scoped independent benefit survives the informed all-lag comparison even though the authored modest-noise controls tied at 96/96. The result concerns conditional graph ranking on the declared model, not proof of causal identification or sensor independence.
