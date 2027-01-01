# Three-day drive failure warnings: dispatch, not row ranking

**Offline research.** No alerts, automatic repair or model changes in the application.
Source: [Backblaze Drive Stats](https://www.backblaze.com/cloud-storage/resources/hard-drive-test-data).
A correct outcome is a distinct first observed drive failure preceded by an
actually issued warning one through three calendar days earlier. A high score
without a notification is not a correct warning. A notification outside that
window gets no credit for a subsequent failure.

## Why change dispatch instead of the classifier?

At its frozen primary threshold, the previous November boosted classifier's
7,063 above-threshold readings included 35 unique impending failures. Only 19
of those failures had an issued warning with sufficient lead. Persistent
above-threshold scores were joined into one episode regardless of duration;
a prolonged concern could therefore outlive its only notification. The 16
other failures are an opportunity for diagnosis, not automatically recoverable.
Of all 134 failures in the short November panel, 26 had no eligible forecast
origin; the maximum attainable unconditional recall on these dates is 108/134.

Genesis XX keeps the January-trained 51-feature boosted classifier, its May
threshold, the XIX calendar, pre-failure eligibility and all first failures
in the denominator. No new temporal learner or additional labeled January
data is used. Only the decision about which drive gets an alert today changes.

## Frozen comparisons

1. **Legacy** starts an above-threshold episode only at the beginning of a run
   of consecutive high-scoring days and suppresses starts within three days.
2. **Risk renewal** ranks eligible drives by the unchanged HGB score. An
   already warned device/model epoch stays out of the queue until its
   three-day coverage expires.
3. **Hybrid** uses the same eligibility and expiry. For every four available
   daily slots it reserves one for positive recent growth in conventional SMART
   errors. Priority is the sum of positive one-day log-counter changes plus
   one half the corresponding three-day sum. Only actually observed, unchanged
   model-epoch histories count. Slots without positive growth backfill by HGB risk.
   Device identity is used only for state and a deterministic tie break.

Two distinct workloads are prespecified: (a) exactly as many notifications as
the incumbent policy would issue **on that date**, using today's scores and its
own previous state, never future outcomes; (b) a fixed cap of 0.5 issued
notifications per 1,000 eligible origins, floored daily. The matched legacy
schedule is NOT the same as the fixed-cap experiment. Known-false, unresolved
and duplicate-positive notifications consume capacity in both. Count a unique
failure only once. Compare gain and loss on matched failures rather than
comparing percentages across months. The study does not estimate human review
cost, production precision, confidence in SMART hardware fault labels, or
generalization to other providers.

## Reproduction

Use Python with the pinned numerical environment (NumPy 2.3.5, SciPy 1.17.0,
scikit-learn 1.8.0, PyArrow 25.0.1); use one BLAS/OpenMP thread, including for
replay. Acquire the authentic Jan 1–20 2025 fitting days with the XIX range
loader, and use its published May calibration receipt. No March or May
redownload is necessary: no parameters were chosen from those data in XX.
Freeze with `python -m scripts.genesis20_forecast --phase freeze --cache
PRIVATE_DAILY --receipts PRIVATE_RECEIPTS --historical-freeze
docs/engineering/genesis_xix/forecast_freeze.json`. Supply the resulting
independently recorded `--expected-freeze` for `--phase november` or
`--phase december`. The assessor alone should open a new held-out period.
November 17–30 is EXPOSED. December 18–31 was reserved after a review of
all publicly documented earlier window dates and before candidate scoring;
public data and shared-team procedural separation are not external validation.
A fresh candidate must not reuse December as a blinded validation.

The range reader opens the official fourth-quarter ZIP central directory with
`scripts.genesis19_backblaze_acquire.members` and retrieves the fourteen
declared compressed day members with `day` (set its BASE to the private cache
location). It validates each member's CRC and captures SHA-256 before emitting
compact local Parquets. Never publish those files, serial identifiers, model
binaries or row-level warning ledgers. The optional `--private-ledgers` is
for local evaluator checks only.

## November exposed replay: candidate does not clear the qualification gate

All 4,719,894 authentic daily records were restored; 134 unique first failures,
108 eligible; 254 positive, 3,703,479 negative and 4,796 unresolved origins.
Original May-threshold HGB replay matched the published 19/134, including
all 2,268 notifications, 2,207 known-false and 42 unresolved. The matched
schedule exposes a cold-start concentration: 1,056 notifications on the first
issue date, then 70–154 on the next ten dates. The separate fixed cap issues
168 on each of eleven evaluation days. The final three days supply follow-up.

| Policy | Issued | Failures warned / 134 | Known false | Unresolved | Leads of 1 / 2 / 3 days |
|---|---:|---:|---:|---:|---:|
| Original | 2,268 | 19 | 2,207 | 42 | 5 / 8 / 6 |
| Same daily slots, risk renewal | 2,268 | 21 | 2,195 | 52 | 5 / 7 / 9 |
| Same daily slots, hybrid | 2,268 | 22 | 2,190 | 56 | 6 / 7 / 9 |
| Fixed cap, risk renewal | 1,848 | 21 | 1,773 | 54 | 10 / 3 / 8 |
| Fixed cap, hybrid | 1,848 | 18 | 1,775 | 55 | 11 / 2 / 5 |

The hybrid recovered eight and lost five versus the original on the *same
actual issued workload*: 14.18% → 16.42%, estimated change +2.24 percentage
points, paired 95% bootstrap interval −2.99 to +7.46 points. The fixed-cap
primary comparison instead lost three: 18 versus 21, one gain/four losses,
interval −5.22 to +0.75 points. The results do not show a statistically
established improvement or justify a runtime change. [Aggregate November
receipt](forecast_november.json) · [Candidate identity](forecast_freeze.json).

## Independent December chronological result

The independent scorer recovered 4,746,421 observations across December 18–31, verified all five warning ledgers directly from raw device-day bitmaps, and retained all 37 observed first events (24 eligible). At precisely the same 2,285 daily issued slots, legacy warned 7/37, hazard-only renewal 8/37 and hybrid 8/37. Hybrid gained two and lost one vs legacy, paired confidence interval −5.41 to +10.81 percentage points. Known false issues fell from 2,232 to 2,222, while censored/unresolved rose 46→55. At a distinct fixed workload of 1,859 issues, risk-only and hybrid both warned 4/37. **No significant gain, no promotion.** See [independent aggregate and proof protocol](independent/README.md). The November and December forecasts used no final-outcome retuning; both are now exposed historical periods. 48 authentic private days (15,568,081 rows) have a full per-Parquet checksum checkpoint, not public Git contents.
