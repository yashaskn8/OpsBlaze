# Causal localization and evidence for independence

**EXPOSED_REGRESSION_ONLY.** These Windows development replays use the [published XII.2 baseline](https://github.com/yashaskn8/OpsBlaze/tree/66f0e56f80325d8f1c24b9430c8cdf3b7e62d3c8), [original simulator](../../../scripts/genesis11_eval_suite.py#L63), [case definitions](../../../scripts/genesis12_eval_suite.py#L53) and [committed seed digests](../genesis_xii/design.json). They are synthetic, correlated within each simulated system, and unsuitable for independent qualification. See [full replay](scm_replay.json) and [initial pilot](scm_replay_initial.json).

## What the solver can conclude

The [opt-in solver](../../../backend/investigator/scm_solver.py#L698) distinguishes a measured shift from evidence supporting an independent origin. Existing mode defaults and the [runtime switch](../../../backend/investigator/runtime_causal.py#L1304) stay unchanged. This experiment has no adapter that can authorize, perform or attest an intervention.

Let structural innovations in a window be e(t). For shifts b, independent local changes produce e(t) + b. One unobserved input equal to 1 throughout the window with node loadings b produces the same e(t) + b. Applying any fixed DAG equations to those innovations gives identical observed paths for the same draws. More rows of that same constant regime do not distinguish these models. A variable shared input can instead add directional variance. Weak empirical correlation in a short window cannot exclude either mechanism. This construction shows a specific equivalence and does not establish that any historical miss is irreducible.

- [Location scoring](../../../backend/investigator/scm_solver.py#L537) compares parent models with the same normalized Student-t log likelihood and BIC penalty. The incumbent mixed an unnormalized Gaussian objective with a normalized heavy-tail objective. All fits use normal training rows only. Block seams discard the first lag row independently.
- Five location iterations operate on AR-whitened innovations with the corresponding constant-shift loading. The approximate variance adds inverse location information and design leverage once, then incorporates between-model dispersion by total variance. The old heavy-tail path projected the effect and inflated its variance. This can attenuate a real intervention when its parent also moves.
- Intact normal blocks supply empirical maxima across nodes. A second Gaussian Bonferroni floor is conservative. A rank below the resolution of the calibration count returns insufficient evidence. This analysis assumes representative exchangeable reference blocks. Arbitrary temporal drift invalidates that assumption.
- [Signed factor evidence](../../../backend/investigator/scm_solver.py#L575) projects clipped median-centered innovations along the signed shift direction. The reported tail rank and half-window agreement describe common variation. Selection uses the data, so this rank is neither an independent test nor a causal posterior.
- [Partial identification](../../../backend/investigator/scm_solver.py#L602) retains tentative localized nodes, identifies plausible common and separate explanations and refuses to assign arbitrary posterior mass to them. The listed alternatives illustrate the ambiguity. They are not an exhaustive partition of all mixed latent and observed mechanisms.
- A positive simultaneous certification requires one observed block for each proposed mechanism, a restored target compatible with baseline, unchanged significant shifts at other candidates, no new significant shifts, and no contradictory common variation. The consistency check uses estimated errors and a practical half-effect tolerance. It cannot verify experimental provenance.

Single localized shifts are conditional on a valid graph and no unmeasured single-node cause. A missed second member can still leave a singleton. A true null and an undetectably weak shift can also be observationally indistinguishable. A zero count of unsupported joint conclusions offers no absolute guarantee.

## Matched endpoints

| Population | Endpoint | Exact | Coverage | Selective accuracy | FP | FN | Abstentions | Precision | Recall | F1 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Mechanism | XII shifts | 1096/1152 | 100.00% | 95.14% | 54 | 5 | 0 | 96.59% | 99.67% | 98.11% |
| Mechanism | XIII shifts | 1126/1152 | 100.00% | 97.74% | 25 | 1 | 0 | 98.40% | 99.94% | 99.16% |
| Mechanism | XII causal | 1075/1152 | 97.05% | 94.19% | 53 | 28 | 34 | 96.46% | 98.10% | 97.27% |
| Mechanism | XIII causal | 594/1152 | 49.22% | 99.12% | 4 | 1097 | 585 | 98.95% | 25.48% | 40.52% |
| Stress | XII shifts | 685/720 | 100.00% | 95.14% | 27 | 10 | 0 | 97.98% | 99.24% | 98.61% |
| Stress | XIII shifts | 704/720 | 100.00% | 97.78% | 15 | 1 | 0 | 98.88% | 99.92% | 99.40% |
| Stress | XII causal | 678/720 | 99.03% | 95.09% | 27 | 24 | 7 | 97.96% | 98.18% | 98.07% |
| Stress | XIII causal | 235/720 | 32.92% | 99.16% | 1 | 1203 | 483 | 99.15% | 8.86% | 16.27% |
| XII disjoint | XII shifts | 548/576 | 100.00% | 95.14% | 24 | 7 | 0 | 96.94% | 99.09% | 98.00% |
| XII disjoint | XIII shifts | 560/576 | 100.00% | 97.22% | 18 | 0 | 0 | 97.71% | 100.00% | 98.84% |
| XII disjoint | XII causal | 547/576 | 99.48% | 95.46% | 22 | 11 | 3 | 97.18% | 98.57% | 97.87% |
| XII disjoint | XIII causal | 280/576 | 48.79% | 99.29% | 2 | 582 | 295 | 98.94% | 24.22% | 38.91% |

For shift localization the grader compares old anomaly nodes against new localized nodes. It counts both affected sites in shared-driver cases. For causal assessment it compares both versions' selected nodes against independent roots and credits explicit safe withholding in the 32 shared-driver cases under the old exact metric. Selective accuracy excludes abstentions. Each missed independent root contributes a false negative even when the solver withholds. Unsupported shared certifications are reported separately from root-level false positives. A change in coverage cannot be read as a change in point localization.

The shift estimate improved from 1,064 to 1,094 exact sets among the 1,120 mechanism cases without a latent driver. Extreme shifts improved from 128 to 140 of 144 and Laplace shifts from 137 to 144 of 144. The weak dual family **regressed from 139 to 136 of 144**. The t3 autoregressive family stayed at 142/144 and the unseen arctangent family stayed at 141/144. These are exploratory paired counts, with no significance claim. In the disjoint replay one abstention on a null case receives exact credit for an empty selected set under the historical scoring rule. The recorded selective numerator excludes it.

## Investigation of the ten unsupported certifications

System IDs are one-based within the original latent family. All ten retained nodes 2 and 5. Six had a latent flag but fell below the old multiplicity cutoff. Four had no flag. Even the two smallest empirical residual correlations, approximately 0.27 and 0.11 in systems 5 and 12, coexisted with variance increases. The new observation-only conclusion in every one of these ten is unresolved.

| System | Legacy flag | Legacy log BF | Leading residual eigenvalue | 24-row factor rank | 96-row factor rank |
|---:|---|---:|---:|---:|---:|
| 5 | No | -0.8628 | 1.9031 | 0.025 | 0.025 |
| 8 | Yes | 0.5218 | 3.4756 | 0.025 | 0.025 |
| 12 | No | -1.4008 | 1.6972 | 0.025 | 0.025 |
| 14 | Yes | 0.0255 | 3.06 | 0.025 | 0.025 |
| 17 | No | -0.0352 | 3.1267 | 0.025 | 0.025 |
| 20 | Yes | 0.7934 | 3.2069 | 0.025 | 0.025 |
| 26 | Yes | 0.7576 | 3.5834 | 0.025 | 0.025 |
| 27 | No | -0.3483 | 3.3041 | 0.025 | 0.025 |
| 29 | Yes | 1.0037 | 3.6812 | 0.025 | 0.025 |
| 31 | Yes | 0.8419 | 4.8425 | 0.025 | 0.025 |

## Additional information and its cost

The [development extension](../../../scripts/genesis13_scm_replay.py#L69) reuses all 32 original simulated systems. System-specific follow-up randomness is isolated from the historical draw stream. The passive arm adds 72 incident rows and uses 39 new 96-row calibration windows. The separate restoration arm uses two 24-row observations chosen by the largest standardized marginal median shifts. Neither solver receives the intervention truth or labels. Both see the same two requested windows. The paired constant-input and independent worlds share the exact initial sample. Under a valid local restoration, a shared driver continues, while the independent world's targeted exogenous shift clears. The historical generator's two terminal sites permit this construction without simulating a descendant response. These are simulated, authorized-design assumptions only. No actions were requested from any external system.

At 96 rows the legacy solver withheld all 32 stochastic shared pairs, resolving its ten short-window failures in this extension. All 32 stochastic controls had an elevated directional variance in both halves and a tail rank of 1/40 at both lengths. This apparent ceiling deserves caution. A strong factor with fixed loadings was built into this family, the rank cannot fall below 1/40, and the projection direction was estimated after localization.

| World, 32 systems each | Legacy nonempty with observation only | Legacy restoration consistency | Candidate independent certifications with restorations |
|---|---:|---:|---:|
| Variable shared cause | 10 | 0 | 0 |
| Constant shared cause | 32 | 0 | 0 |
| Separate shifts | 32 | 31 | 26 |

Both restoration methods avoided unsupported independent claims here. The candidate identified 26/32 legitimate pairs (81.25%) and withheld six. **The simpler matched consistency check recovered five more pairs.** The evidence supports collecting discriminating observations. It does not establish superiority for the candidate certification rule. Both methods could be wrong when the experimental design fails.

For equal-information comparison the legacy consistency check requires both requested nodes in the initial selected set and exactly the other node after each restoration. This extra comparator is a grader-side construction. The published baseline itself lacks a restoration interface. The passive and active arms have different information budgets and cannot be compared as equal-cost policies.

## Failures and remaining risks

The [initial run](scm_replay_initial.json) removed unsupported simultaneous certifications but substantially reduced causal coverage. An adversarial clamped sensor initially passed. A separate insufficient-calibration test also exposed a missing evidence request. Both failures are covered in [the final tests](../../../tests/test_genesis13_scm.py). A constant sensor now fails restoration, but forged noisy observations, an intervention that silently suppresses a common input, and changes of operating regime can still mimic a successful result. Use only independently authorized, provenance-checked observation windows. Cached model history remains a trusted input. Comparing topology and medians is a consistency check and does not authenticate the fit.

The localizer targets sustained additive shifts. Pure variance changes, arbitrary nonlinear extrapolation, unmodeled topology and missing channels remain open. More evidence is needed for independent origins. The coverage loss rules out replacing the existing default on this evidence.

## Reproduction

From the repository root with the original local seed file, use the native virtual environment. Missing historical seed inputs prevent exact replay. The script verifies their commitments and checks the legacy exact count in each family against [published results](../genesis_xii/suite_results_xii2.json). It stores aggregate diagnostics and simulated control summaries only.

```powershell
$env:PYTHONPATH = (Get-Location).Path
$env:OPENBLAS_NUM_THREADS = '1'
$env:MKL_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
.venv\Scripts\python.exe -m scripts.genesis13_scm_replay --seeds .venv\g12\seeds_xii2.json
.venv\Scripts\python.exe -m pytest -q tests/test_genesis13_scm.py tests/test_genesis12_intelligence.py tests/test_genesis11_intelligence.py tests/test_genesis10_intelligence.py
```

CPU seconds in the JSON time scoring only. The incumbent reuses a precomputed calibration cache. The candidate recomputes its own joint block scores because the old cache holds a different statistic. Shared fitting, initial legacy cache construction, data generation and extension experiments are excluded. This is not an end-to-end throughput benchmark.
