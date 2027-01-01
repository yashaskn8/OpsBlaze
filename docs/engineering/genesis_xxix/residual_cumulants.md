# Higher-order residual constraints for conditional DAG-family support

**Optional exact-population synthetic research only.** This procedure tests an observed acyclic linear structural-equation family with independently justified mutually independent disturbances, complete candidate graphs, exact normal population covariance, bounded symmetric fourth cumulants and bounded incident mean shifts. It neither infers those assumptions from raw telemetry nor certifies causation, sensor authenticity, production graph truth or operational actions. Invalid, unverified hidden/omitted models remain unresolved. The existing runtime and production defaults are unchanged.

## Why the historical passive score cannot be solved merely by graph search

Read-only audit of the exact published baseline [Genesis XVIII SCM report](../genesis_xviii/scm.md) and [conditional evidence analysis](../genesis_xx/conditional_evidence.md) at main 5f15f9d:

- Historical passive challenge: 69/576 supported correct conclusions, 507 abstentions, 144 truncated graph searches, and 430 correct shifted-site sets. The latter measures shifted sites, not independent local root attribution.
- There are 192 shared-driver cases among the 576. The published unconditional correct metric specifically requires identifiable status and correct selection on a non-shared case. Even identifying every eligible non-shared case while correctly withholding every shared-driver independent attribution would cap this exact historical score at **384/576 (66.67%)**, before other genuine ambiguities. Reporting 95% on the unchanged denominator with this scorer and zero unsupported shared attributions conflicts with its definition. Do not silently change the denominator.
- An exposed new-seed stock 576-panel replay had 406 latent-ambiguity and 119 graph-ambiguity abstentions (counts overlap); broader covered-arrow class traversal without weakening the veto added no supported results. Thus some issues are implementation/exploration limits, but a major obstruction is observational equivalence/latent uncertainty.
- In a concrete two-node Gaussian case, both directions admit covariance [[1,.5],[.5,1.25]] and the identical observed mean change (1,.5). If X→Y with coefficient .5, local mechanism mean change is (1,0). If Y→X with coefficient .4, it is (.8,.5). Both have independent Gaussian residuals (variances 1/1 and .8/1.25 respectively), and both exhibit zero fourth cumulants. A correct algorithm cannot uniquely distinguish local support from those supplied observations alone. The model below preserves this ambiguity.

Higher-order population information can distinguish some covariance-equivalent families when the disturbances are non-Gaussian and independent-noise assumptions actually hold. It cannot resolve arbitrary unknown latent alternatives, Gaussian-equivalent cases or an omitted mechanism. It does not change the 69/576 historical result.

## Exact conditional architecture

For every externally declared candidate DAG, regress each node on its declared parents using the exact normal population covariance in rational arithmetic. This determines candidate residual map W=I−B. Reject only when exact residual covariance contradicts independent disturbances. Exact covariance means supplied exact rational entries (including strings such as 1/3) or exact binary population values; a rounded noisy empirical covariance cannot simply be asserted exact.

For observed fourth cumulant tensor K and independently justified componentwise bounds E, every true population tensor is symmetric. Intersect bounded estimates of permuted entries to represent a single common unknown tensor. For candidate W, every mixed residual fourth cumulant must vanish if disturbances are mutually independent. Scalar fourth cumulants also obey kappa4 >= -2 variance^2, by Jensen's scalar fourth-moment inequality. Exact rational multilinear contractions compute each necessary condition.

- **Covariance-only comparator:** retain every covariance-admissible DAG; identical exact shift evidence and model family.
- **Strong same-information marginal comparator:** using the same fourth moments, retain every DAG if each mixed residual cumulant can individually equal zero within its bounds (and scalar lower bounds are possible).
- **Joint candidate:** require one shared true fourth-order tensor within supplied bounds to satisfy all necessary conditions simultaneously. Build exact rational linear inequalities over unique symmetric tensor entries. Sigma and residual map remain exact. Numeric HiGHS infeasibility is only a proposal; previous exact rational Farkas/residual verification must prove contradiction against the actual finite tensor box. An unverified or failed optimization never rejects an alternative.

Fourth-order independence constraints are necessary, not sufficient for independence in unrestricted distributions. Retain every undecided alternative; any deterministic conclusion is only conditional on externally established complete, observed, independent-error model. For each surviving DAG, propagate bounded observed mean-shift values through W exactly. Only a unanimous practical positive, negative, or within-margin coefficient class across all feasible graphs is returned as a supported conditional class. Within-margin does not mean exact absence. Completeness/causal-sufficiency flags not explicitly true retain all graph alternatives and undecided effects; contradictory whole tensor budgets fail closed. No hidden graph oracle or true coefficients enter estimation.

Frozen numerical source SHA-256 10398c16615d2abf3e47c0b1af127da101cdff4a1e7206851ff301ccf00c3183. Separate scope wrapper requires independently justified exact covariance, bounded tensor and mean error, linear mechanism, independent noise, exhaustive candidate family and fully observed scope references/declarations. It does not authenticate references or determine if the real world satisfies assumptions. Wrapper SHA-256 ce2259f28f8a37f328e7a8363d9bdc52058d1f6b4aa95d136e24001d6c9872ba. Size cap five nodes, at most64 candidate DAGs; every response uses certified=False. No runtime modifications, new mandatory dependencies or live probes.

## Disclosed matched exact-population controls

Forty supported modeled synthetic SEM systems (140 coordinates), and 16 additional explicitly hidden/unresolved or incomplete-family controls. True coefficients, graph labels, shift masks and actual tensor perturbations remain grader-side. Supported family enumerates all complete order-DAG alternatives on permuted 3/4 nodes, with true graph included, dyadic structural coefficients/variance, varied fourth cumulants, Gaussian exact null cumulants and calibrated fourth/mean error. This is exact population synthetic input; no finite-sample cumulant calibration has been demonstrated in deployed telemetry.

| Supported stratum | n systems | Covariance decisive coords | Marginal fourth | Joint fourth |
|---|---:|---:|---:|---:|
| Strong non-Gaussian | 8 | 12 | 28 | 28 |
| Mixed kurtosis | 8 | 11 | 27 | 27 |
| Bounded fourth uncertainty | 8 | 10 | 11 | 24 |
| Gaussian | 8 | 12 | 12 | 12 |
| Bounded mean shift | 8 | 11 | 28 | 28 |
| **Total** | **40** | **56** | **106** | **119** |

All supported methods had zero wrong practical class decisions, zero true-graph exclusions and zero incorrect complete supports. Exact whole signed-practical support recovered 0→23→27 of40; exact graph equality recovered 0→23→25 of40. Correct positive/negative effect signs (excluding practical-null) were 56→58→60, so much of the full-support improvement resolves formerly uncertain near-null local sites, not new positive causal edges. On the bounded fourth-error stratum alone, same-information marginal11/28 → joint24/28 (+13), complete support0→4/8 and exact graph0→2/8. An additional52 candidate graph alternatives were rejected only by verified shared-tensor constraints. Gaussian cases retained genuine equivalence; all16 explicit hidden/incomplete controls remained undetermined and retained their supplied graphs.

The covariance comparison illustrates additional controlled higher-order moment information. The strongest same-information comparison is marginal106→joint119 (+13), not covariance56→119. CPU0.66s covariance,9.10s marginal,12.88s joint in this disclosed synthetic laboratory batch. No actual calibrated fourth-moment measurements, external causal-sufficiency proof or original historic 576-panel recovery were obtained.

[Per-case inputs/oracle hashes, outcomes and CPU receipts](cumulant_dev.json). Independent evaluator controls distinct fresh supported and invalid-scope panels; no post-freeze retuning.

## Reproduction

    python -m scripts.genesis29_cumulant_eval
    python -m pytest -q tests/test_genesis29_residual_cumulants.py tests/test_genesis26_affine_moment_bounds.py tests/test_genesis22_orthant_bounds.py tests/test_genesis21_moment_bounds.py

26 focused local tests passed. In particular, a two-node exact moderate fourth-error example has both covariance-equivalent DAGs satisfying individual marginal fourth constraints, while joint exact tensor contradiction excludes reverse but retains true graph and local support. Tests preserve Gaussian ambiguity, exact non-dyadic rational covariance, incomplete/hidden scope, uncertain mean shifts, inconsistent tensor symmetry and corrupted numerical infeasibility proposals. None is an operational causal certificate or replacement for passive graph coverage.

## Independent fresh exact-population qualification

The internally independent evaluator completed 48 separately constructed systems, of which 40 declared eligible systems have 140 coefficient coordinates (39 genuinely above-margin signed effects); eight unsupported systems remain separate. All methods received identical exact covariance, graph family and bounded shifts; the marginal and joint methods additionally received identical bounded fourth-moment tensors. All independently checked graph memberships and marginal polynomial contractions matched the independent mathematical oracle.

| Independent eligible metric | Covariance only | Marginal fourth (strong same-info) | Joint fourth |
|---|---:|---:|---:|
| Correct decisive practical coordinates /140 | 74 | 116 | **137** |
| Correct signed coordinates /39 | 25 | 34 | **38** |
| Complete correct local practical support /40 | 14 | 29 | **38** |
| Unique correct graph /40 | 0 | 21 | **29** |
| Wrong decisions / true graph exclusions | 0/0 | 0/0 | 0/0 |

The frozen joint method thus improves on the strongest same-information marginal comparison by 21 decisive coordinates, nine complete support sets, eight unique graphs and four signed effect coordinates. In the independent bounded noisy fourth-moment subgroup alone (12 systems/42 coordinates), exact support improved 1→10, correct unique graphs0→8 and decisive coordinates18→39. All eight unsupported systems remained unknown. In the Gaussian controls, seven actual null support sets can be resolved without identifying a nonzero Gaussian cause; graph alternatives stayed ambiguous. CPU 4.98 seconds marginal versus 8.81 seconds joint on this fresh internal synthetic qualification. No unsupported certifications were issued. This is a genuine scoped same-information higher-order moment constraint gain within the declared exact-population independent-noise family. Exact covariance and externally justified cumulative moment/causal-sufficiency calibration were inputs, not achieved in actual telemetry. It is **not** an improvement on the original passive 69/576 or a claim of operational causal graph accuracy. No runtime/default promotion.
