# Evidence-guided counterfactual repair frontier

2027-01-02. Baseline `0beeb3cafa9974b209d75400f36655c97e2e868b`.

## Research and architecture gap

Industrial incident investigation must distinguish independent local
failures from shared causes, propagation and alternative recovery paths.
A passive co-failure pattern alone cannot establish that distinction.

- [Efficient Intervention Design for Causal Discovery with Latents](https://proceedings.mlr.press/v119/addanki20a.html)
  develops intervention designs that discriminate latent causal structure.
  Our bounded local replay prioritizes distinguishing observations rather
  than inferring a root from correlated endpoint symptoms.
- [Adaptive Online Experimental Design for Causal Discovery](https://proceedings.mlr.press/v235/elahi24a.html)
  connects causal identification to the interventions and observations
  available. Reuse measured restoration footprints to prioritize the next
  counterfactual comparison, under an explicit replay budget.
- [Partial Counterfactual Identification from Observational and Experimental Data](https://proceedings.mlr.press/v162/zhang22ab.html)
  and [Canonical Domain Reduction for Partial Counterfactual Identification (2026)](https://proceedings.mlr.press/v337/choe26a.html)
  motivate separating possible values from point-identifiable conclusions.
  Here the finite object is a repair-outcome table, not an unrestricted SCM.
  Our exact completions bound what is knowable in that declared object.
- [Partially Observed Structural Causal Models (2026)](https://proceedings.mlr.press/v337/orujlu26a.html)
  addresses unobserved contexts that change mechanisms. A replay result
  must be scoped to the same computation, inputs and independently matched
  reference. We do not turn a verified substitution into a physical-cause
  certificate.

The previous `minimal_repairs` accepts only a complete table of all single
and pair substitutions, including pairs that are already known not to be
inclusion-minimal. It returns no supported partial result. It cannot express
per-obligation restoration, three-input interactions, or an informative
next comparison.

## Implemented capability

`backend/evaluation/replay_frontier.py::assess_repair_frontier` handles up
to 16 declared inputs, eight independently measured postconditions and
repair width three. It never executes an action. The old full-table
contract remains unchanged for historical reproducibility.

For every candidate substitution set R:

* **Verified minimal:** every required postcondition is measured true; every
  strict subset is measured to fail at least one postcondition.
* **Possible minimal:** the candidate has not demonstrably failed, and no
  strict subset is measured to restore all postconditions.
* **Excluded:** a measured failure of R or a measured successful strict
  subset rules out inclusion-minimality, even if interventions interfere.

These are sharp bounds over arbitrary completions of the finite partially
observed table, without assumptions of monotonicity. An unknown
postcondition does not count as success. A measured failed postcondition
can disprove a joint restoration despite another unknown. A successful
subset prunes only larger candidates' **minimality**, never predicts their
success. Lower minimum-width bound is the smallest possible repair; upper
bound is the smallest measured successful repair, even when its own
minimality is not yet determined. Neither bound is a physical root set.

The selector first considers untested possible repairs with all strict
subsets measured failed. Complementary measured restoration footprints
prioritize joint comparisons; a union of footprints is a hypothesis, not
proof of joint success. If no such ready candidate is available, other
untested possible comparisons may still narrow the envelope. An attempted
unknown result is never implicitly retried. An incomplete result reports
remaining alternatives and a required evidence step. All output remains
model-conditional, non-authorizing, and explicitly emits zero causal
certifications.

## Matched controlled qualification

Frozen pre-implementation source SHA-256:
`ad2b9c8695b9a567dea4f26a9e7a90d12b880517e4a6c044bfbf07db3fef1b9d`.
Frozen actual table SHA-256:
`7a4c7e61f850a6a5d2e940a5197cd4f894b27a23b108fdae63744c34b27cce06`.

72 controlled cases: eight repair families (shared input, two independent
locals, mixed, three-input, alternative fallback, two repair paths,
nonmonotonic interference and unrelated malformed audit input), three real
CPython libraries (JSON, TOML, XML) and three permutations/repetitions.
Each computation exercises all eight parser inputs. The actual paired
postconditions are independently scored against the authored input-repair
specification, and complete tables are checked by exhaustive minimal-set
enumeration. The width-two comparison uses the legacy untouched function
on that subset of the full table. The adaptive arms reexecute each
selected comparison, rather than retrieving its answer from the full
table. No external repository code or infrastructure is executed.

| Measurement | Exhaustive/width-first | New frontier |
|---|---:|---:|
| Complete width-2 repair tables matched | 72/72 | 72/72 |
| Width-2 comparisons | 2,664 | 2,412 (-9.46%) |
| Complete width-3 repair tables matched | 72/72 exhaustive oracle | 72/72 |
| Width-3 comparisons | 6,696 | 5,436 (-18.82%) |
| Cases whose complete true repair family is represented | 63/72 width-2 only | 72/72 width-3 |
| At least one verified minimal repair, fixed 12 total comparisons | 45/72 width-first | 54/72 footprint-guided |
| Verified repair alternatives, same 12-comparison budget | 45 | 60 |
| False verified repairs or lost true possible repairs in partial-budget arm | 0 | 0 |

The 12-comparison arms both consumed 864 comparisons including their
unchanged baselines. Complete width-three results and partial-budget
coverage are separate claims. The width expansion is an added capability,
not a same-domain accuracy improvement. On this population the exhaustive
width-three table uses 6,696 actual executions, adaptive width two and
three use 2,412 and 5,436, and the two partial arms use 1,728, for 16,272
local executions (130,176 actual parser operations). The 2,664 width-two
baseline executions are contained in the full table and are not double
counted. Repetitions and permutations are not construction-disjoint
independent real-world incidents.

An additional exhaustive-completion oracle enumerates every partial
presence/absence/unknown pattern over all six nonempty width-two subsets
of a three-input roster. For each pattern it enumerates every compatible
Boolean completion and verifies both the union of possible minimal sets and
the intersection of necessary minimal sets. This demonstrates correctness
within that finite semantics, not proof of a physical shared source.

Reproduce from the project environment:

```sh
python -m scripts.qualify_replay_frontier --output-dir /outside/repo/new-evidence
python -m pytest -q tests/test_replay_frontier.py tests/test_replay_explanations.py
```

A single restored input may repair two branch postconditions without
proving shared causation. A verified joint substitution may be necessary
for this local replay while other unmodeled interventions could also
repair the real system. Scope, reference authenticity and externally
independent postconditions remain mandatory before any operational
promotion. The local simulator authority boundary is unchanged.

Local qualification: 275 tests passed, one deselected by the repository
marker configuration. The selection includes prior strict replay contracts,
partial-observation branch evidence, adaptive evidence planning, RepoLens
integration, monitoring, authorization and paired simulator replay. The full
portable experiment reran with identical aggregate results. The finite
completion oracle additionally verifies the lower and upper minimum-width
bounds for every partial table. Ruff and Python import-cycle analysis passed.
Hosted CI and production release gates remain separate.
