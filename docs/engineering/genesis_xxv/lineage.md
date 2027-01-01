# Provenance groups, rather than signer counts

Distinct authenticated observer principals can share the same physical sensor, upstream collector, clock, calibration reference, power source, network, or measurement transformation. Counting these aliases as independently reliable observers creates an invalid Byzantine fault budget. A correctly signed lineage statement can itself be deceptive. This separate, pure conditional prototype consumes **externally authenticated observations and externally grounded physical lineage**. It neither performs additional crypto checks nor proves physical independence, collects data, or certifies causality.

## Model and implementation

The pinned provenance DAG identifies upstream failure dependencies of each observer channel. Missing upstream ancestry, cycles, untraced observers, duplicate identities, unknown source/bias grounding, a mismatched experiment/basis, stale or mixed-scope records, reused record IDs, incomplete panels and replay in the caller-supplied challenge ledger withhold assessment. The latter is a pure check; the previous local SQLite transaction remains a separate prototype, not integrated here. No actual production keys, registries, files, services, clocks or infrastructure were used.

Observers with *any* shared transitive ancestor are unioned; overlap propagates through connected components. This intentionally conservative model assumes a compromised component can arbitrarily corrupt **every downstream observer in that component**, rather than assuming signer independence. Require more than 2f independently grounded components and permit at most f entire components to be corrupted globally. Do not equate disconnected graph declarations with physical independence: omitted common causes or dependencies invalidate the assumed fault budget.

For each admissible retained-component subset of size k-f:

- Each site's physical residual interval is obtained by correcting every admitted descendant observation by a common, persistent unknown integer calibration offset for its component. Observer bands also include measurement error and an explicit independently bounded blind spot.
- Intersect the corrected intervals across retained components. Offset values are shared across **all** sites and blocks within the component. Independent-per-cell widening is a deliberately conservative ablation that forgets this correlation.
- If feasible controls permit unmodeled residuals or a plausible retained subset lacks a quantity, refuse to force a conclusion. With bounded search, evaluate finite joint offset assignments and the explicitly conditional constant-effect contract `paired_difference[s,b] = theta[s] + physical_residual[s,b]`, with theta either zero or separated from zero by the prescribed floor. The output forced/possible/absent partition unions all surviving conditional worlds across every retained group subset. An unsupported bounded search or no compatible model withholds assessment.
- Incompatible interval/offset worlds can be removed only under the stated calibrated observation and persistent-effect assumptions. The numerical result cannot establish those assumptions, validate physical intervention scope, or establish the absence of different causal mechanisms. Every status remains unsupported or model-conditional, and causal certification is always false.

The shared component-offset model allows independently bounded measurement deviations within each supplied interval. It does not model arbitrary internal component transfer functions, site-specific unbounded offsets, unknown overlapping Gaussian noise structure, or changing common bias not covered by the declared envelope. Such uncertainty must be incorporated in a separately grounded richer model or yield no stronger conclusion.

## Matched development simulation

Four populations of 48 paired synthetic panels. Five observer names correspond to three actual components (three aliases from one upstream, plus two genuinely independent groups). The flat baseline falsely treats each name as a separate failure domain. Both see the same numerical reports, with the same nominal f=1. There are four target paired-difference bands and twenty observer interval measurements per panel. These are idealized supplied simulated observations, not independently acquired enterprise telemetry, signed instrument records or an alternative passive benchmark.

| Population | Flat per-name correct / wrong | Lineage-group complete correct / wrong | Lineage partial or withheld |
|---|---:|---:|---:|
| Disjoint reports, one true group corrupts its three downstream names | 0 / 0 (all withheld) | 48 / 0 | 0 |
| Narrow misleading alias reports overlap two honest broad intervals | 0 / 48 | 0 / 0 | 48 partial |
| Persistent shared calibration offsets | 48 / 0 | 48 / 0 | 0 |
| Two independent groups collude (>f) | 0 / 48 | 0 / **48** | 0 |

On the overlapping alias arm, the flat approach incorrectly eliminates the real local effect 48/48; truthful lineage and bounded-f union retain the true support in every partial set. On the persistent-offset arm, a per-cell widening ablation yields 0 complete and 48 partial; the exact joint offset model recovers 48/48 complete correct support sets with the identical input. The stronger result exploits persistent common-offset and minimum-effect assumptions, not universal inference.

The last row preserves a critical failure: if two independent groups collude when the threat model allows only one, their coherent deception can erase the actual local effect. Similarly a false lineage DAG which hides actual shared upstream can turn the overlap case back into 48/48 wrong complete sets. Signatures, hashing and graph structure do not prove that all common dependencies are known. Zero causal certifications in all arms is therefore a scope boundary, not evidence of immunity.

The six scoped test methods pass, including transitive overlap, root alias miscount, graph cycle/missing ancestry, source/epoch/receipt/replay guards, missing observation, unknown groundings, persistent correlated bias, bounded search, and preserved >f collusion failure. No historical passive or enterprise recovery metric is replaced.

Reproduce:

    python -m scripts.genesis25_lineage_lab
    python -m unittest discover -s tests -p test_genesis25_lineage.py -v
