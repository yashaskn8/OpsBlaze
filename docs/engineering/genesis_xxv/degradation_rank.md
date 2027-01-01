# Event-balanced prospective degradation ranking

Offline research; no product alert changes. The strong previous April
survival model remains comparator. August's model-specific hazard candidate
was rejected. No April, June, or August outcome is used to train or tune
this alternative. No new inference API, model package or model identifier
predictor is introduced.

## Fixed alternative mechanism

Rather than another HGB feature tweak or categorical model prior, directly
train a small NumPy pairwise ranker to distinguish dated impending failures
from observable verified healthy controls in the **same calendar issue day**.
It uses only the preceding 62 older historical training members (January,
November, December 2025 and February 2026) with exact previously published
identities. The metric endpoint and candidate loss are distinct: candidate
minimizes event-balanced paired ranking loss (not a calibrated probability
or substitute for actual issued warnings).

Six observed SMART raw channels (5, 187, 188, 197, 198, 199) contribute
89 total covariates including raw observed log levels, missing flags,
consecutive same-model-epoch exposure for the newest interval and earlier
up to seven days, recent positive log increments, decayed earlier increment
rate, observed acceleration, positive increment counts and recency, observed
new-from-zero onset, reset/decrease and static-positive flag. Cross-channel
co-activation, exposure/missing/reset counts, age, capacity and valid observed
temperature/temperature change give contextual features. A missing value is
not a healthy reading; missing lag intervals, model changes and counter
resets end the corresponding historical activation chain. Only the
origin and preceding seven calendar observations can influence features.
Device/model identity is used only to prevent crossing source epochs and
for warning state, not a predictive feature. SMART observations are not
independently verified causal physical failure types.

For each source first-failure's eligible positive three-day origins, use the
exact strict calendar endpoint. Take 16 controls per origin within that same
issue date, all with verified complete negative follow-up: 8 uniform valid
negatives, 4 from high observed conventional error level, 4 from high actual
recent conventional counter increase. Hard pools are fixed top-tail training
subsets, no outcome data from September. Censored/unknown origins do not
train as healthy. Each distinct first failure contributes the same total
positive ranking weight regardless of its number of eligible origins.
Pairs do not invent a physical health ground truth beyond the explicitly
defined dated observed event horizon.

The locked 32-hidden-unit tanh ranker learns
log(1 + exp(-(score(positive)-score(negative))))
with L2=.005, fixed initialization seed 25025, 800 Adam updates
of 256 pairs, step size .0025. Normalization is trained on older paired
features only and clipped to ±8 standard units. This non-HGB candidate's
output ranks risk and does not represent calibrated physical failure odds.
Training ordering/loss is not measured warning effectiveness.

## Fresh later calendar protocol

The independent evaluator reserves Sep4–20 2026 within the official public
[Backblaze Q3 archive](https://f001.backblazeb2.com/file/Backblaze-Hard-Drive-Data/data_Q3_2026.zip)
listed in [Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data).
Seven-day pre-roll Sep4–10 preserves observable history, and target
failures Sep11–20 include three last follow-up-only days. This is later and
nonoverlapping with all earlier qualification and training windows.
Every pre-roll notification still costs one slot. Both arms use the same
fixed 0.5 actual issued warning slots per thousand eligible origins on
each date, three-day cooldown and distinct target event endpoint. First
observed target failures with no eligible origin remain in denominator;
unresolved outcomes remain unresolved. Independent paired event gain/loss
and bootstrap interval determine whether there was a material
equal-workload gain, not classifier training scores.

The source-only pre-fit identity is
55d01df4920a635ca865efc57b046b7a53103fda3c5ef5e5f3def53ea5a5e224.
A single local historical fitter refits the exact strong previous survival
digest b9ab95475fc321d1bc3f1ebeedc0ec0f672283c1a92ff00cdeb7070336258e11,
checks the original sampled strict risk-set counts, and verifies native
sklearn versus optional exact shared-tree hazard inference on historical
rows (unsupported versions use native path). It fits the ranker without
holdout access, records immutable model/source identity and pair counts, then
waits for the separate assessor's exact digest acknowledgment before opening
September. No untrusted deserialized model and no duplicated fit.
Numerical versions match the previously qualified experiment:
NumPy2.3.5, scipy1.17.0, sklearn1.8.0 and pyarrow25.0.1.

Five focused authored controls passed: actual finite-difference pairwise
gradient oracle, deterministic training on label-independent toy controls,
future/older perturbation invariance, explicit missing/reset/stability/onset
separation and pair accounting/negative-pool membership. These are functional
validation, not natural warning recall gains.

A separately expressed authored trajectory enumeration oracle exercised
144 randomized missing-value, reset, gapped-calendar and model-epoch panels:
10,916 origins × all 89 features matched the direct per-channel literal
equations, maximum absolute floating error 1.2122169295e-6.
[Oracle source](degradation_oracle.py) and [aggregate](degradation_oracle.json)
are reproducible; this is distinct from independent evaluator tests and
the chronological forecast result.

Actual older training extraction reproduced the same 1,324,554 sampled
survival person-periods and 1,285 positives. Candidate pair dataset:

| Older calendar | Positive origins | Eligible panel-local first-failure episodes | Verified control pairs |
|---|---:|---:|---:|
| Jan 2025 | 609 | 237 | 9,744 |
| Nov 2025 | 254 | 108 | 4,064 |
| Dec 2025 | 54 | 24 | 864 |
| Feb 2026 | 343 | 137 | 5,488 |
| Total | 1,260 | 506 | 20,160 |

No test labels entered pair construction. Panel-local episode count does
not establish a cross-calendar unique-drive count.

## Actual pre-holdout fit

Combined older source reconstruction, pair extraction, exact survival refit,
strong-baseline optimization parity and new ranker fit took **137.104 seconds**
(one requested numerical thread). Strong baseline digest reproduced.
Ranker digest 803a95a77e67d87091f74cbbbeca89b903c7e1495f94bce14d4a564ae6df6f3d;
[complete freeze receipt](forecast_freeze.json) SHA-256
209ff9fa3e7852182a0cc403636a4453840fe0d31d067cd71d636a848cde1126.
The prespecified 800 optimizer steps reduced older training pair loss from
0.794505 to 0.323254; fitted older pair ordering was 88.43%. These are
training-only fit diagnostics, not held-out forecasting accuracy or
calibrated hazard. On 4,096 matched older feature rows the frozen survival
baseline produced bitwise equal all three native hazard probabilities and
cumulative risks with shared-tree inference. 20 of 120 trees depend on the
hazard offset. One measured native/optimized pass was 0.108340/0.058223s;
the full September run is measured separately.

## Actual September chronological holdout — candidate rejected

The evaluator verified the eight exact source identities, all 62 earlier
member/Parquet hashes and all 17 newly reserved September members, then
unlocked the exact model receipt gate. The complete score process exited 0.
Actual evaluation time **190.456 seconds** (load, both models' 5,148,065
eligible forecast origins, dispatch and exact accounting). One numerical
thread requested; no repeated fit, no candidate selection from September.
The lower runtime of this two-model experiment does not justify promotion
of an inaccurate ranker, and is not a matched runtime comparison to other
calendars or architectures.

Authentic source has 6,253,160 drive-days and 190 first observed failure epochs
in the full 17-day panel; target September 11–20 events 112, of which 95 are
eligible. Forecast-origin table: 342 positive, 5,133,133 verified negative,
14,590 unresolved. Exact realized charge is 2,566 issues in each arm,
including 1,281 pre-roll notifications. All prior-window true and
unresolved warnings consume capacity.

| Metric | Exact earlier survival | Pairwise degradation |
|---|---:|---:|
| Issued | 2,566 | 2,566 |
| Target first failures warned | 33/112 | 16/112 |
| Unconditional recall | 29.46% | 14.29% |
| Known false | 2,330 | 2,172 |
| Unresolved | 193 | 371 |
| Prior-window positive | 10 | 7 |
| Target hits from preboundary issue | 8 | 10 |
| One/two/three-day lead hits | 9/10/14 | 2/5/9 |
| Lower target precision | 1.286% | 0.624% |

Pairwise ranker lost 17 net target failures: 6 gains, 23 losses,
candidate-minus-baseline **−15.18 percentage points**, paired event
bootstrap interval **[−24.11,−6.25] points**. Reject the candidate. The
better-looking known-false count masks 178 extra unresolved notifications.
The unresolved proportion at the same charged workload increased from
7.52% to 14.46%. This finding supports a future investigation of
informative observation withdrawal as a distinct competing risk, not
treating unresolved devices as healthy or as verified imminent failures.
It does not establish that withdrawal caused the candidate's losses.
The high training pair ordering did not transfer to the extreme-tail
actual warning budget. The exact fully qualified survival baseline was
stronger in this later population; its 29.46% is a scoped replication, not
a claim of improved version performance. September is now exposed,
not a fresh population for future tuning.

[Actual aggregate September receipt](forecast_september.json) SHA-256
18ba5328ccc868646bf6b0f36c8b484d7ff72e0863ea85e4fb1a61d687fd4469.
Separate evaluator raw source and issue-ledger qualification is retained
with its own receipt. **Do not activate, substitute or retune the rejected
ranker based on this holdout.** No natural forecast accuracy improvement
for the new method is claimed.
