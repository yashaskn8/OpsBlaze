# Persistent structural response across multiple matched intervention regimes

The historical passive supported causal score is still 69/576. A fitted local shift and observational equivalence cannot by themselves identify active origins or a unique graph. This offline experiment investigates a new, explicitly conditional finite model with multiple supplied matched local-mechanism restoration regimes, not a change in passive accuracy or an operational intervention engine.

The caller must independently establish the exhaustive bounded DAG family, actual restoration scope, stable linear additive structural mechanisms, calibrated **discrete** nonzero edge gain and local shift grids, bounded errors, and independent per-regime matched disturbance bounds. A registry, exact hash, or good numerical fit cannot establish these physical assumptions. Hidden changes, feedback, nonlinear signal transfer, unbounded nuisance, incomplete structural grids, inadequate measurements or coefficient drift are outside this model.

For candidate DAG G, persistent local shift vector delta and edge gains beta, a restoration regime R predicts each endpoint contrast by propagation in topological order: restored local contrast at v is delta[v] when v is in R, plus the sum of beta[u,v] times the already computed parent contrasts. The same edge gains, support, and active shift magnitudes persist across **every** regime. A calibrated nuisance integer per regime is shared by every channel there; interval observations are tested via an exact integer intersection, not independent per-channel nuisance choices.

Every admissible graph × support × gain assignment × active shift assignment is evaluated under a strict assignment cap. All feasible local supports and graphs remain explicit, with conditional forced/possible/absent partitions and witness parameter assignments when ambiguous. The comparison arm is stronger than a graph-reachability heuristic: it keeps the same graph and exact nonzero support across regimes, but allows the gains and nonzero magnitudes to independently refit inside the same finite grids for each regime. It therefore forms a mathematical superset under **identical readouts**. A contradiction of the persistent structural model cannot be repaired by declaring the independently refitted support certified. Incomplete work, unknown bounds or ungrounded input withhold results. No autonomous causal certification occurs.

## Matched controlled results

48 systems per column; three group-restoration regimes measure endpoint y in the basic scenarios. In the final scenario a fourth regime and simultaneous mediator channels supply additional observations, explicitly changing the information protocol. The generator creates one graph, gain vector, local support and persistent nonzero magnitudes per simulation; the predictor gets only the candidate grids, supplied graph class and measured response intervals. Signed settings preserve cancellation and negative gains.

| Scenario | Independent-regime support exact | Joint-regime support exact | Independent→joint candidate support count | Exact graph both |
|---|---:|---:|---:|---:|
| Unsigned ideal response | 47/48 | 48/48 | 49→48 | 0/48 |
| Signed ideal response | 26/48 | 48/48 | 71→48 | 0/48 |
| Signed noisy, bounded disturbance | 0/48 | 0/48 | 287→275 | 0/48 |
| Signed noisy plus extra mediator/regime readouts | 0/48 | 2/48 | 262→229 | 0/48 |

Every exact support in these results retained multiple graph alternatives. Zero wrong unique supports, wrong unique graphs, true-support exclusions and true-graph exclusions were observed in these controlled in-model simulations. A support recovery is **not graph recovery**. The noisy basic protocol had 144 measured channels over 48 systems; noisy mediator protocol provided 384. Ideal signed improvement is a scoped conditional structural-model improvement at identical measured evidence, not evidence that every real fault has a stable linear model or usable calibrated intervention.

A concrete ambiguity example: restore a alone and then restore a+y; both measured contrasts at y are 2. A model with one persistent mechanism strength implies y's local shift is zero, but the independently-refitted comparator admits an extra active y by changing a's effective gain/shift between regimes. Both a→y and a→m→y can yield the same persistent response and support. No unique graph is available. Restoring **only** currently active unknown local mechanisms cannot probe structural effects of inactive paths. Independent stimulus and suitable calibrated readouts, rather than more ranking changes, would be needed to separately resolve those graphs.

Actual qualification: six focused methods pass, including 64 independent brute point-nuisance/recursive propagation controls comparing both graph and support projection, signed cancellation, inconsistent shared-model and independent-refit contrast, stale/replay/identity/work guards, and explicit singleton support with several valid graphs. No causal certifications.

Reproduce: `python -m scripts.genesis28_regime_lab`, `python -m unittest discover -s tests -p test_genesis28_regime_support.py -v`.
