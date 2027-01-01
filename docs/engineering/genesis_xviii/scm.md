# Structural inference, uncertainty and computation

The [protocol](scm_protocol.md) separates the [XVII replay](scm_historical.json), the [new structural challenge](scm_fresh.json) and [controls](scm_controls.json). Every opened population is now EXPOSED_REGRESSION_ONLY. These Windows runs use synthetic measurements. Results do not establish authentic enterprise performance, third-party qualification or production safety. The [grader](../../../scripts/genesis18_scm_eval.py) verifies seed commitments, imports the published modules by pinned Git revision, redirects their internal imports to those same historical revisions and checks candidate file digests across each grading run. The second challenge uses permuted layered graphs, hidden mediators, serial heavy tails, heterogeneous scales and partial saturation. No service identities, intervention sites or true topology enter the solver. The final replay explicitly passed experimental_structure=True to fitting, graph inference and localization. The earlier worker run and final replay agreed on all counts, system results and paired intervals. The performance table uses the final Windows replay.

## What changed

[Graph inference](../../../backend/investigator/topology_inference.py) considers orientations consistent with the recovered skeleton, fixed arrows and fixed unshielded colliders. A depth-first search prunes a partial orientation as soon as it creates a cycle or a new unshielded collider. The budget is eight completed DAGs and 512 partial states. Searching for an additional completion disambiguates eight possible orientations from eight sampled orientations. A graph prior penalizes deviations in fitted conditional innovation variances, with a wider scale for heterogeneous telemetry. A sparse-shift likelihood and trust in declared arrows rank completions. The variance assumption is a heuristic, especially across differing sensor units.

A declared triangle compatible with a three-node latent factor retains its ambiguity flag. The solver no longer emits additional bidirected links for that group when all directed dependencies survive. This can reduce false edges without proving absence of a latent driver. A declaration might itself be incorrect. The normal-history common-factor estimator and direct temporal discovery algorithm remain unchanged.

[SCM scoring](../../../backend/investigator/scm_solver.py) reuses a bounded cache of 64 fitted parent models on a single fitted history, verified by a content digest. All calibration and observation scores stay local to one call. A competing DAG reuses mixed effect, variance and residual arrays for nodes with identical parents. It skips report-only pair diagnostics and still evaluates the shared-factor veto whenever it can affect a restoration. A removed declared edge now uses the pruned fit. The implementation also fixes the even-length order-statistic calculation by explicitly partitioning at both middle ranks. The in-progress convergence and extra-basis pruning changes are numerical approximations and their effects are included in the matched results.

## Scope of certainty

1. Generated completeness counts scored alternatives, excluding the primary. A failed score prevents completeness even if the graph was generated.
2. Admissible completeness requires exhausted generation and successful scoring. If incomplete, the number of possible extensions has a conservative upper bound of two to the number of undirected edges. A null numerical bound denotes an exponent greater than 62. A deliberately conservative lower bound of zero also covers inconsistent fitted constraints with no valid extension.
3. Full class coverage additionally checks for excluded covered reversals of fixed arrows. Such a reversal supplies an equivalent observational DAG outside the constrained set. The argument presumes the fitted skeleton, recovered unshielded colliders and ordinary acyclic observational equivalence. It cannot rule out a different skeleton or hidden variables.
4. Root-set invariance requires matching localized and supported sets across the scored class, no unresolved feedback or flagged latent groups or pairs, and an identifiable primary decision. Unexplored graphs prevent unique selection. Point estimates remain available. The incident window affects graph ranking, so calibration scores are descriptive after structural selection. No interventional or unconditional causal guarantee follows.

## Matched results

| Population | Declared | XV | XVI | XVII | XVIII |
|---|---:|---:|---:|---:|---:|
| Replay clean control (108) | 108 | — | — | 92 | 98 |
| Replay empty graph (108) | 40 | — | — | 81 | 79 |
| Replay hidden intermediate (108) | 89 | — | — | 85 | 106 |
| Replay missing 50 (108) | 57 | — | — | 83 | 78 |
| Replay missing 75 (108) | 49 | — | — | 69 | 68 |
| Replay mixed nonlinear (108) | 105 | — | — | 105 | 105 |
| Replay overall (864) | 583 | — | — | 689 | 710 |
| Replay reversed edges (108) | 29 | — | — | 90 | 81 |
| Replay wrong spurious (108) | 106 | — | — | 84 | 95 |
| New clean control (72) | 61 | 57 | 54 | 54 | 59 |
| New empty graph (72) | 18 | 52 | 52 | 52 | 54 |
| New hidden intermediate (72) | 56 | 50 | 50 | 51 | 53 |
| New missing 50 (72) | 23 | 57 | 57 | 57 | 54 |
| New missing 75 (72) | 20 | 49 | 53 | 53 | 52 |
| New overall (576) | 296 | 411 | 423 | 420 | 430 |
| New reversed edges (72) | 11 | 30 | 30 | 31 | 32 |
| New stale (72) | 37 | 54 | 60 | 60 | 63 |
| New wrong spurious (72) | 70 | 62 | 67 | 62 | 63 |

Exact sets above score all shifted *sites*, including those reached by a hidden shared input. Edge counts use each system's single-shift arm and compare directed pairs, with mediated connectivity as the target in hidden-service cases. A reversed edge counts as one omission and one addition. The declared reference uses XVII normal-history fitting and the supplied graph without discovery. All versions receive the same normal history, calibration blocks and incident measurements. No restoration windows are provided to any version in this observation-only comparison. The controls therefore cannot measure sensitivity to independent origins after additional evidence.

| Population | Solver | FP / FN shifts | FP / FN edges | Abstentions | Coverage | Unconditional | Selective | Shared nonempty | Unsupported joint |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Replay | declared | 501 / 22 | 103 / 305 | 617 | 28.59% | 28.24% | 98.79% | 2/288 | 0 |
| Replay | g17 | 127 / 84 | 78 / 114 | 607 | 29.75% | 29.40% | 98.83% | 22/288 | 0 |
| Replay | g18 | 161 / 32 | 81 / 109 | 748 | 13.43% | 13.43% | 100.00% | 0/288 | 0 |
| New | declared | 659 / 29 | 186 / 422 | 427 | 25.87% | 25.35% | 97.99% | 0/192 | 0 |
| New | g15 | 184 / 23 | 107 / 142 | 390 | 32.29% | 29.34% | 90.86% | 8/192 | 0 |
| New | g16 | 167 / 27 | 94 / 139 | 415 | 27.95% | 26.91% | 96.27% | 10/192 | 0 |
| New | g17 | 170 / 27 | 95 / 139 | 421 | 26.91% | 25.87% | 96.13% | 10/192 | 0 |
| New | g18 | 176 / 8 | 65 / 104 | 507 | 11.98% | 11.98% | 100.00% | 0/192 | 0 |

An unconditional correct conclusion requires identifiable status and the correct selected set on a non-shared case. Selective accuracy uses only identifiable decisions. Abstention is never counted as a correct answer here. A shared case with any nonempty selected set is reported even if the method did not explicitly certify multiple independent origins. The historical XVII implementation sometimes kept a selected node despite ambiguous status. XVII reported full exploration on all 864 historical arms. XVIII exhausted the fitted alternatives on 696/864 and marked 168 as truncated. None of those 168 retained a selected root. The new construction had 144/576 truncated cases and 0 nonempty selections among them.

The historical change from 689 to 710 exact sets gives a paired system-bootstrap 95% interval of −1.16 to +6.02 percentage points. The largest gains were hidden intermediates (+21) and extra declarations (+11). Reversed edges regressed by nine. Even after recovery of six clean cases, the declared graph scored 108/108 on that control versus 98/108 with reconstruction. On the new construction XVII and XVIII recovered 420 and 430 of 576 cases respectively. The paired 95% interval for the change was -1.22 to 4.86 percentage points. Intervals resample complete six-arm systems 4,000 times. They do not establish external validity. The matched evidence and coverage loss do not support promotion.

XVI was the strongest earlier point estimate on the new challenge, with 423/576. The paired gain versus XVI spans −2.26 to +4.69 percentage points. False inferred directed edges fell from 95 to 65 versus XVII on the new challenge but rose from 78 to 81 in replay. New clean systems still favor simply using the declared graph (61/72 versus 59/72). The largest remaining gap is the reversed graph (32/72). Missing 75% yielded 52/72. The 69/69 selective result covers only 11.98% of the 576 cases and must be interpreted together with 507 abstentions. The original declared-only reference had 146 correct conclusions.

## Controls

The original and new-seed replications both recovered 190/196 collective shift sets for each solver, with zero independent certifications in each set of 56 shared-driver cases. The six historical errors were two singles, two duals, a quintuple and a noisy shared triple. The replication's six included two nulls, one triple, one constant shared pair and two noisy shared triples. No collective accuracy gain was established.

The direct multi-lag function is unchanged. It met all 240 target-inclusion checks in both runs, with two historical and one replication extra directed edge. Each denominator includes 24 null cases with empty target requirements. In a stricter check of exact edge and lag tuples, both a 1/4-lag merge and a serial null scored 28/28, but the 2/5-lag fork scored 0/28. All true fork edges were recovered and 29 extra edge-lag tuples remained. A common parent can create a displaced cross-correlation between children. The inclusion metric alone misses this failure.

The latent controls recovered each five-node group in 28/28 trials in both runs. In both triangle-null runs the broad flag fell from 3/28 to 2/28, and cases with bidirected links fell from 1/28 to 0/28. The separate challenge below scores the entire set of planted factor groups. These classifications report hypotheses only. None is a latent causal certificate.

| Mechanism, 28 systems each | XVII exact groups | XVIII exact groups | XVII bidirected cases | XVIII bidirected cases |
|---|---:|---:|---:|---:|
| cancellation | 28 | 28 | 0 | 0 |
| changing | 0 | 0 | 0 | 0 |
| correlated | 28 | 28 | 28 | 28 |
| nonlinear | 27 | 27 | 28 | 28 |
| overlap | 0 | 0 | 28 | 28 |
| triangle | 17 | 17 | 11 | 0 |
| weak | 0 | 0 | 0 | 0 |

Eleven symmetric DAG triangles retained ambiguous factor groups in both versions. Removing the corresponding bidirected links changes how ambiguity is represented. It does not resolve the observational equivalence. Neither solver recovered both overlapping groups exactly or isolated the changing and weak factors. Eight near-canceling triangles still triggered nonadjacent residual flags in each version. No fresh identification claim follows from the historical five-node score.

## Computation

| Population | Solver | Median ms | p95 ms | p99 ms | CPU s | Ratio to declared | Sample peak KiB |
|---|---|---:|---:|---:|---:|---:|---:|
| Replay | declared | 6.32 | 10.76 | 13.38 | 5.58 | 1.00× | 222.5 |
| Replay | g17 | 36.43 | 77.85 | 102.20 | 34.67 | 6.22× | 457.5 |
| Replay | g17 topology only | 8.46 | 19.98 | 27.35 | — | — | — |
| Replay | g18 | 23.70 | 51.35 | 77.64 | 23.31 | 4.18× | 322.2 |
| Replay | g18 topology only | 9.35 | 20.19 | 23.00 | — | — | — |
| New | declared | 8.71 | 15.27 | 23.03 | 5.23 | 1.00× | 580.7 |
| New | g15 | 67.94 | 125.98 | 192.50 | 39.44 | 7.53× | — |
| New | g15 topology only | 16.08 | 57.07 | 82.14 | — | — | — |
| New | g16 | 99.37 | 186.73 | 254.23 | 59.95 | 11.45× | — |
| New | g16 topology only | 23.88 | 42.74 | 57.80 | — | — | — |
| New | g17 | 57.23 | 117.70 | 149.16 | 35.30 | 6.74× | 1136.0 |
| New | g17 topology only | 12.51 | 23.46 | 28.07 | — | — | — |
| New | g18 | 31.59 | 66.62 | 93.13 | 19.89 | 3.80× | 732.2 |
| New | g18 topology only | 13.77 | 22.40 | 32.63 | — | — | — |

On new systems full CPU fell from 35.30 to 19.89 seconds, still 3.80× the declared-only run. In the replay sample, warm node-ensemble refits fell from 20 to zero while graph evaluations rose from 10 to 18. The history cache eliminated those repeated fits for this sample. This does not imply zero cold-start cost or zero refits on other systems.

Profile entries are cumulative and overlap. The first system is re-evaluated separately with warm caches for function counts and traced peak Python allocations. This excludes native process memory and is not a complete resident-set measurement. Wall times include concurrent activity on the shared host, so CPU and elapsed time differ. Timings exclude common input generation, report supplied-graph fitting separately and include alternative refitting during full scoring. The denominator is the corresponding XVII gated Student-t implementation without topology discovery.

## Reproduction

Run from the repository root on Windows with the original local XVII and XVIII seed files and prior commits available. The coordinator ran the two panels and controls with one numerical thread per process.

```powershell
$env:PYTHONPATH = (Get-Location).Path
$env:OMP_NUM_THREADS = '1'
$env:MKL_NUM_THREADS = '1'
$env:OPENBLAS_NUM_THREADS = '1'
$env:NUMEXPR_NUM_THREADS = '1'
.venv\Scripts\python.exe -m scripts.genesis18_scm_eval historical
.venv\Scripts\python.exe -m scripts.genesis18_scm_eval fresh
.venv\Scripts\python.exe -m scripts.genesis18_scm_eval controls
.venv\Scripts\python.exe -m pytest -q tests/test_genesis18_scm.py
```

The [runtime](../../../backend/investigator/runtime_causal.py) remains off by default. Discovery requires explicit gated partial-identification mode in the research solver. No graph hypothesis grants execution authority.
