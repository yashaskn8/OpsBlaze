# Conditional graph and resource recovery

All three candidates are offline experiments against `7aca2e762d96018ea5f76a3590f5ea2234b7be10`. They do not collect measurements, certify causes, change dispatch, or authorize action.

## What the original receipts establish

| Original endpoint | Receipt | Limitation |
|---|---|---|
| [Source-basis graph](../genesis_xxxii/independent_aggregate.json) | 5/27 completed, plus one capped case | Even all admitted readouts distinguished 9/28 graphs and 3/28 joint graph/support pairs. |
| [Service effect](../genesis_xxxi/resource_effects_summary.json) | 24/48 exact | The complete joint relation matched an exhaustive oracle in 48/48. In 24 cases, multiple effect supports were consistent with all evidence. |
| [Single-driver temporal point graph](../genesis_xxix/temporal_joint_sparse_independent.json) | 27/36 exact, 101 true, 5 false and 7 missed edges | Only 28 cases reached the joint fit. Eight calibration fallbacks stay in the denominator. |
| [Fourth-order signed support](../genesis_xxxi/independent_aggregate.json) | 38/40 | Requires an independently supplied complete family and moment constraints. |
| [Two-driver temporal point graph](../genesis_xxxii/independent_aggregate.json) | 19/21 | Fixed and adaptive variants tied in this subset. |

These figures were reconciled to published aggregates and the matching normalized source hashes. Private inputs and labels were unavailable for historical replay. The fourth-order and two-driver implementations remain unchanged. All figures below use disclosed development inputs, separate from historical receipts and independent grading.

## Choosing two source readings

The experimental planner (rejected and retained locally) delegates evidence validation and the complete projection to Genesis32. It optimizes a different two-step objective. First minimize the design weight of branches with multiple possible target labels, then minimize the weighted number of remaining labels, then the weighted read cost. The reported worst-case ambiguity can increase compared with minimax.

Before conditioning, each graph and support cardinality gets equal weight. Within each cardinality, supports, finite gains, strengths, common nuisance values per block, and individual integer errors are uniform. The weight of an observed interval is proportional to the number of compatible errors. Independent error choices are a planning convention. Even low-weight feasible worlds remain in the exact identification set. These weights have no field calibration.

For example, a finely partitioned probe in the unit control has six unambiguous bins out of seven but resolves only six of ten integer error assignments. A coarser probe resolves four of six assignments. The balanced planner picks the latter. A second control independently enumerates all assignments and checks the complete conditional policy for graph, support and joint targets.

| Disclosed 24-case arm | Exact minimax / candidate | Scalar pairs minimax / candidate | Source excitations minimax / candidate |
|---|---|---|---|
| Coarse graph | 24 / 24 | 44 / 43 | 42 / 43 |
| Precise graph | 24 / 24 | 36 / 32 | 30 / 30 |
| Coarse joint | 1 / 2 | 48 / 48 | 39 / 37 |
| Precise joint | 17 / 20 | 44 / 46 | 26 / 29 |

Each pair costs two samples. Both methods had zero truth exclusions and zero incomplete searches in these four model-conforming arms. The precise joint improvement used two extra pairs and three extra stimuli in aggregate. The historical 5/27 remains unchanged.

**False attestation is still dangerous.** When a sham omitted a falsely attested stimulus, both planners returned an incorrect graph singleton in 15/24 cases with zero contradictions. Explicitly ungrounded inputs withheld 24/24. Neither method issued a causal certificate. Physical intervention fidelity must be established separately.

The inherited projection and the new planning pass have separate bounded work counters, each capped at two million charged units. The planner enforces at most two future reads, 100,000 parameter assignments in the inherited projection, and 10,000 compatible worlds before signature compression. It withholds the policy on exhaustion. Work units do not bound elapsed time.

## When a resource reading cannot help

[The effect policy](../../../scripts/target_recovery_causal_resource.py) uses Genesis29's exact finite profile planner and contemporaneous controls. Every leaf has a subset of its ancestor's possible effect supports. For a node with `n` feasible profiles and `s` effect alternatives, the sum of leaf alternative counts over profiles is at most `n*s`. Equality holds exactly when every path preserves every alternative. Only then can the entire remaining subtree be skipped. Looking one step ahead can discard a useful pair of complementary readings. Checking singleton counts alone can discard useful partial identification.

One disclosed five-profile control admits either one or two units of pressure. A calibrated demand reference resolves the effect in all five profiles. Charging the remaining readings would improve exposure alone. The candidate reduces total reads from nine to five, preserving all five effect projections while exact exposure falls from five to one. This trade-off makes the policy inappropriate when exact exposure or origin is also a goal. It cannot improve passive effect identification using the same inputs. Any apparent gain over passive inference comes from extra measurements.

Reference observations require nonexposure, no spill, the same time window and verified calibration. The original 12-action, two-read, 20,000-profile, five-million-work limits and 200,000-unit individual solve limit remain. The pruning pass visits only the returned tree. No policy is published on an incomplete search.

## Separating lagged effects from colored disturbances

[The scalar temporal refit](../../../scripts/target_recovery_causal_temporal.py) runs only after an eligible joint fit. It retains the original clock, exact observations, missing-state posterior covariance and Gaussian sensor calibration. Unsupported or unresolved inputs return the original result.

For an innovation pole `rho`, filtering a term `b*x[t-k]` also introduces `-rho*b*x[t-k-1]`. A coarse pole grid can leave enough residual signal to select an extra neighboring edge. The refit proposes sparse supports, tests deleting either member of adjacent cross-channel lag pairs, and fits a continuous pole within ±0.9 for each proposal as well as zero. It charges the extra graph complexity term only for cross-channel coefficients, consistent with the observed-model criterion. The final choice must improve that same penalized observed score. The inherited companion stability limit of 0.995, 250–1,800-row grid, maximum order six, two to five physical channels, and seven iterations per fit remain in force. This bounded search cannot guarantee global optimality or structural identification.

The [12 disclosed mixed-source controls](../genesis_xxix/temporal_joint_sparse_development.json) reproduced 7/12 exact, 54 true, five false and zero missed edges under J. The refit returned 11/12 exact, 54 true, one false and zero missed edges. It gained five cases and lost one previously correct case. Both fits accounted for the same 4,667 missing physical entries and matched the original input SHA-256 `365bdb4748c3f3d289460a1f526169057b58da8a3c8b43aab0e505fde1077c78`. In one interleaved, single-threaded replay, total process CPU time was 50.55 seconds for J and 89.28 seconds for the candidate, including its J pass.

## Verification

Use the repository Python and one thread per numerical library. The following replays only disclosed synthetic controls. The resource tests enumerate all five feasible paths and check ambiguous effects, paired observations, exhaustion and unavailable controls.

```powershell
$env:OPENBLAS_NUM_THREADS = $env:OMP_NUM_THREADS = $env:MKL_NUM_THREADS = '1'
.venv\Scripts\python.exe -m pytest -q tests/test_target_recovery_causal_resource.py tests/test_target_recovery_causal_temporal.py
```

Run this Python snippet from the repository root for the temporal control.

```python
from scripts.genesis20_temporal_unified_eval import systems
from scripts.genesis29_temporal_joint_sparse import joint_sparse_hypotheses as original
from scripts.target_recovery_causal_temporal import joint_sparse_hypotheses as refit

for fit in (original, refit):
    exact = tp = fp = fn = missing = 0
    for x, raw, a, b, t, poles, truth in systems():
        r = fit(x, a, b, t, t, t, raw=raw, channel=(0, 1), raw_timestamps=t,
                evidence_verified=True, declared_poles=poles, recurrence_verified=True,
                replicate_scope_verified=True, state_scope_verified=True,
                noninformative_missingness=True, white_errors_verified=True,
                gaussian_ar_scope_verified=True)
        exact += r.edge_lags == truth
        tp += len(r.edge_lags & truth)
        fp += len(r.edge_lags - truth)
        fn += len(truth - r.edge_lags)
        missing += sum(r.latent_missing_counts)
    print(fit.__module__, exact, tp, fp, fn, missing)
```
