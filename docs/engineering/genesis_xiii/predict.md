# Genesis XIII prediction replay

**Research only.** The primary candidate missed 199 of 216 observed five-minute onsets on exposed W2 at one false alert per observed probe-day. The strongest matched XII comparator missed 191. Neither candidate qualifies for runtime promotion. No production call path or permissions changed.

## Reproduction

Run from the main checkout in Windows PowerShell with the existing Genesis XI and XII caches. The second command uses the supervisor's separately acquired panel. Set `$panel` to its local path. Raw evidence stays outside Git.

```powershell
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$env:MKL_NUM_THREADS='1'
.venv\Scripts\python.exe -m scripts.genesis13_predict_eval --cache .venv --development --output .venv\g13\prediction-dev.json
.venv\Scripts\python.exe -m scripts.genesis13_predict_eval --cache .venv --panel $panel --output .venv\g13\prediction-fresh.json
.venv\Scripts\python.exe -m pytest -q tests/test_genesis13_predict.py
```

The development run splits W1 (10–17 November 2025 UTC) into four days for priors and four for calibration. W2 (18–24 November) uses the same 32 probes. Final replay takes priors from all W1, calibrates on W2, and scores the supervisor's later, disjoint roster. Roster and time separation require the acquisition manifest. The scorer hashes the three arrays in C order. All opened populations are `EXPOSED_REGRESSION_ONLY`. The workers share an environment and offer no third-party attestation.

## Forecasts

Each five-minute UTC bin holds maximum loss fraction, maximum mean RTT, maximum RTT, maximum within-measurement RTT range, TTL and any timeout, following [XII acquisition](../../../scripts/genesis12_fetch_w2.py). Missing values stay NaN. [RIPE Atlas](https://ui.prod.atlas.ripe.net/docs/getting-started/built-in-measurements) lists ping 1001 toward K-root every 240 seconds. Its phase against 300-second bins repeats after four slots. Any gain from this phase may reflect observation cadence.

The [predictor](../../../scripts/genesis13_predict.py) emits risk only when current loss is below 10%. It receives six channels. A seventh channel, seconds from bin start to first loss sample, belongs exclusively to the [scorer](../../../scripts/genesis13_predict_eval.py). Online updates at time t only use outcomes through t. Tests perturb future suffixes and check unchanged earlier forecasts.

* The [XII comparators](../../../scripts/genesis12_w2_onset_eval.py) retain smoothed cumulative prevalence and separate five- and eleven-feature online logistic learners. The latter add robust latency, jitter, peak RTT, TTL changes, timeouts and peer information. Their original learning rule accepts partially observed windows. All models share the same complete-window probability evaluation.
* **Hazard** combines six estimates per probe and horizon. A full-history rate shrinks toward the development prevalence with weight 48. A discounted rate uses decay 0.98 and 12 prior observations. Four conditional rates shrink toward the site rate with weight 48, grouping by measurement phase, healthy streak, latency and jitter excursions, and TTL change with concurrent peer loss. Each matured complete window updates log weights by its Bernoulli log likelihood divided by horizon length in slots, with prior log weights discounted by 0.9976. **Renewal** excludes the two telemetry contexts. Differences in predictive log loss estimate incremental performance, without identifying causal effects or an information ceiling.
* **Regime** filters five latent loss intensities using observed healthy-origin transitions. The state persists with probability 95/96 and otherwise redraws from a fixed prior. State rates scale to the one-step training prevalence. Multiplying the transition matrix by destination survival and taking its horizon power gives the probability of remaining healthy. The filter excludes ongoing outages from likelihood updates.

## Alert accounting

After a two-day warmup, every observed healthy-to-loss transition counts once, including unwarned events and the last bin. Missing-to-loss, continuing, escalating and recovering bins are counted separately. The replay does not forecast recovery duration or attribute cascades. Probability metrics use complete healthy-origin windows, tied-score average precision, ten equal-width calibration bins and Brier skill against the sequential prevalence forecast. High-confidence error includes both classes at confidence of at least 90%.

Each model uses its own calibration negative-score cutoff, excluding ties, under 0.1, 1 and 5 false alerts per observed probe-day. The fraction of calibration scores exceeding this cutoff sets a quantile on day two of the target warmup, before the first forecast origin. Each budget applies cumulatively across probes. Every 288 observed origin bins add one probe-day. One available alert is reserved for a threshold exceedance. Excess capacity goes to the highest current positive risks. Each site can have one open alert. Hits refund capacity only after observation. Gaps and right censoring consume capacity and count against lower-bound precision and F1. Realized false-alert rates can differ under equal caps.

Lead runs from the forecast bin close to the first measured loss. Zero seconds earns no hit. W2 lacks sample offsets, so its lead values are bin-end upper bounds. A next-bin hit cannot substantiate five full minutes of advance warning. Archive replay assumes immediate availability at close, with no ingest delay. Paired intervals report estimate, 2.5th and 97.5th percentiles across 2,000 probe resamples conditional on realized shared-budget decisions. Shared routes and repeated observations limit independence.

## Development evidence

[Full development replay](predict_development.json) covers 148.61 observed probe-days and 216 onsets across 16 affected sites. All rows use one false alert per observed probe-day. The last column compares the primary model with sequential prevalence.

| Horizon | XII loss hits | Renewal hits | Hazard hits | Regime hits | Hazard PR area | Hazard Brier skill |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 5 min | 25 | 16 | 17 | 13 | 0.0891 | 0.91% |
| 15 min | 48 | 40 | 42 | 33 | 0.2495 | 2.99% |
| 30 min | 78 | 91 | 92 | 80 | 0.3939 | 5.01% |
| 60 min | 110 | 112 | 109 | 129 | 0.5180 | 5.63% |

At five minutes, hazard warned two affected sites, with 142 confirmed false alerts and six unresolved. Only 43 onsets had a preceding RTT or jitter excursion of at least two robust scale units, TTL change or timeout. Hazard caught two of those 43 and 15 of the other 173. The extra telemetry saved 0.000074 bits per window versus renewal, with paired interval −0.000078 to 0.000244. At 30 minutes the recall difference versus XII loss was +6.48 percentage points, with interval −4.43 to +12.88. These results do not establish reliable incremental information. The original 11.8% figure used a 24-probe subset and thresholds chosen from evaluation negatives. It is unsuitable as a direct comparator here.

[First failed replay](predict_cold_start_failure.json) used all warmup scores, letting cold priors suppress prevalence alerts. [Second failed replay](predict_static_failure.json) omitted day one and added the regime model. Static cutoffs still produced zero five-minute prevalence alerts at one per day. Both preserved outputs carry the original v1 label. The frozen v3 policy allocates excess capacity as described above, equally for every model.

## Evidence limitations

[RIPEstat BGP Updates](https://stat.ripe.net/docs/data-api/api-endpoints/bgp-updates.html) exposes timestamped prefix events and announcement paths. ASN queries omit withdrawals. [RIS archives](https://www.ris.ripe.net/docs/mrt/) offer five-minute collector files. W1 and W2 lack historical probe-prefix and collector-path alignment and verified publication times. The replay cannot attach these updates to the measured path or treat hourly ASN activity as prefix withdrawals. The panels also lack queues, saturation and service topology. [RCAEval](https://github.com/phamquiluan/RCAEval) provides injection-centered cases. Scheduled injections and selected incident windows do not supply continuous background exposure for a false-alert-per-day test. No OpenRCA onset claim is made.
