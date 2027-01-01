# Disk failure forecasting: three-day rolling-state trial

Research only. No model is connected to recovery, product telemetry or alerting.
Source: [Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data).
No serial identifiers, row-level telemetry or fitted model files belong in Git.

## Why a new comparison is necessary

Genesis XVIII's August damage model ranked below histogram boosting (average
precision 0.01393 vs 0.02316). An issued warning is a different endpoint:
damage matched 20 failures with 989 known false episodes, boosting 21 with
1,784, and logistic regression 25 with 1,141. Equal nominal false-alert thresholds
did not produce the same workload. Of 48 evaluable three-day failures with
no positive conventional counter at eligible origins, 32 had incomplete SMART
readings. No model in the published three-day scorecard detected any of the 48
at the nominal one-per-thousand cutoff. An absent reading is not proof that
there was no precursor.

## Candidate, fixed before development scores

For nine raw SMART counters, record directional activity (whether the value
increased, not how many defects it represents), weighted observation exposure
and counter resets. The trailing window contains at most seven complete,
consecutive device-day intervals; weights halve every two days. A decrease
ends that channel's previous counter history. A gap, serial change or model
change stops propagation. Missing readings stop that channel. Also estimate a
bounded, weighted temperature change and its observed exposure. These 29
features are not physical latent-health labels. Combine them with the 51
unchanged XVIII predictors in boosting. The 51-feature boosting comparator
has the same learner, training subset and hyperparameters. Logistic and
growth-rule baselines are retained. No model names enter the classifier.
The staged scorer only opens the final panel after a previously recorded fit
and calibration receipt is reproduced. This protocol inside a shared cloud
computer is not independent external custody.

## Source dates, outcome and gate

- Train: January 1–20, 2025; development: March 18–31; calibration: May 1–14.
- August 18–31 was previously inspected and cannot count as fresh. The new
  chronological evaluation was designated as November 17–30 before fitting.
- Primary horizon: three days. Preserve XVIII's serial/calendar eligibility,
  administrative and incomplete-followup censoring, issue-date matching,
  cooldown, missing-history accounting, and alarm thresholds frozen on May.
- Primary nominal false-row budget: one per 1,000 verified negative origins.
  Report actual false episodes, unresolved episodes and false rows as well.
  No post-hoc threshold selection to match November false counts. Additional
  budgets (0.1 and 5) are descriptive. Do not claim equal realized workload
  when workloads differ. New-device and new-model strata have their own
  denominators; an empty stratum does not demonstrate generalization.
- AP and Brier skill are secondary. A gain in AP is not a gain in event
  recall at controlled workload. Do not promote on gains that require a
  higher burden or on a paired interval consistent with no gain.

## Reproduce with a private cache

Use the repository's numerical research environment (NumPy, SciPy, scikit-learn,
PyArrow). Set OPENBLAS_NUM_THREADS, MKL_NUM_THREADS, OMP_NUM_THREADS and
LOKY_MAX_CPU_COUNT to 1. Commands take explicit paths and work on Windows
or Linux; only cloud Linux ran this trial. Use your own empty receipt folder.
HTTP acquisition is explicit, range-limited, and separate from fitting.
Per-day hashes and member-level CRC verification permit interrupted runs to
resume. Do not mix different cached schemas or library versions.
A byte-identical estimator fingerprint is only expected for the same numerical
environment and source; it is not a scientific correctness guarantee.

    python -m scripts.genesis19_backblaze_acquire --daily-cache PRIVATE_CACHE --split train --split dev --split cal
    python -m scripts.genesis19_backblaze_trial --daily-cache PRIVATE_CACHE --receipts PRIVATE_RECEIPTS
    python -m scripts.genesis19_backblaze_acquire --daily-cache PRIVATE_CACHE --split final --frozen-receipt PRIVATE_RECEIPTS/freeze.json
    python -m scripts.genesis19_backblaze_trial --daily-cache PRIVATE_CACHE --receipts PRIVATE_RECEIPTS --evaluate final

The untouched assessor, not the model author, should run the last two
commands. Each study must preserve the previously opened study populations
and disclose exposure; replaying these dates later is not a fresh evaluation.

## Why additional public telemetry is not added to the denominator

[SmartHW](https://github.com/hwcloud-RAS/SmartHW) defines a DRAM
uncorrectable-error event, a 15-minute minimum lead and a seven-day warning
window. That endpoint is not a three-day drive failure and would need separate
module identity, observation windows, workload and class-imbalance scoring.
The [Alibaba 2017 cluster trace](https://github.com/alibaba/clusterdata/blob/master/cluster-trace-v2017/trace_201708.md)
publishes a 24-hour production trace but only 12 consecutive hours of usage.
It cannot provide three complete days of device follow-up. Neither dataset
was used for training or reported as independent disk-failure evidence.

An independent evaluator can avoid repeated development and calibration
predictions by using the committed policy's externally recorded digest:

    python -m scripts.genesis19_backblaze_replay --daily-cache PRIVATE_CACHE --receipts PRIVATE_RECEIPTS --expected-freeze-sha256 SHA256 --evaluate final

This still refits and verifies the estimator and the training, development and
calibration input manifests. It never unpickles a model. Full policy replication
uses the longer trial command above.

## Actual exposed-development result

The restored January panel contained 6,101,766 drive-days (249 failure flags).
March contained 4,354,297 (182 flags) and May 4,355,778 (157 flags).
All 48 source members matched the XVIII compressed member fingerprint prefixes,
published row counts and failure counts. Per-member full SHA-256, CRC32 and
local compact-file digests are in [forecast_sources.json](forecast_sources.json).
The restoration read 545,699,610 compressed member bytes, not three full quarterly
archives. Reencoded compact Parquet files are not byte-identical to the earlier
Windows cache. On May 12 the original member really has just 245,997 rows;
missing later readings may censor follow-up instead of becoming healthy labels.

Three-day average precision on the exposed March development panel:

| Method | AP |
|---|---:|
| XVIII growth rule | 0.034924 |
| Matched logistic | 0.029649 |
| Matched boosting, original 51 features | 0.022061 |
| XIX boosting, 51 original + 29 history features | 0.020510 |

The new features did **not** improve development ranking. This observation
did not trigger retuning. March does not establish fresh warning performance;
the prespecified primary comparison concerns issued alert episodes, alongside
actual workload, against thresholds fixed in May. The historical growth-rule
AP exactly reproduces to the reported precision; fitted estimators are new
cloud fits, not replicas of Windows binaries. Linux used Python 3.12.16,
NumPy 2.3.5, SciPy 1.17.0, scikit-learn 1.8.0 and PyArrow 25.0.1.
Twenty-eight focused checks passed (22 inherited and 6 new). They verify code
and receipt behavior, not forecasting accuracy. This trial did not independently
rerun the entire Windows suite, quantify one- or seven-day gains, or show a
cross-domain improvement.

The model and policy [freeze receipt](forecast_freeze.json) has SHA-256
`2574962246a80f11247cba8521891f55163f51a2e1c6629492c9ca4ed6d520c6`.
The assessor received this commitment before anyone fetched the designated
November members. At one nominal false row per thousand, the candidate
threshold was 0.013343466445803642 versus matched boosting 0.01363986637443304;
corresponding logistic and growth thresholds are in the receipt. These raw
ranking scores are not cross-method comparable risk probabilities.

## Final chronological qualification: November 17–30, 2025

**REJECT production promotion.** After May thresholds and fit identities were frozen, the independent evaluator retrieved all 14 declared days, re-fitted January, matched the frozen serialized-estimator digest before opening November scoring, then independently checked every eligibility row and issued warning ledger. This is an authentic later historical calendar holdout, procedurally separated within one team; not an independently monitored production alert service.

- 4,719,894 rows, 338,013 drives, 134 observed first failures, of which 108 have an eligible origin.
- 3,708,529 scored origins: 254 positive, 3,703,479 verified negatives, 4,796 censored. Alternative calendar and episode enumeration agreed on every origin and all four comparator warning ledgers.
- Nominal one false row per 1,000 verified healthy origins, fixed in May: temporal-state boosting warned 19/134 observed failures, identical to matched HGB 19/134 (four gains and four losses; paired 95% interval −4.48 to +4.48 percentage points). New state model had 2,245 known false episodes versus 2,207 for HGB; actual false rows per 1,000 were 1.755 vs 1.850, both exceeding the nominal budget. Lower episode precision (0.823% vs 0.838%) and no net event recall gain negate the row AP gain (0.00972→0.01319).
- Logistic regression warned 11/134, simple growth rule 9/134 at lower known false-episode counts (1,202 and 1,131 respectively); different realized workloads are not a matched-burden superiority result.
- New-device failures warned 2/10 vs 1/10 by matched HGB; new-model 0/1 both. Small populations do not establish unseen-model generalization. Recorded-conventional-error-free eligible failures: 2/37 vs 1/37; 19 of those 37 had incomplete SMART readings.
- No retuning on November labels, no live deployment, no default replacement, no claim of improvement in natural-failure operational warning effectiveness.

[Final aggregate receipt](forecast_final.json) · [Independent calendar and warning ledger check](independent/data/forecast_check.json) · [Independent replay oracle](independent/forecast_recheck.py). Freeze SHA-256 `2574962246a80f11247cba8521891f55163f51a2e1c6629492c9ca4ed6d520c6`; final receipt SHA-256 `ac6403cc44a0ec9db20447de746013ddad47bdc20ae28898a6b1bb4ff1d45ee2`; independent check SHA-256 `6deca248c06a4be644038239491d548de4eaaeaf91d0006941439469ec642f5d`. All 62 day-level Parquets and manifests (19,531,735 raw drive-days) were preserved and hash-checked outside Git. These dates are now exposed, not a new unseen population.
