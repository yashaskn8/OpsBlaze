# Joint physical-state, export, disturbance and parallel-lag hypotheses

A single observational record can fail to identify whether a real lag or a recorder filter produced a signed adjacent response. In particular, take a scalar white state S, stable recorder pole phi in (0,1), delay k and independent child innovation e. The following models generate identical observed X and Y:

- Recorder world: X(t) = phi X(t−1) + (1−phi) S(t), Y(t) = beta S(t−k) + e(t).
- Physical world: X(t) is the actual persistent state and Y(t) = beta/(1−phi) X(t−k) − beta phi/(1−phi) X(t−k−1) + e(t).

The recorder world has one real child lag; the physical world has two. The equality is exact by substitution, not an approximate indistinguishability argument. Their finite simulated observation arrays agree to 1e−12, and their defined lag sets differ. No observation-only algorithm can correctly output both ground truths when it receives the same observations. Confidence, more data under the same regime, and a preference for fewer parameters do not break this equivalence. Upstream/excitation evidence must independently establish its acquisition and exclusion contract; a fitted earlier edge is not sufficient. The optional calibrated paired method C can add such raw state measurements but is never presumed available.

## D: joint model family

For observed y, propose zero or up to two normalized inverse recorder factors per separately considered model. The inferred local state s_i=(1−phi_i L)y_i can have actual first-order physical memory a_i; its unexplained disturbance can itself have AR(1) coefficient rho_i. Fit

    (1−rho_i L) [s_i − a_i L s_i − sum_(u,k) b_(u,i,k) L^k s_u]

on the same observed target rows, in the original response units. State memory and disturbance memory compete as nested options. All coefficients are learned on chronological training folds, and validation uses identical held-out target samples for every local candidate. Purge boundaries by the maximum lag span; explicitly check observation sufficiency. Structural candidates come from the prior XIX/A estimation results, dense transfer numerator zero proposals, and refitting on reconstructed states. A signed adjacent-lag alias family also competes without the export filter. These are proposed structures, not independently grounded causal hypotheses.

The support and filter parameters are proposed on observed series before coefficient-transport checks. Therefore the purged validation is an internal transport/robustness comparison, **not itself a new independent accuracy measurement**. Count complexity for lag supports, optional state/disturbance parameters and recorder poles. A different graph must outperform the best incumbent topology under the same family in every held-out block, as well as beat the extra model-choice penalty. On an unavailable comparison or ambiguity, return the incumbent graph with conditional competing predictions. The public result does not claim causal uniqueness. Complete-case and masked evidence may still be insufficient, and only model-family agreement can be measured.

## Frozen implementation

- `scripts/genesis20_temporal_joint.py`, SHA-256 `53874c1b7ddd330d44fbae7c5bd600f0339d800696ca96f08813b8cfda9d1b4a`.
- Three new numerical tests pass, including exact observational twins, a genuine repeated-lag control and degeneracy refusal. Enhanced Ruff checks pass.
- Compare frozen D against equally informed XIX and A on the 80 filtered and 80 physical-persistence simulation arms. They share generated samples, not 160 independent experiments. The independent qualification worker's additionally frozen four-mechanism population is separate. Do not treat authored or disclosed tests as fresh generalization.
- The method is offline and experimental, with no default dispatch, system action, frontend or deployment changes.

Run the exact source replay from repository root:

    python -m scripts.genesis20_temporal_joint_eval RESULT.json
    python -m pytest --noconftest -q tests/test_genesis20_temporal_joint.py

The matched replay checkpoints each successfully scored case. A partial receipt is not a complete qualification.

## Independently frozen 112-system qualification

Sixteen distinct controlled plants, seven related arms (16 each). All observations are supplied equally to XIX, A and D; no extra raw measurements were supplied. The independent worker froze population SHA-256 `dd8aab7a5a24dd6811769249fe94c2f63e51ad2d65400b7ebc023e071953fa54` before D freeze. The exact model-family implementation was unchanged after scoring.

| Arm | XIX exact | A exact | D exact |
|---|---:|---:|---:|
| Ordinary unfiltered | 14 | 14 | 14 |
| Physical-state memory | 16 | 16 | 16 |
| Colored disturbance + one export filter | 2 | 14 | 13 |
| Physical state + colored disturbance + one export filter | 0 | 2 | **12** |
| Additional second filter | 2 | 12 | 8 |
| Mixed + masked rows | 4 | 12 | 6 |
| Mixed + clock gaps | 3 | 12 | 5 |
| **Total / 112** | **41** | **82** | **74** |

A recovers 41 additional complete graphs with none broken against XIX. D recovers 33 additional complete graphs with none broken against XIX. Against A, D repairs 12 and breaks 20. D's improvement on the specific simultaneous single-export/state/colored-disturbance arm (2/16 to 12/16) is informative, but comes with broader deterioration. It is **not** acceptable to infer this arm from the desired answer or to automatically select D only on cases it solved.

| Model | TP | FP | FN | Edge F1 | CPU time |
|---|---:|---:|---:|---:|---:|
| XIX | 601 | 176 | 1 | 87.16% | 8.22 s |
| A | 602 | 56 | 0 | 95.56% | 20.77 s |
| D | 602 | 61 | 0 | 95.18% | 53.63 s |

These are simulated visible-lag endpoints, not identified causal graphs or external reliability. Preserve A's genuine gain on this controlled population; preserve D's mixed-system result as an experimental comparison and reject a generic replacement. Multiple simultaneous filters, incomplete data and causal equivalence remain unresolved.

## Complete exposed historical comparison: filtered and physical recovery

The [paired replay](temporal_joint_historical.json) completed all 80 filtered and all 80 physical-persistence systems, with matched predictions and raw source/input/output digests.

- Filtered exact recovery: XIX43/80, A55/80, D55/80. D repairs one and breaks one relative to A; no net exact gain, 95% paired interval −3.75 to +3.75 pp. Individual false edges fall from 29 to 25 (TP400, FN0 preserved), edge F1 96.50% → 96.97%. User's requested exact target beyond 55/80 is **not achieved**.
- Physical-state exact recovery: XIX69/80, A65/80, D70/80. Five A misses repaired, none broken, paired interval +1.25 to +12.5 pp. TP398→399, FP25→11, FN2→1; edge F1 96.72% → 98.52%. D recovers the physical-persistence regression and exceeds historical XIX by one exact graph on this disclosed population.
- D took 51.43 and 40.90 CPU seconds for the two respective arms, versus A's 20.47 and 19.18. The within-team independent qualification above is more relevant to generalization. It shows broader regression relative to A; no automatic runtime promotion.

The exact paired equality counterexample also ran: both observed arrays agree within 1e−12, and the real lag labels differ. This demonstrates why the raw/calibrated transfer evidence is materially new information rather than another scoring threshold.
