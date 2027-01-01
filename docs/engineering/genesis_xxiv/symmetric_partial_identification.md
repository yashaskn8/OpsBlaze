# Symmetric Gram uncertainty: stronger joint outer bounds and ambiguity witnesses

**Optional controlled research; no runtime/default modification.** The previous exact-checked orthant enclosure intentionally relaxed a symmetric Gram perturbation into row-independent perturbations. This can leave uncertainty that disappears when rows share the *same* error. But much remaining uncertainty may be irreducible under the supplied evidence itself. Three distinct finite mechanisms examine those possibilities. All results are assumption-conditioned; none identifies arbitrary causes, proves a real-world sensor calibration, certifies an edge, or authorizes action. Earlier frozen models remain unchanged.

The shared contract is `(S+D) beta = r+v`, componentwise budgets `|D|<=E`, `|v|<=e`. D is symmetric; the joint-variable and ambiguity-witness paths require the actual Gram to be positive semidefinite, with the witness path exhibiting positive-*definite* admissible examples. The independently justified error budget must include sampling, calibration/correlated proxy measurement, residual/omitted-mechanism error, and agreed lag basis; no unknown effect is silently set to zero. Optional declared structural inequalities are not data-derived and must be justified independently.

## Two distinct tightenings

**Shared symmetric support directions.** For every real vector z, a feasible world obeys
`|z'(S beta-r)| <= sum_i Eii |zi betai| + sum_{i<j} Eij |zi betaj + zj betai| + sum_i ei |zi|`.
This captures single symmetric off-diagonal errors contributing to two response equations. Within each sign orthant, rational affine upper chords over previously verified boxes bound the absolute sums. Fixed pairwise/multi-row directions and numerical separation-oracle proposals add mathematically valid necessary inequalities; one re-evaluation tightens chords over the smaller verified box. Retain every orthant unless a verified infeasibility witness excludes it. Numerical LP solutions propose duals only; the prior rational dual and residual correction verifies actual bounds. The support-direction family is finite and may be loose. Unresolved or oversized cases retain conservative earlier bounds. Source SHA-256 `d86a16ee578056e2abf78aa2bdcf22fdc5f3a4639c38222edd0a2a6a8511deb0`.

**Explicit symmetric Gram and product variables.** The second candidate uses actual shared D_ij variables and separate products D_ij beta_j joined through exact rational McCormick outer constraints on every finite verified interval; a symmetric D_ij appears in both response equations. Finite necessary positive-semidefinite projection inequalities `z' (S+D) z >= 0` use fixed/nominal directions. Each augmented LP includes exact feasible bounds for beta, D and products. Verify approximate LP duals with rational residual correction, so no rounded numerical result alone excludes a coefficient. Partition the largest finite uncertainty-product coordinate at its midpoint, solve both branches and retain their union. No guessed sign, coefficient, causal graph or chosen preferred branch. Unbounded or oversized prior boxes remain unresolved. Finite convex relaxation and PSD projections are not the exact symmetric feasible set; they cannot prove actual real-world calibration. Source SHA-256 `92ddbc3191a0d0dc6c0bb7095aecbb64b8c37daa8c527d4be173be1ebabac293`.

## Exact constructive ambiguity

An outer box spanning different classes need not establish actual non-identification: the interval could simply be loose. The witness helper explicitly searches a bounded deterministic list of admissible symmetric D matrices, including coefficient-sensitivity directions. Exact rational Schur elimination verifies the positive-definite true Gram. For each fixed Gram the RHS perturbation producing extreme coefficients is obtained from the sign of its exact inverse row. Check each world against the exact budget, exact equation and any externally declared constraints. A reported coordinate has two actual feasible rational worlds with distinct practical categories (negative, positive, or within the prespecified margin). It therefore cannot be uniquely classified solely from this moment contract, regardless of estimator. This is not an ordinary graph detection score and cannot be added to the decisive count. Not finding such a pair proves nothing; all other unresolved cases remain unresolved. Source SHA-256 `d465a9066b7b5a492492363b3201aba726e1087bcf41f4e27ab032ab211fc`.

## Matched disclosed evaluation

The initial 12 seeded population moments per each of the eight previous disclosed strata provide 96 systems/384 coordinates. Every compared method consumes exactly the same moment arrays, declared error budget and margin 0.10; no true coefficient enters any estimation.

| Method | Correct decisive | Wrong | Actual coefficient exclusions | Undetermined |
|---|---:|---:|---:|---:|
| Uniform | 188 | 0 | 0 | 196 |
| Exact componentwise | 203 | 0 | 0 | 181 |
| Previous exact orthants | 225 | 0 | 0 | 159 |
| Symmetric support cuts | 227 | 0 | 0 | 157 |
| Joint variables and split | 228 | 0 | 0 | 156 |

Small incremental gains (+2/+3 correct outcomes vs strongest orthant) are **not** a major coverage breakthrough. Sum-width ratios averaged over 71 fully finite same-information systems: 0.88566 symmetric/orthant and 0.87809 joint/orthant. The local CPU measurements on this cohort were 12.29 s prior vs 54.49 s symmetric and 13.39 s prior vs 43.78 s joint in separate matched runs. These are Linux laboratory timings under shared workloads, not production/Windows claims. The weak proxy and large correlated-error strata remain wholly unresolved. Do not promote either slower approach by default. [Symmetric aggregate with full-record digest](symmetric_dev.json) · [Joint aggregate with full-record digest](joint_dev.json). Deterministic inputs and outputs are hashed; seeded procedures reconstruct them.

The exact constructive search on disclosed development systems found actual ambiguity for **93/159** previously unresolved orthant coordinates (58.49%), with zero contradictory prior decisive results. In particular cancellation 8/8, bounded omitted confounding 37/37, common-only 10/12, overlapping 3/6, weak proxy 13/48, correlated large error 22/48. The remaining 66 are not shown intrinsically ambiguous by this finite search. Search CPU 5.11 seconds for all 96 panels. [Illustrative exact world pair, aggregate counts and full-record digest](ambiguity_dev.json). This is a genuine distinction between irreducible ambiguity under supplied bounds and an incomplete estimator, not increased decisive coverage.

## Test and reproduction boundary

    python -m scripts.genesis24_symmetric_eval
    python -m scripts.genesis24_joint_eval
    python -m scripts.genesis24_ambiguity_eval
    python -m pytest -q tests/test_genesis24_ambiguity_witness.py tests/test_genesis24_joint_moment_bounds.py tests/test_genesis24_symmetric_bounds.py tests/test_genesis22_orthant_bounds.py tests/test_genesis21_moment_bounds.py

25 selected exact proof and inherited tests passed. The tests replay independent rational perturbation oracles (243 two-dimensional combinations each), known joint feasible witnesses against all derived McCormick/PSD inequalities, support-function validity, corrupt numerical multipliers, weak unbounded fallback, contradictions and multiple explicit rational worlds. No new mandatory dependencies: relies on existing NumPy/SciPy and Python standard Fraction. All candidate sources frozen before independent scoring; no retuning on independently scored labels.

Independent evaluation on 80 separately constructed PSD panels (315 coefficients) recovered 107 decisive components with the componentwise method, 126 with the exact orthant method, and 129 with symmetry support cuts; no wrong decisions or exclusions, 202 finite targets in each arm. CPU totals 0.15, 15.31 and 75.04 seconds respectively. A distinct 36-panel low-rank family (126 coefficients) recovered two decisions for each of componentwise, orthant and joint variants, with 24 finite targets and no wrong/excluded true coefficients. CPU 0.05, 6.40 and 8.39 seconds. Joint constraints therefore did not improve this separate independent population. Ambiguity witnesses from disclosed development are not new unseen coverage.

Independent constructive replay on a deterministic subset of the sealed moment panel (20 systems, 78 components) used **the same practical margin 0.1** for both methods. Of 49 undecided coordinates, 41 had explicit opposing-class pairs (82 rational SPD worlds). Exact independent determinants, equations, bounds and structural admissibility checks passed; zero contradictory decisive outcomes. The initial evaluator mistakenly used margin=0 for the prior and .1 for witnesses, yielding 11 apparent contradictions; correcting only the comparison contract removed them. This is evidence of conditional non-identifiability, not accuracy or coverage improvement.
