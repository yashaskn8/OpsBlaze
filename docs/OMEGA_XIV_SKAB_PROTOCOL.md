# Public SKAB transfer study (offline only)

This is a reconstruction of the earlier planned study, **not** a claim that its
unavailable original prediction files or evaluator were recovered. Freeze this
protocol before development labels or held sensor values are inspected. The
publisher is [SKAB](https://github.com/waico/SKAB/tree/b2c0d46c2971dcbfe71e26087b6d231998bb91c2),
revision b2c0d46c2971dcbfe71e26087b6d231998bb91c2. Do not redistribute the data.

* Fit only on normal rows from the anomaly-free experiment and the first floor(2n/3)
  runs of each valve group, sorted by SHA256 of "opsblaze-wave4-skab-v1:" plus the
  group's relative CSV path (e.g. valve1/0.csv). Remaining valve runs calibrate.
  The 14 "other" runs are reserved together as a new fault-family test; do not
  tune on them. This is one public testbed, not operational validation.
* Score the same complete chronological rows; no centered windows, interpolation,
  event-level adjustment, time-of-failure prior or selective row dropping. Reset
  between runs and at elapsed gaps >30s; reject backward event time. Retain
  repeat timestamps as distinct input rows in file order. Initial 48 observations
  of each segment are cold-start (predict false in both models).
* Incumbent bridge: eight independent current CausalResidualDetectors (defaults),
  at each time taking the third largest persistence score (3-of-8). Candidate:
  median of first 48 observations per segment as a fixed origin, scale from
  normal fitting residuals around segment origins (MAD incl. numeric floor),
  clipped levels, ridge VAR(1), fixed 10% covariance shrinkage for normal levels
  and one-step innovations. Average of their dimension-normalized Mahalanobis
  distances, each bounded. No pair across a gap, experiment or non-normal
  training row. No tuning of representation or hyperparameters after held labels.
* Both use the same causal EWMA (alpha 0.2, initialized to zero) and same binary
  threshold point/page state. Separately maximize calibration micro-F1 subject
  to point FPR <= 5%, then prefer the larger cutoff. Include a no-alert option.
  No alarm carries from one experiment or gap to another. Warm-up negatives count.
* A separate worker scores the complete held predictions only after their hash is
  fixed. Report confusion, precision, recall, F1, FPR; contiguous truth episode
  coverage and latency to first overlap (and whether carried in), false alert
  starts outside an episode; distinguish overlap from a **new** alert within
  an episode. Report misses and uncertainty; do not infer library deployment
  or efficacy in NAB/OpenStack/Hadoop. No automatic promotion irrespective of result.
