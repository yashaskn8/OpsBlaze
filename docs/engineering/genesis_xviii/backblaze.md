# Prospective drive failure replay

## Scope and custody

[Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data) supplied daily snapshots. The [design](design.json) assigns January 1–20, 2025 to fitting, March 18–31 to exposed development, May 1–14 to calibration and August 18–31 to the final chronological replay. This is a historical simulation on a shared Windows machine. All opened slices are now exposed regression data. No production model, alert or automated action is enabled.

The [fit receipt](backblaze_models.json) records the fitted-object fingerprints, source URLs, member counts, abbreviated compressed-member hashes inherited from the original ingestor, complete manifest and Parquet SHA-256 digests, and development choice. The [calibration receipt](backblaze_thresholds.json) binds the fit and scoring code to May-only cutoffs. Both are checked before reading August. [Final evidence](backblaze_final.json) binds both receipts to the held-out source and results. Only aggregates are published. Drive identifiers and model binaries remain local. A digest of a locally serialized estimator verifies identity within this environment. External replication requires the same libraries, cache contents and source bytes.

## What changed

Genesis XVII used test negatives to set thresholds and let adjacent rows stand for adjacent calendar days. The new replay uses exact one- and three-day offsets on a serial and resets history on model changes. A date can never use its failure-day measurements or post-failure rows. A positive origin has a recorded failure one through H calendar dates ahead, even if an intervening date is absent. A verified negative requires H consecutive observed follow-up dates. Other origins are censored. Censored alerts remain in workload and lower-bound precision. Administrative right censoring removes origins in the last H days for every method. First failures without an eligible origin remain unconditional misses.

The [matched comparators](../../../scripts/genesis18_backblaze_fit.py) retain XVII's logistic and histogram boosting settings, 20% device sample plus failing devices, 51 calendar-corrected features and approximate sampling correction. The same scorecard includes training prevalence, a power-on-hours ranking and the XVII error-growth rule. These rules are rankings with heuristic raw scales. Calibration is reported separately.

The [candidate](../../../scripts/genesis18_backblaze_hazard.py) fits a penalized logistic hazard at each horizon. It distinguishes existing damage from growth or clearing of counters 5, 187, 197 and 198, concurrent changes, earlier growth, cumulative slope and power-on hours. All positive rows and a random 4% of verified negatives enter fitting, followed by a log-odds correction. A second variant adds changes in auxiliary counters, missingness, power-hour resets and temperature deviations relative to the training model's median and interquartile range. Models with fewer than 100 usable temperature observations get a neutral thermal contrast. Model names do not enter the classifier. Counter meaning, units and missingness can still vary by manufacturer.

March three-day average precision chose damage (0.03201) over the expanded trajectory variant (0.03129). The simple growth rule achieved 0.03492. Both candidates and all comparators remain visible at every horizon.

## Scoring

* Strictly exceed the May negative order statistic at 0.1, 1 and 5 false alerts per 1,000 verified healthy drive-days. Ties at the threshold do not fire. No test-time correction limits overshoot.
* [Episode scoring](../../../scripts/genesis18_backblaze_alerts.py) issues once per consecutive run and suppresses new starts within H days. An early false alert receives no credit if the same run later enters the warning window. The persistence policy requires consecutive calendar days unless the rarest May threshold is exceeded. Mean and median lead measure calendar dates from first successful issue, with no sub-day timing claim.
* Row event recall credits any qualifying row. Episode recall credits only issued alerts. Both divide by failures with a forecast origin. Unconditional episode recall divides by all observed first failures. The paired 95% interval uses 2,000 event resamples conditional on this fleet. It does not cover shared environmental shocks.
* The no-recorded-error group has no positive value in any of the four conventional counters at eligible positive origins. Missing counters are counted within that group. This is evidence about available observations, without implying intrinsic unpredictability.
* May risk strata use quantiles through 99.99%, collapsing duplicate cut points. Each stratum shrinks toward the May base rate with 50 observations of prior weight before monotone isotonic pooling. August reports raw and recalibrated Brier skill against January prevalence and observed versus expected counts for every stratum. Ranking and workload use the original scores.
* Device- and model-disjoint slices exclude the union of January, March and May identifiers. Empty and zero-positive slices are retained. Serial reuse without a model change and causes of disappearance are unobserved.

## August results

The August slice contained 4,546,263 rows from 326,367 devices and 190 first failures. At a nominal one false row per 1,000 verified negative origins, the May thresholds overshot the budget. Each hit column counts unique failures. Histogram boosting and logistic regression use the same episode policy.

| Horizon | Evaluable failures | Damage row hits | Damage episode hits | Boosting episode hits | Logistic episode hits | Damage false rows per 1,000 |
|---|---:|---:|---:|---:|---:|---:|
| 1 day | 153 | 34 | 7 | 10 | 6 | 1.504 |
| 3 days | 159 | 42 | 20 | 21 | 25 | 1.541 |
| 7 days | 161 | 46 | 25 | 24 | 23 | 1.551 |

Three-day average precision was 0.01393 for damage, 0.02316 for boosting and 0.01231 for logistic regression. Of 1,044 issued damage episodes, 989 were false, 35 unresolved and 20 matched. Median lead among matches was two days. Unconditional recall was 20/190. Among 48 evaluable failures with no recorded conventional error the model caught zero. The device-disjoint population had only eight failures and the new-model slice had none. Reject promotion because of excessive workload, poor transfer evidence and losses to matched baselines.

## Reproduction

Use the original local cache under `%LOCALAPPDATA%\OpsBlazeCache\backblaze`. The replay requires the January/March, May and August Parquet files and their original manifests. It makes no downloads. Existing differing receipts are rejected. The Windows model receipt used CRLF. The scored Python files and later receipts used LF. The aggregate tests reconstruct these original byte streams after Git line-ending conversion. For a separate numerical replication, set an empty receipt directory as shown below. A newly created receipt will have its own timestamp and digest.

```powershell
$env:OPENBLAS_NUM_THREADS='1'
$env:MKL_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$env:LOKY_MAX_CPU_COUNT='1'
.venv\Scripts\python.exe -m pytest -q tests/test_genesis18_backblaze.py tests/test_genesis18_backblaze_receipts.py
.venv\Scripts\python.exe -m scripts.genesis18_backblaze_audit
.venv\Scripts\python.exe -c "from pathlib import Path; from scripts import genesis18_backblaze_prospective as run; run.DOC=Path('.venv/g18/backblaze-replay'); run.main()"
```

## Other operational domains

[Alibaba cluster traces](https://github.com/alibaba/clusterdata/blob/master/cluster-trace-v2017/trace_201708.md) distinguish hardware and software outages and include machine utilization. [SmartHW](https://github.com/hwcloud-RAS/SmartHW/blob/main/readme.md) provides field memory-error observations. These need separate machine-time denominators and eligibility rules. [DBPA](https://github.com/hjhhsy120/DBPA) reproduces database anomalies experimentally. [RIPE Atlas](https://ui.prod.atlas.ripe.net/docs/getting-started/built-in-measurements) measures network targets. Neither supplies a drive-failure outcome. No cross-domain pooling or separate new qualification is claimed.
