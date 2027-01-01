# Disputed lagged effects with an independent upstream contrast

**Disposition: RESEARCH_ONLY.** No change to production graph inference, default SCM, recovery, UI, or API. This is not a new hidden-graph accuracy result. It asks a narrower operational question: given a documented upstream perturbation affecting a *predeclared* source, can its effect on a *predeclared* target and lag be separated from a practically small effect?

## Why the inputs differ

The XVIII visible graph estimator and rejected deletion diagnostic were replayed, not copied from reports:

| Exposed systems | XVIII exact | After rejected deletion |
| --- | ---: | ---: |
| Historical hidden | 8/64 | 38/64 |
| Genuine direct | 80/80 | 80/80 |
| Hidden common only | 10/80 | 61/80 |
| Direct plus shared | 27/80 | 11/80 |
| Common, equal persistence | 12/80 | 49/80 |
| Filtered target | 11/80 | 0/80 |

The unchanged Gaussian pair construction differed by at most 4.44e-16 in observations yet had interventional slopes 0 and 0.48. An unexplained association cannot prove, or rule out, a direct edge. A causal discovery technique such as [Gerhardus & Runge (NeurIPS 2020)](https://papers.neurips.cc/paper_files/paper/2020/hash/94e70705efae423efda1088614128d0b-Abstract.html) also requires causal, time-order and sampling assumptions; it was not installed or evaluated in this comparison.

## Estimand, assumptions and interface

In a prealigned pair, the local model is Y = bX + U. U may share any additive component with X. A separately attested source of variation Z must affect X, have no open causal path to Y except the specified X effect, and be independent of U. With nonzero E[ZX], the centered moment E[Z(Y-bX)]=0 identifies b conditional on these assumptions. Without relevance or a justified exclusion there is no point identification. The same reasoning tolerates latent and direct effects *coexisting* rather than forcing an either/or classifier. It does not name individual latent nodes, distinguish alternative latent structures, identify indirect mediators, or automatically infer a valid instrument from an estimated upstream edge.

The caller supplies regular, aligned arrays and explicit source identity, scope, timing, independence, exclusion, linear response, and sensor compatibility claims. The design record is **not** authenticated and does not detect lies. Missing records, nonfinite measurements and unsupported timing leave all possibilities open. A quota rotation or other operational change is only a possible instrument if the source of variation and the absence of *other* paths to the outcome (including common capacity) are independently defensible. No independently validated operational instrument was demonstrated here.

The studentized Anderson–Rubin-style moment is inverted without dividing by the first-stage estimate. Bartlett HAC with bandwidth floor(n^(1/3)) estimates the long-run covariance of the centered product vector (ZY, ZX). The accepted coefficients satisfy a quadratic inequality, so the result can be a bounded interval, two unbounded pieces, a half-space or all real values. This is asymptotic 99% **confidence**, not a certificate or an exact finite-sample guarantee. See [Andrews, Stock and Sun on weak instruments](https://www.annualreviews.org/content/journals/10.1146/annurev-economics-080218-025643). A bounded interval wholly inside ±0.15 characterizes a practically small response at the chosen scale, not a proof that the edge is absent. The secondary covariance contrast can suggest other contributing mechanisms but never identifies a hidden cause. Saved receipts use JSON null for an infinite endpoint.

The W2 temporal estimator may propose lags for future investigation; testing a selected lag on the same data is not a predeclared analysis. Freeze it and use independent measurements. W4 must not convert a finite-confidence effect interval into a hard exclusion of another mechanism. All results have certified=false.

## Results at different scopes

**Previously exposed, privileged design metadata.** The XVIII five-panel simulator supplied source, target, true alignment and independent upstream channel for a targeted-query diagnostic. No true coefficient was passed to the estimator. The last (sensor filtering) panel explicitly fails the observation contract. This is not autonomous lag learning. Both the estimator and the reference get the same aligned query; OLS deliberately does not use Z. In mixed systems mean absolute slope error was 0.078 vs 0.244 OLS and the interval covered the true slope on 80/80 vs 3/80; 77 vs 75 correct semantic direction decisions, zero wrong either way. In common-only controls it made one correct within-margin decision, 79 abstentions and no wrong decisions versus 1 correct, 44 abstentions and 35 wrong OLS. In direct-only controls it issued 78 vs 80 correct, and abstained twice. Strong-IV point estimates are identical to a just-identified Wald fit; this is not an improvement over Wald estimates. See the full [receipt](causal_instrument_exposed.json), including timing and equal-persistence results.

**Internally independent W6.** The frozen-estimator cohort yielded 68/80 correct conditional decisions, 12 abstentions and no wrong, vs equally informed IV-Wald 70/80 with no wrong and four-family OLS comparator 56/80 with 20 wrong. All 20 observational-equivalence controls kept uncertainty. There is no demonstrated accuracy gain over the strongest matched informed comparator. The evaluator, not the estimator author, controlled this scoring; not external certification.

**Predeclared development stress of weak instruments.** In 3,840 systems with varied sample size, instrument strength and endogeneity, the same signed-probe input went to both AR and HAC-Wald. Candidate bytes remained unchanged. Numerators below are out of 768 per row. Counts for wrong are among all 768, not only finite estimates. No response-guided adjustment of this candidate.

| First-stage loading | True slope in AR / Wald interval | AR non-bounded-single-interval | Finite decisions AR / Wald | Wrong AR / Wald |
|---|---:|---:|---:|---:|
| 0 | 757 / 689 | 753 | 2 / 40 | 2 / 40 |
| .025 | 756 / 700 | 748 | 1 / 31 | 1 / 31 |
| .1 | 759 / 745 | 491 | 8 / 12 | 0 / 6 |
| .4 | 754 / 749 | 1 | 277 / 227 | 1 / 0 |
| 1.2 | 760 / 758 | 0 | 584 / 594 | 0 / 0 |

At zero loading the paired inclusion-rate difference is +8.85 percentage points (95% system bootstrap +6.77 to +11.07). The price is an almost always unbounded effect set. The two false decisions in the zero-loading group are particularly important: no data-only nominal confidence test certifies relevance. The intervals cover by admitting uncertainty, **not** by recovering causal truth. At high strength the advantage is inconclusive. The strongest affirmative claim is improved weak-probe uncertainty calibration under this simulation; not superiority in graph recovery, deployment, clinical or operational actions. [Protocol](causal_weak_iv_design.json) · [per-cell results](causal_weak_iv_exposed.json).

## Reproduction

From the repository root with NumPy, SciPy and test dependencies:

    python -m scripts.genesis19_instrument_replay
    python -m scripts.genesis19_weak_iv_stress
    python -m pytest -q tests/test_genesis18_hidden.py tests/test_genesis18_delay.py tests/test_genesis19_instrument.py

On the cloud Linux CPU the indicated tests passed 14/14 (4 candidate, 10 inherited). Source-byte SHA-256 of scripts/genesis19_instrument.py: 006de3725de586c3bad28bec6c5b4631e7df5744443acbe0bac0b316f5373f98. The adverse design was frozen at fc3f3ee85e21881cc1a840e39c7572b63e0fcea0029b432ea85f6078a44c6524 before its inputs were generated. Reproduction requires no network, paid model, operational actions or external services. This is not a Windows execution receipt.
