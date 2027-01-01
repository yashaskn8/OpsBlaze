# Contemporaneous calibrated controls for transient effect ambiguity

The previous matched multi-window experiment found that 23/24 unresolved conditional effect supports were ambiguous even within a fixed admissible topology/susceptibility parameter vector. More stable-parameter calibration does not address transient workload, local-noise and bounded spill ambiguity. This research model uses physically observable, caller-supplied contemporaneous scalar readings to narrow the existing exact finite relation.

## Measurements and assumptions
The original Genesis26 finite paired-resource model remains unchanged. Candidate actions are exact node paired delta, direct resource measurement, service paired delta, or an independently calibrated same-window reference scalar. A reference must be declared nonexposed, without spill, sharing the target-window demand, and independently calibration-verified. Its loading g is a positive integer (1–4) and its noise band bounded. Demand reference c=g*e+noise constrains the service-workload nuisance e; node reference c=g*d+noise constrains node-workload nuisance d. The observation is a physical proxy, not a selected latent true value or effect label. Such conditions require actual independent source evidence in a deployment; the code cannot authenticate these declarations. Invalid/unverified references are unavailable rather than assumed.

A received exact scalar updates the corresponding original numeric band or the inverse reference-demand interval. The latter is mathematically exact over integer units, using ceil((c-noise_max)/g) and floor((c-noise_min)/g). Actual values are not acquired or invented. Local-noise/control-noise degrees of freedom are independent conditional on the declared common demand; violations of this contract require withholding the claim.

## Policies and qualification boundary
All allowed scalar outcomes are exhaustively tested against the same finite physical model, and infeasible outcomes excluded. No possible outcome is selected before measurement. The optimal policy minimizes lexicographically the coordinatewise greatest terminal possible effect-set count, then exposure-set count, then origin-set count, then worst number of scalar reads. The feasibility recursion requires every outcome to admit a policy satisfying all bounds at the remaining unit-read budget. This preserves true compatible worlds, resolves singleton projections only, and leaves irreducible ambiguity explicit.

Two matched policies receive identical initial evidence and actual available menu: greedy exact one-step minimax with a width tie-break and subsequent replanning, and arbitrary canonical informative action order. A cost unit is one exact physical scalar observation, not time or money. All three have the same maximum 1–2 read limit; they can stop earlier if no additional action improves the respective objective. No direct effect oracle read is available to any policy. The original target-only result is included to distinguish added observed evidence from passive diagnostic improvement.

A feasible singleton action outcome provides no new information and is skipped. Numeric scope is the old finite Genesis26 profile. For a missing service observation, if conservative physical bounds could exceed the supported [-128,128] paired-value domain, that action is withheld. At most 12 named read actions and 2 reads; old finite call work bounded by 200,000 and total planning by 2,000,000. Any incomplete matched search withholds all three policies; this is a work bound, not a claim about field latency or memory. More compact support computation would be necessary in much larger systems.

## Disclosed controls
Seven unit methods demonstrate actual algebraic conditional recovery: when susceptibility is already fixed, an observed downstream service delta can still reflect either spill effect or shared workload. A verified contemporaneous control distinguishes these two possibilities with different *actual* observed reference outcomes. Noisy control can leave both possible; missing/unverified no-spill/same-window/calibration conditions do not narrow target; inverse signed integer control semantics checked; oracle effect reads rejected; budget exhaustion withholds matched policies.

No new authentic enterprise deployment, causal effect ground truth, or historical DeathStar score is asserted.

## Independent matched result: reject minimax promotion
W6 sealed 32 fresh controlled operational read banks (fixture SHA-256 `02e2fa7dcbafc2bd39ce2d5b63782bbd140d768f4b992bd3031c21a45a0d9a8f`) before candidate source access, verified the exact global-optimal policy objective and actual selected branch projections on all 32, and retained every true underlying signature. No incomplete projections were counted as decisions. Eight invalid reference actions in four panels were omitted. The independent run consumed 13.78 CPU seconds.

| Actual truth-path endpoint | No reads | Arbitrary | Greedy | Full minimax |
|---|---:|---:|---:|---:|
| Exact effect | 4/32 | 8/32 | 14/32 | 11/32 |
| Exact exposure | 4/32 | 13/32 | 19/32 | 14/32 |
| Exact origin | 3/32 | 12/32 | 20/32 | 14/32 |
| Actual scalar reads | 0 | 61 | 58 | 26 |
| Actual reference reads | 0 | 34 | 19 | 0 |
| Sum remaining effect alternatives | — | 88 | 68 | 75 |
| Sum worst effect alternatives | — | 104 | 95 | 95 |
| Sum worst exposure alternatives | — | 75 | 63 | 63 |
| Sum worst origin alternatives | — | 73 | 56 | 56 |
| Sum per-case maximum policy reads | — | 62 | 61 | 28 |

All methods had the identical eligible unit-cost menu and at most two reads per case. Realized measurement expenditures were not identical, as policies stop at different conditions. Exact minimax spent fewer reads for the same aggregate worst-case ambiguity, but achieved fewer actual exact effect, exposure and origin predictions than greedy, and selected no control reference on actual truth paths. The lexicographic reduction in worst-case alternatives offers no incentive to pursue readings that resolve some outcomes without improving the worst. **Reject candidate minimax as a higher actual exact-resolution method.** The independent extra-observation information gain (greedy 4 to 14 exact effects) requires actual input acquisition; it is not a better passive detector, nor a comparison to field data. No hidden outcome was selected in advance. No tuning was performed on this disclosed holdout.

Independent receipt SHA-256 `bc767cf355a907f36e3db3e7ee7a442f33438c37f7aba5fc606da9e74e7f10b6`. Source unchanged from freeze; seven disclosed unit methods passed.
