# GENESIS XXX — stable-regime and sixth-order residual evidence

## Scope and frozen candidate

Source SHA-256: `4e8709f8f7a2e11f3ff1e1113641a1fe315a4b4ea5301c8688b0877d83262e28`.
Base OpsBlaze commit `ae636671f7b2797f11ce41eafa9a6379b938951b`. This opt-in,
offline research method does not alter production defaults or claim an
operational causal certificate. It uses the previously verified exact rational
fourth-moment graph filter, not a point graph ranker.

Required evidence: a fully observed acyclic linear independent-disturbance
family that includes every candidate; exact positive definite *population*
covariance and calibrated error bounds for fourth/sixth population cumulants
and mean change; for additional regimes, externally justified unchanged
structural coefficients, with no claim that this is automatically known from
observational traces. No latent confounding admitted. Caller declarations are
not authenticated evidence. No finite-sample covariance is assumed exact.
Fourth-only input supports up to five observed variables; sixth input up to
four, ≤64 DAGs and ≤8 additional regimes. Conditional necessity tests do not
establish arbitrary-model completeness or global causality.

Prior art includes [LiNGAM](https://www.jmlr.org/papers/volume7/shimizu06a/shimizu06a.pdf)
and [regression invariance across environments](https://proceedings.neurips.cc/paper_files/paper/2017/file/62889e73828c756c961c5a6d6c01a463-Paper.pdf).
These assumptions are known; the contribution here is a bounded exact
contradiction filter using shared cumulant intervals and explicit competing
graph alternatives, not a claim of mathematical novelty.

## Mechanism

* For a fixed DAG, baseline covariance identifies the parent regression
  matrix W using exact arithmetic. Each extra regime must separately admit
  the same DAG and the exact same W. Independent fitting alone can retain a
  DAG with changing coefficients; the candidate rejects it when externally
  justified invariance is contradicted. Common scaling is not sufficient.
* A zero fourth cumulant is not evidence of Gaussianity. For the symmetric
  law with mass 2/3 at zero and 1/6 at each ±sqrt(3), variance=1, fourth
  moment=3, sixth moment=9, fourth cumulant=0, sixth cumulant=−6.
* Mixed sixth residual cumulants must be zero under independent noise.
  Marginal contraction interval checks are necessary but fail to impose a
  common tensor. With A=W⁻¹, all observed sixth cumulants are expressions
  sum_j kappa6_j * product(A[i,j] for i in coord); one shared diagonal
  coefficient vector must satisfy every supplied tensor interval. This exact
  parameterization reduces the joint feasibility problem to n unknowns.
  Numerical LP infeasibility proposes a contradiction; only a checked exact
  rational bound eliminates a graph. No univariate sixth bound assumed.
* Agreement across all retained graphs identifies practical signed local
  mean changes. Within-margin classification is not exact null; uncertainty
  is retained. The candidate always emits certified=False.

## Authored development, not unseen results

40 complete exact population programs (100 coordinates), 8 per family;
all residual distributions have known even moments (Gaussian, or a
finite symmetric spike law). Bounded sixth tensor errors are explicitly
applied. All methods compare identical DAG family and mean-shift margin.

| Method | Correct decisive coordinates | Complete correct support | Exact unique graph | False decisions / true graph exclusions | CPU s |
|---|---:|---:|---:|---:|---:|
| Prior joint fourth, no extra measurements | 52/100 | 8/40 | 8/40 | 0/0 | 1.104 |
| Independent regime fits + marginal sixth | 70/100 | 20/40 | 20/40 | 0/0 | 3.874 |
| Invariant coefficients + marginal sixth | 82/100 | 28/40 | 28/40 | 0/0 | 2.880 |
| Invariant coefficients + joint sixth | 88/100 | 32/40 | 32/40 | 0/0 | 3.241 |

Strongest equal-information ablation: in the bounded-sixth subgroup,
joint constraints improved 4→8/8 exact graphs and 14→20/20 decisive
coordinates. Heterogeneous Gaussian disturbance variances yielded 0→8/8
graphs by checking warranted coefficient invariance; common Gaussian
scaling left all eight graph sets ambiguous. Extra measurements are
explicitly an informational change from prior fourth-only baseline.
All 23 scoped authored tests pass; first expanded test run 22 pass/1
failure due to missing test-only NumPy import, then corrected test fixture
and rerun 23/23. Frozen algorithm bytes unchanged. Ruff passes.

## Exact remaining ambiguity witness

The population Gaussian covariance [[1,1/2],[1/2,5/4]], observed change
(1,1/2) admits X→Y with coefficient 1/2, noise variances (1,1), local
shift (1,0), and Y→X with coefficient 2/5, variances (4/5,5/4), local shift
(4/5,1/2). Every common-scaled regime has the same W in both worlds, and
all fourth/sixth cumulants vanish. Both worlds are independently Gaussian
with indistinguishable observations. Both graphs remain feasible, and
the second site's local effect remains undetermined. This is a concrete
exact rational witness of remaining non-identification, not an
algorithmic error.

No revision of the original historical supported passive causal coverage
69/576 (11.98%). Its conditions do not supply exact additional population
statistics or verified stable mechanism; do not conflate the metrics.

## Independent controlled evaluation (separate cohort)

The evaluator froze 36 fresh systems before candidate access: 30 eligible exact-population systems with 98 coordinates and six unsupported controls, all six unresolved. It independently contracted exact residual cumulant polynomials and checked graph membership, including independent numerical joint-feasibility verification. All complete; zero incorrect decisions and zero exclusions of the true graph.

| Exact complete conditional decision | Prior fourth-only | Same extra evidence, independent regime | Stable invariant + marginal sixth | Stable invariant + joint sixth |
|---|---:|---:|---:|---:|
| Local support /30 | 12 | 20 | 22 | 25 |
| Unique graph /30 | 1 | 13 | 17 | 22 |

Correct decisive coordinates improve 87→90/98 against strongest same-information comparator; signed decisions remain 29. In the bounded noisy sixth-moment ten-case family, exact support increases 7→10 and unique graphs 5→10. Five common-scale Gaussian controls retain graph ambiguity under all methods and two support sets are resolved; scale regimes alone carry no orientation information. The extra supplied population moments and stable mechanism assumptions are necessary; this is not a raw historical passive improvement or causal certification. It does not replace prior independent 29/40 fourth-order graph metric, which measured a different cohort. Frozen source SHA-256 `4e8709f8f7a2e11f3ff1e1113641a1fe315a4b4ea5301c8688b0877d83262e28`.
