# GENESIS XXXI: bounded covariance family (research candidate)

Frozen source SHA-256 `5bf6d945f0115801b16382e6b344379eb384bf71255dc6349b575d9b8b84ca3d`.
Baseline `65bd49376fdcd41f56c55694acadd83ae7506a1d`. Separate opt-in
offline experiment; no change to production behavior. Exact population
covariance is not assumed, but valid externally calibrated simultaneous
covariance intervals are still necessary. Declared family must be exhaustive
within the fully observed linear acyclic independent-disturbance model
(no hidden common causes). Multiple regimes additionally require genuinely
invariant structural coefficients. Caller flags do not authenticate these
premises or yield a certificate.

## Method

* Intersect all symmetric entry intervals. Every world is represented by
  shared variables; exact entries become constants. Every admissible
  population covariance is positive definite, so all principal minors must
  be positive.
* Each DAG node has a parent regression coefficient vector from Cramer's
  rule: beta_j=N_j/D where D is its positive parent principal minor.
  For every non-parent non-descendant k, local Markov residual covariance
  requires S_ik D−sum_j N_j S_jk=0. Across invariant regimes, same
  coefficient requires N_j D'−N'_j D=0. These are polynomial necessities,
  not sufficient conditions for an arbitrary observational world.
* Exact rational monomial interval arithmetic supplies a safe full-box
  comparator. The contractor isolates linear variables p=xA+B, narrows
  x inside interval −B/A when A excludes zero, and rounds outward at
  36-bit dyadic resolution. Shared-variable constraints are reapplied
  three times. Finite box subdivision retains all unresolved or
  unexamined boxes. Every rejected graph must have all boxes
  eliminated by an exact necessary condition.
* Practical local mean shift classification uses inequalities on
  numerator ± margin*positive denominator. Uniform agreement across
  retained graph boxes is required; sign or within-margin ambiguity
  remains undetermined. Certified is always false.

Bounded to dimension ≤4, ≤3 regimes, ≤64 DAG alternatives and 1–128 leaves
per graph (default24). Externally calibrated population uncertainty sets
are inputs: the method does not estimate their validity, calibrate them
from limited sample size or assume every interval perturbation admissible.

## Authored development (not unseen)

24 true Gaussian exact worlds, 64 coordinates, 8 each:
known sparse skeleton, stable heterogeneous covariance regimes, common
Gaussian scaling. Each exact world checked to be inside every declared
interval. All methods use identical information. Max 16 leaves per graph.

| Method | Correct decisive coordinates | Complete support | Unique true graph | Wrong decisions/true exclusions | CPU s |
|---|---:|---:|---:|---:|---:|
| Full-box polynomial bounds | 32/64 | 1/24 | 1/24 | 0/0 | 0.258 |
| Shared equality contractor only | 32/64 | 1/24 | 1/24 | 0/0 | 0.986 |
| Shared contractor + subdivision | 33/64 | 1/24 | 1/24 | 0/0 | 18.845 |

The extra 1778 box examinations yield one additional correct coordinate,
no additional complete support or graph. This is not a production-worthy
advance. Preserve negative result rather than treating exact arithmetic
or expanded search as improved causal accuracy. 18/18 scoped authored
tests pass; Ruff passes.

## Unidentifiability witness

Exact Gaussian covariance [[1,1/2],[1/2,5/4]] and observed mean change
(1,1/2) fit both forward coefficient 1/2 and reverse coefficient 2/5,
including any positive common-scaled covariance regime. Both worlds
retain the same stable structural coefficients across regimes, with
different local shift at the second site. Any uncertainty interval
containing this exact covariance also contains these indistinguishable
worlds. Zero-width limiting control explicitly returns both graphs and
an undetermined second site. Widened uncertainty cannot justify
eliminating either. Historical passive coverage 69/576 remains unchanged.

## Independent bounded-covariance outcome: reject material gain

24 fresh source-isolated systems (20 eligible, four unsupported withheld) completed. Same supplied uncertainty box, DAG family and structural assumptions: marginal full-box polynomial bounds versus contraction versus contraction+joint subdivision. Correct decisive coordinates 23/60→23/60→26/60; correct signed sites 5→5→7; complete supports 4/20→4/20→5/20; unique graph 0/20 in all arms. All retain 145 competing graph alternatives, zero wrong decisive decisions and no true-graph exclusions. CPU 0.708→1.268→31.43 seconds. This independently confirms no practical graph-identification improvement under these bounds. Extra computation barely improves support and must not be promoted as an operational engine. No historical score rewrite. Frozen source hash `5bf6d945f0115801b16382e6b344379eb384bf71255dc6349b575d9b8b84ca3d`.
