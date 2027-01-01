# Independent known calibration inputs distinguish graph from active support

This separate research module preserves the earlier restoration-only structural solver and its exact graph result of zero in the initial graph family. Restoring unknown active mechanisms cannot excite every inactive path. A supplied known additive calibration stimulus, defined before and independently of active-fault and graph labels, changes which graph parameters are observable.

The caller supplies a pinned finite model plus pre-enrolled known nonzero input vectors and calibrated extra readout channels/windows. For a known calibration input at node v, the predicted contrast propagates that known input through a candidate DAG's stable edge gains; unknown active local shifts are not inserted into these calibration responses. The same edge gain parameters apply across all calibration and restoration regimes; local shift magnitudes remain shared across restoration regimes. Every finite graph/support/parameter alternative is checked against all bounded observation intervals and one independent bounded nuisance per observed regime. The equal-information comparator uses **identical calibration and restoration readouts**, fixes graph and active support, but allows gains and active local shift magnitudes to independently refit per regime.

The plan validator refuses overlapping regime windows, unpinned inputs, unknown physical evidence grounding, missing whole stimulus regime, stale or reused receipts, missing finite nuisance bounds and work-limit exhaustion. It does not execute an actual intervention, verify a physical effect, authenticate any bytes, or grant operational authority. Conditional graph/support projection is only valid if the supplied graph family, calibrated discrete parameter sets, known input transfer, stable linear mechanisms, and matched nuisance bounds are independently qualified. No causal certificates are produced.

## Actual graph-vs-support recovery

The controlled family has chain and direct-shortcut alternatives that can share reachability. Three known one-tick calibration input vectors are defined independently of the hidden graph or current active origins at nodes a, b and m, and each observes four metric channels. Each 32-case arm therefore supplies 96 restoration readouts plus **384 additional known-input calibration readouts** (12 extra per panel). No additional evidence is represented as free; this is a new controlled measurement protocol, not the previously published passive or fixed-budget adaptive graph benchmark.

| Population | Exact graph, restoration-only | Exact graph, same-info independent refit | Exact graph, joint | Exact support, restoration-only / same-info refit / joint |
|---|---:|---:|---:|---:|
| Unsigned ideal calibrated stimulus | 2/32 | 22/32 | 32/32 | 32 / 30 / 32 |
| Signed ideal calibrated stimulus | 6/32 | 20/32 | 32/32 | 12 / 10 / 30 |
| Signed noisy bounded nuisance | 0/32 | 3/32 | 4/32 | 0 / 0 / 0 |

There were zero false exact graphs, false exact active supports, true-graph or true-support exclusions in every matched in-model toy arm. The noisy result remains weak despite substantially additional controlled observations. Exact graph recovery is reported separately from exact support recovery: even with a uniquely supported graph, signed ideal support is unresolved in 2/32, while signed noisy support remains entirely unresolved. These are deliberately finite, controlled, matched evidence comparisons, not general linear-model identifiability, enterprise validation, or recovery of the historical 11.98% passive coverage.

A concrete chain-versus-shortcut counterexample: known unit input a yields m=1,y=1, and known unit input m yields y=1. A direct shortcut graph can independently fit the first regime with intermediate gain 2 and opposing shortcut gain −1, and the second regime with intermediate gain 1, but no one shared parameter assignment satisfies both given the calibrated nonzero gains. The joint model identifies the chain while the same-data independent-refit comparator retains both graphs. This graph identification works even when the separate restoration responses demonstrate no active local shifts.

Three focused tests pass, including this exact graph example and healthy no-active-support case, known-input admission, scope, overlap, missing calibration and bounded search. No production path or live stimulus was used.

Reproduce: `python -m scripts.genesis29_stimulus_lab` and `python -m unittest discover -s tests -p test_genesis29_stimulus_support.py -v`.
