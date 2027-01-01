# Structural distinction: resource exposure is not counterfactual effect

## Root limitation
A pressure origin, a service colocated with pressure, and a service actually affected are different objects. An exposed service can have zero susceptibility or enough headroom. A nonmember can be affected through a verified transport relationship. A shared workload change can produce positive telemetry delta without any resource stress. Therefore a correct co-membership set cannot by itself establish harmed services; replacing raw victim labels or pretending a more accurate co-location score is causal accuracy would be invalid.

This explicit finite model tests conditional identification of effects from paired telemetry using source-bound assumptions. Resource pressure x is a sparse vector of nonnegative integer units; candidate complete topology matrices A specify co-location. Node delta is x+d (common node demand). p=A*x gives direct pressure exposure. Independently supplied response susceptibility s_i is a bounded integer; direct effect h_i=s_i*p_i. Effect m_i=h_i+spill_i, with independently supplied direct transport bound on spill_i. Service delta is y_i=m_i+loading_i*e+local_noise_i, where e is shared service workload and local_noise_i belongs to a declared interval. An optional independently supplied e-d interval couples node and service demand. Under the contract, removing all x at identical demand/noise eliminates every m_i. This is a conditional joint counterfactual model, **not** a claim to know the correct physical susceptibility or transport graph from passive time series.

The result separates three support sets:
- origin: positive resource pressure x;
- exposure: direct pressure p exceeding declared per-service threshold;
- effect: m exceeding declared per-service effect threshold.

All compatible full support triples are returned; exact means a singleton projection, not a point guess. Invalid or incomplete evidence does not authorize any operational action.

## Strong matched baseline
The factorized comparator receives identical inputs and assumptions. It preserves the joint exposure/origin signature, accepts observed node/resource bands and computes valid response, spill and nuisance possibilities. Each service can independently choose a compatible physical world within that signature, however. The exact candidate requires all observed services to agree on the **same** latent world. Both preserve uncertainty and allow missing measurements; the candidate narrows the baseline's logically relaxed support.

A disclosed control shows the mechanism: one stressed direct member with uncertain zero/positive susceptibility, one nonmember with no spill, service delta 2 for the member and 0 for the control. Without the control's joint constraint, drift 2 can account for the first delta with no effect. In the joint model the zero control fixes drift to 0 and the member must suffer effect 2. This is not merely a higher threshold or more samples. Another disclosed control demonstrates incompatible service deltas passing every separate marginal and failing joint consistency.

## Bounds and assumptions
Finite integer profile, at most 12 resources/services each, 8 explicitly supplied topology alternatives, 2 active resource origins, strength 1..5, susceptibility 0..3, common demand [-8,8], local noise [-8,8], nonnegative bounded one-hop spill (not an arbitrarily inferred feedback graph). Conditional spill and local noise are independent degrees of freedom; real correlated spill/noise could violate the model and must be supplied or separately validated. A zero effect support means no above-threshold effect under these assumptions; it does not certify healthy operation from all causes. Broad domains may exhaust the declared 200,000-unit work bound; both matched projections are then withheld.

Nine disclosed unit tests cover exposed-no-effect, spill-not-exposed, positive-workload null, shared control identification, contradictory global evidence, unknown response, ambiguous topology, budget exhaustion and invalid contracts.

## Independent qualification
W6 froze and independently enumerated 48 new controlled paired operational cases. Both complete factorized and joint support relations matched the independent finite oracle on all 48, and retained all true worlds. No incomplete observations were substituted for negative outcomes.

| Conditional endpoint | Factorized | Joint |
|---|---:|---:|
| Exact effect support | 20/48 | 24/48 |
| Exact exposure support | 22/48 | 23/48 |
| Exact origin support | 18/48 | 20/48 |
| Exact full support triple | 9/48 | 11/48 |
| Total distinct effect alternatives (sum over cases) | 130 | 102 |
| Total full support triples (sum over cases) | 346 | 267 |

The complete independently timed run consumed about 0.262 CPU seconds. Eleven cases included spillover effect beyond direct exposure; 22 included a directly exposed service below the effect threshold. There were 23 genuinely empty effect supports, including 16 zero-pressure shams. Under the available same finite information 24/48 cases still admit multiple effect supports; they are conditional nonidentification, not correct positive harm decisions. This is an 8.33-percentage-point exact-effect support improvement over the specified same-information relaxation. It is not a real-world victim/privacy/security detection metric. No new independent real DeathStar topology/susceptibility cohort was available, and all historical field scores remain unchanged.

Independent receipt SHA-256 `fde43ed0d83081c653100c8f94f7f126e0ea368350ba82d6fd8c48d1d9bd329b`. Only the aggregate is distributed; raw held layouts and labels remain with the evaluator.
