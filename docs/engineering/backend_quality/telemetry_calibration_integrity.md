# Telemetry ranking and selective-calibration integrity corrections

These are local numeric/evaluation correctness fixes, not a new detector, historical score change or forecast accuracy gain. No external calls or held-out data access occurred.

## Undefined robust service ranking

`service_scores` (and its ordinary/dependency rankers) previously checked only the final score, not its robust center or scale. The entirely finite series `[-1.5e308,1.5e308,-1.5e308,1.5e308,1e308,1e308,1e308]`, onset/window 4, horizon 3, produced score `0.0`: the scale overflowed to infinity and hid finite deviations. The sibling causal and temporal scorers already refused the unrepresentable baseline. The service scorer now uses the same explicit `MetricScoreOverflow` refusal for non-finite center, scale or score. The exception remains a `ValueError` subtype; finite ordinary arithmetic and ranking remain unchanged. 120 independent ordinary ranking controls passed. Three extreme center/scale/deviation controls reject through all three ranker APIs.

## Calibration and selective risk accounting

Previously `expected_calibration_error([1,0],[NaN,0])` returned ECE 0 while the invalid sample was silently omitted from bins but retained in the denominator. A score of 2 was clipped to 1 and a fractional label of 0.75 was accepted as an empirical rate; the combined calibration evaluator cast noninteger labels to integers. Require aligned, nonempty, finite unit probability and exact binary label vectors before any bounded endpoint clipping for numerical logit stability. The existing valid endpoint clipping in model fitting is unchanged. Invalid bin counts are refused. The adaptive conformal algorithm itself is not changed or newly qualified.

Selective accuracy and AURC also depended on the incoming row order of tied confidence values. A public two-row evaluation, same score `[0.8,0.8]`, reversed labels `[1,0]` versus `[0,1]`, gave selective accuracy 1 versus 0, AURC 0.125 versus 0.375, and incorrectly claimed 15% abstention when selecting one of two rows. In the corrected calculation both orders give expected selective accuracy 0.5, AURC 0.25, and realized abstention 0.5. The reported selective score and curve explicitly average uniform orderings within exact confidence ties; they are not claims that a particular tied order actually achieved that result. The historical trapezoid on coverage 1/n through 1 is preserved. The 85% target still selects `max(1,floor(0.85 n))` items, but the abstention field reflects its actual finite-population fraction.

The evaluator computes group error totals and expected fractional prefix error without recomputing a mean for every prefix. This changes work from quadratic to sorting plus linear processing; both implementations use O(n) storage. Independent brute-force averaging across tie orders (132 small cases) and input permutations match. Untied comparisons over 239 population sizes match the historical curve and selective-accuracy convention (actual abstention is corrected).

Local measured 3-run medians, untied matched metric arithmetic (not entire model fit/inference):

| Rows | Previous seconds | Corrected seconds | Approximate speedup |
|---:|---:|---:|---:|
| 5,000 | 0.13348 | 0.00110 | 121x |
| 20,000 | 0.28054 | 0.00486 | 58x |
| 50,000 | 1.32672 | 0.01671 | 79x |

The arithmetic results were equal under untied ordering. Timing is local and environment-dependent; the new routine allocates O(n) temporary arrays and does not claim a memory reduction. Nineteen new tests and twenty selected inherited telemetry/calibration tests passed. Selected Ruff checks passed. Eleven invalid input patterns are rejected by ECE and by both validation/test roles of the combined evaluator. Historical evaluation receipts are unchanged, and these tests do not establish improved production anomaly or forecast accuracy.
