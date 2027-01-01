# Multi-window identification of conditional service effects

## Root limitation
A single paired observation cannot generally distinguish unknown service susceptibility, latent workload and spill effects. Furthermore, independently inferred susceptibility bounds lose correlation across service response parameters. A relevant extra observation has to constrain a stable physical parameter, not merely repeat the same ambiguity.

This offline extension uses the same finite structural model as `genesis26_resource_effects.py` (main ae636671, SHA-256 46be9d5b…): sparse resource stress, an explicit complete topology alternative, independently bounded susceptibility, shared workload, local-noise intervals and direct bounded spillover. Per-window resource, workload, noise and spill variables vary independently. Only the explicitly declared stable topology and entire susceptibility vector are shared across matched windows. The caller must verify sharing; absence of that declaration prevents calibrated narrowing. This is not automatic inference that separate deployments have equivalent physical response.

The exact algorithm enumerates all allowed topology/susceptibility pairs (theta). Each supplied paired window defines feasible theta under the existing exact finite engine. The target output is the union of all target support triples over theta feasible in every verified matching calibration window. This is exact conditional on the supplied finite model, because the only cross-window equality is theta; conditional on theta, each window has its own compatible ordinary latent state. No new assumption about labels, priors, or true parameter identities is introduced.

## Matched comparisons
1. Target-only: exact previous finite relation with every original allowed theta.
2. Marginal calibration: both target and all calibration measurements; intersect compatible whole theta across calibration windows, then permit any susceptibility vector whose individual coordinates occur for the **same whole topology** among calibrated theta. This preserves full topology alternatives and each topology-conditioned exact coordinate domain, but relaxes cross-coordinate dependence.
3. Shared relation: same target and same extra windows; preserve full coherent calibration theta vectors rather than combining incompatible coordinates.

The added calibration windows are independently supplied observations, not a target-only algorithmic gain. The two calibrated comparators consume identical observations and identical acquisition cost. The finite runtime does not collect any measurement. If sharing is unverified (default), target-only result and explicitly unavailable calibration are returned. If calibration windows conflict, the corresponding projection is inconsistent, not a falsely resolved effect set.

## Disclosed mechanism
With two directly exposed services, stress x=1, susceptibility in {0,1}, and calibrator deltas (1,1) with common nuisance e in {0,1}, the only feasible susceptibility vectors are (0,0) and (1,1). A target immediately establishes service 0 susceptibility=1 but lacks service 1 reading. Target-only and topology-conditioned marginal still admit (1,0). Full parameter correlation resolves service 1's conditional effect as well. The same extra data rules out an incompatible vector, not because a desired answer was encoded.

A zero-stress workload-only calibration can constrain demand but cannot establish unexcited susceptibility. Such a calibration does not narrow parameter support arbitrarily. Explicit nonlinear/time-varying susceptibility changes, unmeasured configuration changes, or correlated transient nuisances across windows fall outside the model. The caller must not mark such windows as verified sharing.

## Limits
1–8 paired windows, original finite strength/sparsity/topology/susceptibility limits. Per-window model at most 200,000 declared work units, whole analysis at most 2,000,000; all matched outputs withheld if any essential comparison exceeds the budget. All exact claims are conditional on declared bounds and stability, not evidence of actual real-world victim identification. No new independent real deployment is qualified.

Eight disclosed unit tests: coherent cross-coordinate calibration, unverified stability, conflicting calibration, sham, full topology preservation, target-only exact parity, bounded incomplete, invalid input.

## Independent outcome and architectural rejection of more calibration alone
W6 independently checked 40 presealed controls, including 34 eligible and six guards (three unverified sharing and three contradictory calibration). All exact support and theta relations agreed with the exhaustive oracle and true parameters/effect supports remained admitted. Unverified sharing did not narrow target; contradictory sharing produced empty exact joint relation. The full evaluation consumed 3.50 CPU seconds.

| Endpoint (eligible 34) | Target-only | Same-extra-data coordinate marginal | Same-extra-data full shared |
|---|---:|---:|---:|
| Exact effect | 7 | 10 | 10 |
| Exact exposure | 8 | 10 | 10 |
| Exact origin | 10 | 11 | 11 |
| Exact full signature | 5 | 5 | 5 |
| Sum effect-set alternatives | 174 | 132 | 128 |
| Sum complete triples | 492 | 350 | 316 |
| Sum feasible target theta | 1811 | 990 | 875 |

The extra calibration measurement gains are modest and the same-information exact model ties the stronger coordinate comparator in exact resolution, while producing smaller conditional support sets. This is **not** a new accuracy gain against the strongest calibrated comparator. Crucially, 23/24 remaining ambiguous effect cases still contain multiple effects under at least one fixed compatible theta. Only one has ambiguity solely across theta. Further stable-parameter calibration alone is therefore a low-yield strategy for this population; independently calibrated contemporaneous reference/control observations are the more relevant next evidence.

Independent result receipt SHA-256 `2b4203c04252ef36c5dbb48a44cf097294c02930ebe70ff3553326c6150b57d9`. Private labels and layouts not distributed. Inherited plus new resource regression methods: 17 passed.
