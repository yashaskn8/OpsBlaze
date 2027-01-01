# Hidden causes: compare the mechanisms, preserve the disagreement

**Experimental graph ranking, not causal identification.** A displaced association can reflect a directed edge, a shared driver reaching two services at different times, or both. The original lag screen treated many shared-driver relationships as direct. The rejected XVIII residual guard helped on shared-only systems but removed genuine direct edges when both mechanisms existed. XX instead compares distinct generative explanations on the *same observed traces*. It needs neither additional probes nor the hidden signal, labels, true pair, or known delay. It is not wired into production, the API, remediation, or default inference.

## What the model actually does

Start with the fixed XVIII innovation screen. For each proposed pair, remove fitted effects of other screened lagged parents on each observed channel, and project proposed lagged regressors on the same nuisance design as the destination. Compute the two-channel spectra. The model compares colored independent disturbances, a delayed shared colored factor, directed lagged effects with independent noise, and directed **plus** shared effects. A Whittle Gaussian spectral quasi-likelihood scores the covariance of residuals across frequencies; BIC penalizes extra free coefficients. The latent lag is proposed by signed-offset cross-correlation of the residuals. Signs, channel identities, phases and coefficients are not supplied by the grader. The direct hypothesis may contain multiple screened lags in the same direction. Fits with unsuccessful convergence cannot win. Nonfinite or short records use the original ranking. Input rows must be regularly sampled: a silent timestamp gap in a finite array is not detected.

This compares dynamical signatures under restrictive assumptions, not arbitrary causal structures. Competing directions are not fit simultaneously. Input must be approximately stationary, lagged and feed-forward, with the disturbance color approximated by first-order autoregression, and at most one delayed additive shared source for each pair. Screening, phase selection and reused observations invalidate interpreting the BIC difference as a causal test or calibrated posterior. A true but unscreened edge cannot be recovered. The estimator does **not** recover latent node identities, confidence sets for all possible graphs, institutional causal coverage, or fix every filtered sensor.

Use `scripts.genesis20_spectral_envelope.rank_with_alternative(x)` when inspecting a result. It returns a point ranking, the full original ranking, their agreed and disputed edges, their union, and `certified=False`. Keep the original graph as an explicit alternative. Edges missing from both are **not** established absent, and agreement is not proof. Gaussian twins in the inherited control generate indistinguishable observations despite different intervention effects; the ranker gives the same observational output for both.

## Evidence boundary

Candidate source SHA-256: `a5565e7bc99d4d71bada69ece9c81a3a1b9e379d7f45747da02ea241ed85182b`. Baseline commit `61c4666a9cd7e175021cec8d95e735da6501b637`. The underlying XVIII historical controls were previously disclosed. Results below are literal recovery of the *entire set of direct visible ordered edge-lag triples*, not recognition of an unobserved root. Scoring charges every omitted true triple as a miss and every extra triple as a false positive, even where a ranker could abstain.

The listed 64 historical graphs changed from **8 to 44 exact**. Across the edge triples TP/FP/FN changed from **384/85/0 to 374/13/10**. Precision 81.88% → 96.64%; recall 100% → 97.40%; F1 90.04% → 97.02%. Within paired systems this was 37 wins and one loss relative to XVIII (two-sided exact McNemar p=2.84e-10). The previous rejected deletion ranked 38/64 exactly; versus that adverse comparator the difference was 14 wins and 8 losses (p=0.286), **not an established gain over every baseline**. Ten of the 82 disputed triples were genuine; 72 were spurious. Truth lay between the lower and upper sets for 53/64 graphs, not 53 unique correct predictions.

The developer-authored near-cancellation stress is a negative result, not independent qualification. Across 24 paired systems an actual direct link opposes the covariance induced by a hidden parent. Both methods screened out that genuine edge 24/24 times. On the aligned companion where the effects reinforce, the original screen retained all 24 and the spectral point rank retained 19/24. This rules out using the ranker as an unconditional replacement. All 48 rows, including these errors, are in [spectral_stress.json](spectral_stress.json).

[Individual matched development predictions](spectral_dev.json) · [All six panels, paired intervals and disagreement counts](spectral_summary.json) · [Original deletion control](../genesis_xviii/redteam.json). The separate independent qualification is not this development replay. Performance is CPU/Linux laboratory time, not a Windows or production latency guarantee.

## Reproduce

From the pinned repository and its NumPy/SciPy environment (single BLAS thread used here):

    python -m scripts.genesis20_spectral_eval
    python -m scripts.genesis20_spectral_report
    python -m scripts.genesis20_spectral_stress
    python -m pytest -q tests/test_genesis20_spectral_graph.py tests/test_genesis18_hidden.py tests/test_genesis18_delay.py tests/test_genesis19_instrument.py

The evaluation stores the raw observation checksum and the exact sorted predictions for both methods, as well as extra/missed counts for every system. The report cross-checks each baseline exact-match flag with the older per-system receipt. Runtime and checksums of timing-containing receipts may vary; scores and predictions are the scientific outputs. Safety and action controls are unchanged.

## All exposed panels

Panel | n | XVIII exact | Rejected deletion exact | Spectral exact | Spectral false extra / missed
---|---:|---:|---:|---:|---:
historical hidden | 64 | 8 | 38 | 44 | 13 / 10
direct | 80 | 80 | 80 | 80 | 0 / 0
common | 80 | 10 | 61 | 60 | 14 / 7
both | 80 | 27 | 11 | 26 | 60 / 25
matched | 80 | 12 | 49 | 63 | 18 / 0
downstream memory | 80 | 11 | 0 | 8 | 115 / 19

The filtered target and mixed direct-plus-shared strata regress. No default deployment. All 20 selected local tests passed (six new, fourteen inherited); tests are not graph accuracy.

The new tests compare hand-derived gradients against independent finite differences for **all four mechanisms** at negative, zero and positive phase offsets; check input nonmutation, permutation and scale/offset equivariance on a deterministic feed-forward example, invalid input, short and nonfinite fallback, indistinguishable Gaussian twins, and preservation of both named graph alternatives. No orchestration, external request, live system or remedial effect is triggered.

## Separate internal independent check

The independent evaluator scored the frozen estimator on 96 separately generated systems, not the historical 64. XIX temporal hypotheses ranked 67/96 exactly (TP/FP/FN 384/34/0); XVIII innovations ranked 66/96 (384/35/0); the spectral ranker ranked **86/96** (382/11/2). Per-edge precision 97.20%, recall 99.48%, F1 98.33% for the spectral arm. The exact metric requires every directed source, destination, and lag to match. Six strata of 16 each:

| Independent stratum | XIX | Spectral |
|---|---:|---:|
| Clear | 13 | 16 |
| Hidden | 0 | 13 |
| Physical memory | 12 | 13 |
| Filtered | 13 | 16 |
| Filtered with missing observations | 14 | 14 |
| Filtered with timestamp gaps | 15 | 14 |

A gain of 19 exact graphs against the stronger aggregate baseline costs two additional omitted triples. The gap stratum regressed by one exact graph. XIX had zero omissions on this cohort. This is internal independent qualification on controlled synthetic graphs, not arbitrary real-incident causal discovery, independent external validation, or safe authority to execute a change. The spectral point estimator remained byte-identical after its freeze.

**Maintained-source compatibility:** the single unused standard-library import was removed from the maintained graph ranker (SHA-256 5c3d33c6ace54ec78b926e730b3a90c193aba4e1608662aed2813a132dac3b34). The original exact scored source is preserved as [frozen original](archive/spectral_graph_frozen.py.txt), SHA listed above. W6 reproduced **228/228** exact predicted edge-lag sets and every row's status, truth binding, and exact/confusion counts across its 96+72+60 controls; only machine-dependent timing excluded. [Compatibility receipt](independent/spectral_clean_compatibility.json). This is a byte-change compatibility check, not another unseen accuracy claim.
